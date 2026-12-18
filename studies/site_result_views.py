"""Study managers choose which tests and site accounts take part in portal results."""

import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Value
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from accounts.roles import require_role
from core import access
from core.concurrency import one_reading, reading_account
from core.models import AccessKind
from results.site_results import correction_page, outstanding_corrections

from . import site_results
from .forms import AddRecipientForm, SiteResultForm
from .locking import with_lock_state
from .permissions import MANAGERS, staff_studies
from .views import study_read

TITLES = {
    "show": gettext_lazy("Show to sites"),
    "hide": gettext_lazy("Hide from sites"),
    "add": gettext_lazy("Add recipient"),
    "remove": gettext_lazy("Remove recipient"),
}


def _page(request, rows, key):
    return Paginator(rows, 10).get_page(request.GET.get(key))


def _history(request, visibility, recipients):
    # Page the combined timeline before loading its associated accounts and sites.
    tests = visibility.order_by().values("pk", "recorded_at", test=Value(True))
    people = recipients.order_by().values("pk", "recorded_at", test=Value(False))
    ordered = tests.union(people, all=True).order_by("-recorded_at", "-pk", "test")
    page = _page(request, ordered, "history")
    by_test = visibility.in_bulk(row["pk"] for row in page if row["test"])
    by_recipient = recipients.in_bulk(row["pk"] for row in page if not row["test"])
    page.object_list = [
        by_test[row["pk"]] if row["test"] else by_recipient[row["pk"]] for row in page
    ]
    return page


@study_read
@sensitive_variables()
def overview(request, studies, pk):
    actor = request.user
    require_role(actor, *MANAGERS)
    study = get_object_or_404(studies, pk=pk)
    visibility = site_results.visibility_history(actor, pk)
    recipients = site_results.recipient_history(actor, pk)
    visible = _page(request, visibility.filter(effective=True).order_by("test_code"), "visible")
    named = recipients.filter(current=True, granted=True).order_by(
        "study_site__code", "user__username"
    )
    recipients_page = _page(request, named, "recipients")
    corrections = None
    if visible and recipients_page:
        corrections = correction_page(
            outstanding_corrections(actor, pk), request.GET.get("corrections")
        )
    toc = [
        ("visible-heading", _("Visible tests")),
        ("recipients-heading", _("Result recipients")),
    ]
    if corrections:
        toc.append(("corrections-heading", _("Corrections to review")))
    published = eligible = None
    if not study.locked:
        published = _page(request, site_results.test_choices(actor, pk), "published")
        eligible = _page(request, site_results.recipient_choices(actor, pk), "eligible")
        toc.extend(
            [
                ("published-heading", _("Published tests")),
                ("eligible-heading", _("Eligible accounts")),
                ("history-heading", _("Decision history")),
            ]
        )
    response = render(
        request,
        "studies/site_results.html",
        {
            "page_title": _("Site results"),
            "study": study,
            "visible": visible,
            "recipients": recipients_page,
            "corrections": corrections,
            "published": published,
            "eligible": eligible,
            "history": _history(request, visibility, recipients),
            "toc": toc if not study.locked else [],
        },
    )
    access.note(request, AccessKind.RECORD, target=study)
    access.note(request, AccessKind.HISTORY, target=study)
    return response


def _selection(actor, study, intent, link, target):
    """Resolve identifiers only among the choices the manager may act on now."""
    if study.locked and intent in ("show", "add"):
        return None
    if intent in ("show", "hide"):
        if intent == "show":
            choices = site_results.test_choices(actor, study.pk)
            item = next((row for row in choices if row.pk == target), None)
        else:
            item = (
                site_results.visibility_history(actor, study.pk)
                .filter(pk=target, effective=True)
                .first()
            )
        if item is None:
            return None
        return item.test_code, {"test_code": item.test_code, "shown": intent == "show"}

    if intent == "add":
        pairs = site_results.recipient_choices(actor, study.pk)
        match = next(
            ((site, user) for site, user in pairs if site.pk == link and user.pk == target), None
        )
        if match is None:
            return None
        site, user = match
    else:
        decision = (
            site_results.recipient_history(actor, study.pk)
            .filter(current=True, granted=True, study_site_id=link, user_id=target)
            .first()
        )
        if decision is None:
            return None
        site, user = decision.study_site, decision.user
    return f"{site} · {user.username}", {
        "study_site_id": link,
        "user_id": target,
        "granted": intent == "add",
    }


@sensitive_variables()
def _proposal(request, pk, intent, link, target):
    actor = reading_account(request)
    require_role(actor, *MANAGERS)
    study = get_object_or_404(with_lock_state(staff_studies(actor)), pk=pk)
    selection = _selection(actor, study, intent, link, target)
    if selection is None:
        return study, None
    label, values = selection
    # Bind the form to the selected row and both parts of the sharing policy.
    tests = site_results.visibility_revision(actor, pk)
    people = site_results.recipient_revision(actor, pk)
    payload = [actor.pk, pk, intent, link, target, label, tests, people]
    token = salted_hmac("studies.site_results", json.dumps(payload), algorithm="sha256").hexdigest()
    if request.method == "POST" and not constant_time_compare(token, request.POST.get("token", "")):
        return study, None
    if link is None:
        values.update(expected_revision=tests, expected_recipients=people)
    else:
        values.update(expected_revision=people, expected_visibility=tests, expected_label=label)
    return study, (label, token, values)


@sensitive_variables()
def _review(request, intent, study, proposal, form=None):
    context = {
        "page_title": TITLES[intent],
        "study": study,
        "intent": intent,
        "destructive": intent in ("hide", "remove"),
        "cancel_url": reverse("study-site-results", args=[study.pk]),
    }
    if proposal:
        label, token, _values = proposal
        form_class = AddRecipientForm if intent == "add" else SiteResultForm
        context.update(label=label, form=form or form_class(initial={"token": token}))
    else:
        if request.method != "POST":
            raise Http404
        context.update(reason=request.POST.get("reason"), last_day=request.POST.get("last_day"))
    response = render(request, "studies/site_result_form.html", context)
    access.note(request, AccessKind.RECORD, target=study)
    return response


@transaction.non_atomic_requests
@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def change(request, pk, intent, target, link=None):
    with one_reading():
        study, proposal = _proposal(request, pk, intent, link, target)
        if request.method != "POST" or not proposal:
            return _review(request, intent, study, proposal)
    # ConfirmIdentity can write the session. Recheck scope and selection before redisplay.
    form_class = AddRecipientForm if intent == "add" else SiteResultForm
    form = form_class(request.POST)
    if form.is_valid():
        _label, _token, values = proposal
        save = site_results.set_visibility if link is None else site_results.set_recipient
        if intent == "add":
            values["last_day"] = form.cleaned_data["last_day"]
        try:
            save(actor=request.user, study_id=pk, reason=form.cleaned_data["reason"], **values)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, _("Changes saved."))
            return redirect("study-site-results", pk=pk)
    with one_reading():
        study, proposal = _proposal(request, pk, intent, link, target)
        return _review(request, intent, study, proposal, form)
