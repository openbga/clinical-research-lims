"""Result masking for one study. The domain decides who may manage it and what can change."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, F, Min, Value, When
from django.db.models.functions import Upper
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from accounts.models import User
from accounts.roles import require_role, role_label
from core import access
from core.concurrency import one_reading, reading_account
from core.models import AccessKind

from . import masking
from .forms import MaskingForm
from .locking import with_lock_state
from .models import Requirement
from .permissions import MANAGERS, staff_studies
from .views import study_read

TITLES = {
    "protect": gettext_lazy("Protect test"),
    "grant": gettext_lazy("Grant access"),
    "revoke": gettext_lazy("Revoke access"),
}
ACCOUNT_FIELDS = ("username", "first_name", "last_name")
PAGE_SIZE = 10


def _scope(request, pk):
    actor = reading_account(request)
    require_role(actor, *MANAGERS)
    study = get_object_or_404(with_lock_state(staff_studies(actor)), pk=pk)
    if not masking.can_manage_masking(actor, pk):
        raise PermissionDenied
    return study


def _published(study):
    return Requirement.objects.filter(
        plan__protocol__study=study, plan__protocol__published_at__isnull=False
    )


def _choices(actor, study):
    # Link an exact published spelling to a stable requirement id. Across amendments
    # available_tests chooses one spelling per Upper key; the URL never carries a code.
    return (
        _published(study)
        .filter(test_code__in=masking.available_tests(actor, study.pk))
        .values("test_code")
        .annotate(requirement_id=Min("pk"))
        .order_by(Upper("test_code"), "test_code")
    )


def _roles(account):
    return ", ".join(
        role_label(name)
        for name in sorted(group.name for group in account.groups.all())
        if name in masking.RESULT_ROLES
    )


def _page(request, rows, key):
    return Paginator(rows, PAGE_SIZE).get_page(request.GET.get(key))


@sensitive_variables()
def _history(request, study):
    # Page the two kinds of evidence together before reading any account labels.
    fields = ("pk", "actor_id", "recorded_at", "reason")
    selections = study.protected_tests.values(
        *fields, action=Value("study.test_protected"), detail=F("test_code")
    )
    decisions = study.result_access_decisions.values(
        *fields,
        action=Case(
            When(granted=True, then=Value("study.result_access_granted")),
            default=Value("study.result_access_revoked"),
        ),
        detail=F("user__username"),
    )
    rows = selections.union(decisions, all=True).order_by("-recorded_at", "-pk", "action")
    page = _page(request, rows, "history")
    actors = User.objects.only(*ACCOUNT_FIELDS).in_bulk({row["actor_id"] for row in page})
    for row in page:
        row["actor"] = actors[row["actor_id"]]
    return page


@study_read
@sensitive_variables()
def overview(request, studies, pk):
    actor = request.user
    require_role(actor, *MANAGERS)
    study = get_object_or_404(studies, pk=pk)
    # access_decisions checks can_manage_masking before any management data is read.
    decisions = (
        masking.access_decisions(actor, pk)
        .only(
            "granted",
            "recorded_at",
            "user__is_active",
            *(f"user__{field}" for field in ACCOUNT_FIELDS),
            *(f"actor__{field}" for field in ACCOUNT_FIELDS),
        )
        .order_by("-recorded_at", "-pk")
    )
    protected = (
        study.protected_tests.select_related("actor")
        .only(
            "study_id", "test_code", "recorded_at", *(f"actor__{field}" for field in ACCOUNT_FIELDS)
        )
        .order_by(Upper("test_code"), "pk")
    )
    published = eligible = None
    toc = [("protected-heading", _("Protected tests"))]
    if not study.locked:
        published = _page(request, _choices(actor, study), "published")
        accounts = (
            masking.eligible_recipients(actor, pk)
            .only(*ACCOUNT_FIELDS)
            .prefetch_related("groups")
            .order_by("username", "pk")
        )
        eligible = _page(request, accounts, "eligible")
        for account in eligible:
            account.result_roles = _roles(account)
        toc.append(("published-heading", _("Published tests")))
    toc.append(("decisions-heading", _("Access decisions")))
    if not study.locked:
        toc.append(("eligible-heading", _("Eligible accounts")))
    toc.append(("history-heading", _("Decision history")))
    response = render(
        request,
        "studies/masking.html",
        {
            "page_title": _("Result masking"),
            "study": study,
            "protected": _page(request, protected, "protected"),
            "published": published,
            "decisions": _page(request, decisions, "decisions"),
            "active_grants": decisions.filter(effective=True).count(),
            "eligible": eligible,
            "history": _history(request, study),
            "toc": toc,
        },
    )
    access.note(request, AccessKind.RECORD, target=study)
    access.note(request, AccessKind.HISTORY, target=study)
    return response


@sensitive_variables()
def _proposal(request, study, intent, target):
    if intent == "protect":
        code = _published(study).filter(pk=target).values_list("test_code", flat=True).first()
        if code is None:
            return None
        subject = {"test_code": code}
    else:
        subject = {"user_id": target}
    try:
        token = masking.confirmation_token(
            actor=request.user, study_id=study.pk, intent=intent, **subject
        )
    except ValidationError:
        return None
    if request.method == "POST" and not constant_time_compare(token, request.POST.get("token", "")):
        return None
    return {**subject, "token": token}


@sensitive_variables()
def _review(request, study, intent, proposal, form=None):
    back = reverse("study-masking", args=[study.pk])
    context = {
        "page_title": TITLES[intent],
        "study": study,
        "intent": intent,
        "destructive": intent == "revoke",
        "cancel_url": back,
    }
    if not proposal:
        if request.method != "POST":
            raise Http404
        # No new proof, target label or submit button for a superseded decision.
        context["unsaved"] = request.POST.get("reason", "")
    else:
        context["form"] = form or MaskingForm(initial={"token": proposal["token"]})
        if intent == "protect":
            context["test_code"] = proposal["test_code"]
        else:
            # Only after the proposal check approved this specific recipient in this snapshot.
            account = User.objects.only(*ACCOUNT_FIELDS, "is_active").get(pk=proposal["user_id"])
            context["recipient"] = account
            if intent == "grant":
                context["roles"] = _roles(account)
    response = render(request, "studies/masking_form.html", context)
    access.note(request, AccessKind.RECORD, target=study)
    return response


@transaction.non_atomic_requests
@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def change(request, pk, intent, target):
    with one_reading():
        study = _scope(request, pk)
        proposal = _proposal(request, study, intent, target)
        if request.method != "POST" or not proposal:
            return _review(request, study, intent, proposal)

    # Confirmation may write a session. Keep it outside the read-only snapshot, then
    # let decide recheck the submitted choice and proof under the account and study locks.
    form = MaskingForm(request.POST)
    if form.is_valid():
        try:
            masking.decide(
                actor=request.user,
                study_id=pk,
                intent=intent,
                reason=form.cleaned_data["reason"],
                **proposal,
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, _("Changes saved."))
            return redirect("study-masking", pk=pk)

    with one_reading():
        study = _scope(request, pk)
        return _review(request, study, intent, _proposal(request, study, intent, target), form)
