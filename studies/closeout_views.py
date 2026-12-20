"""Show counts to study managers. Each destination retains its own role and study scope."""

from dataclasses import dataclass

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from accounts.roles import has_role, require_role
from core import access, release_signing, signoffs
from core.concurrency import one_reading, reading_account
from core.models import AccessKind
from results.permissions import READ_ROLES, REVIEW_ROLES

from . import closeout
from .forms import CloseoutForm
from .masking import can_manage_masking
from .models import Study
from .permissions import MANAGERS, REOPEN_ROLES, staff_studies
from .selectors import can_view_transfers


@dataclass(frozen=True)
class Check:
    title: str
    count: int
    follow_up: str
    url: str = ""


def _checks(actor, sheet):
    pk = sheet.study.pk
    counts = sheet.counts
    yield Check(
        _("Visits to reconcile"),
        counts["visits"],
        _(
            "Study managers check missed or cancelled visits. Accessioning staff check dispatches, "
            "receipts and holds. Report incomplete manifests to a supervisor."
        ),
        reverse("visit-list", query={"study": pk, "attention": "reconcile"}),
    )
    yield Check(
        _("Open discrepancies"),
        counts["queries"],
        _("Accessioning staff resolve each question, including those with a site reply."),
        reverse("discrepancy-list", query={"study": pk, "state": "open"}),
    )
    results = has_role(actor, *READ_ROLES)
    for state, title, task in (
        (
            "new",
            _("Awaiting entry"),
            _("Analysts enter the first result for each requested test."),
        ),
        ("repeat", _("Awaiting repeat"), _("Record the requested repeat result.")),
        ("hold", _("QC hold"), _("Analysts investigate the hold and enter a new revision.")),
        (
            "returned",
            _("Returned for correction"),
            _("Analysts check the return and record a correction."),
        ),
        (
            "review",
            _("Awaiting review"),
            _("An independent reviewer releases or returns each revision."),
        ),
    ):
        url = reverse("result-list", query={"study": pk, "state": state}) if results else ""
        yield Check(title, counts[state], task, url)

    yield Check(
        _("Alert values without a notification record"),
        counts["alerts"],
        _("Reviewers record the notification or explain why the site was not notified."),
        reverse("alert-list", query={"study": pk}) if has_role(actor, *REVIEW_ROLES) else "",
    )
    if counts.get("restricted"):
        yield Check(
            _("Other outstanding reviews"),
            counts["restricted"],
            _("Ask an authorized reviewer to check outstanding work."),
        )
    transfers = can_view_transfers(actor, pk)
    for key, title, task, filters in (
        (
            "prepared",
            _("Prepared files"),
            _("Data managers record a handoff or void an unsent file."),
            {"pending": "prepared"},
        ),
        (
            "sent",
            _("Files awaiting response"),
            _("Data managers record the sponsor’s final response for each delivered file."),
            {"pending": "sent"},
        ),
        (
            "comparisons",
            _("Acknowledgements to review"),
            _(
                "Data managers review each comparison with the sponsor. "
                "One transfer can have several comparisons."
            ),
            {"review": "yes"},
        ),
        (
            "unaccepted",
            _("Releases without acceptance"),
            _(
                "Data managers arrange delivery or reissue "
                "and confirm acceptance of each current revision."
            ),
            {},
        ),
    ):
        url = ""
        if transfers:
            url = reverse(
                "transfer-study",
                args=[pk],
                query=filters,
                fragment="transfers-heading" if filters else None,
            )
        yield Check(title, counts[key], task, url)


@transaction.non_atomic_requests
@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def study_closeout(request, pk):
    form = None
    if request.method == "POST":
        reopening = request.POST.get("intent") == "reopen"
        actor = reading_account(request)
        require_role(actor, *(REOPEN_ROLES if reopening else MANAGERS))
        get_object_or_404(staff_studies(actor), pk=pk)
        form = CloseoutForm(
            request.POST, reopening=reopening, signing=release_signing.rule().enabled
        )
        if form.is_valid():
            try:
                event = closeout.decide(actor=actor, study_id=pk, **form.cleaned_data)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(
                    request,
                    _("Study locked.") if event.locked else _("Study reopened for corrections."),
                )
                return redirect("study-closeout", pk=pk)

    with one_reading():
        actor = reading_account(request)
        if form is not None and reopening:
            require_role(actor, *REOPEN_ROLES)
        try:
            sheet = closeout.checklist(actor=actor, study_id=pk)
        except Study.DoesNotExist as error:
            raise Http404 from error
        intent = "reopen" if sheet.locked else "lock"
        available = sheet.ready or (sheet.locked and has_role(actor, *REOPEN_ROLES))
        unsaved = None
        if form is not None and (
            not available
            or request.POST.get("intent") != intent
            or request.POST.get("token") != sheet.token
        ):
            # Never replace a stale token on a bound form or turn it into the reverse action.
            unsaved = {
                "reason": request.POST.get("reason", ""),
                "approval_reference": request.POST.get("approval_reference", "")
                if reopening
                else "",
            }
            form = None
        elif form is None and available:
            form = CloseoutForm(
                initial={"token": sheet.token, "intent": intent},
                reopening=sheet.locked,
                signing=sheet.signing,
            )
        history = list(sheet.study.closeouts.select_related("actor"))
        signoffs.attach_approvals(
            sheet.study,
            history,
            actions=("study.locked", "study.reopened"),
            event_key="closeout",
            facts=closeout.approval_facts,
        )
        response = render(
            request,
            "studies/closeout.html",
            {
                "page_title": _("Study closeout"),
                "study": sheet.study,
                "sheet": sheet,
                "checks": list(_checks(actor, sheet)),
                "can_mask": can_manage_masking(actor, pk),
                "form": form,
                "unsaved": unsaved,
                "history": history,
            },
        )
        access.note(request, AccessKind.RECORD, target=sheet.study)
        access.note(request, AccessKind.HISTORY, target=sheet.study)
        return response
