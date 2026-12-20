"""Notify from an authorized visit and review from the study's disposition page."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from accounts.roles import require_role
from clients.portal import client_required
from core import access
from core.concurrency import one_reading, reading_account
from core.models import AccessKind
from studies.permissions import MANAGERS, staff_studies

from .forms import DeclineWithdrawalForm, WithdrawalForm
from .selectors import visits_for
from .views import _add_errors, _visit_context
from .withdrawals import decline_withdrawal, notices_for, report_withdrawal


@transaction.non_atomic_requests
@client_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def report(request, pk):
    form = WithdrawalForm(request.POST if request.method == "POST" else None)
    with one_reading():
        user = reading_account(request)
        visit = get_object_or_404(visits_for(user), pk=pk)
        if visit.participant.withdrawal_notices.filter(resolution__isnull=True).exists():
            messages.info(request, _("A withdrawal notice is awaiting laboratory review."))
            return redirect("portal-visit", pk=pk)
        context = _visit_context(visit)

    if form.is_bound and form.is_valid():
        try:
            report_withdrawal(actor=user, visit_id=pk, **form.cleaned_data)
        except PermissionDenied:
            raise Http404 from None
        except ValidationError as error:
            _add_errors(form, error)
        else:
            messages.success(request, _("Consent withdrawal reported to the laboratory."))
            return redirect("portal-visit", pk=pk)
    access.note(request, AccessKind.RECORD, target=visit)
    return render(
        request,
        "portalresearch/action.html",
        {**context, "page_title": _("Report consent withdrawal"), "withdrawal": True, "form": form},
    )


@transaction.non_atomic_requests
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def decline(request, study_id, notice_id):
    form = DeclineWithdrawalForm(request.POST if request.method == "POST" else None)
    back = reverse("disposition", args=[study_id])
    with one_reading():
        user = reading_account(request)
        require_role(user, *MANAGERS)
        study = get_object_or_404(staff_studies(user), pk=study_id)
        notice = get_object_or_404(notices_for(user, study), pk=notice_id)
        if hasattr(notice, "resolution") and not form.is_bound:
            messages.info(request, _("The laboratory already reviewed this withdrawal notice."))
            return redirect(back)
    if form.is_bound and form.is_valid():
        try:
            decline_withdrawal(
                actor=user, study_id=study_id, notice_id=notice_id, **form.cleaned_data
            )
        except ValidationError as error:
            _add_errors(form, error)
        else:
            messages.success(request, _("Withdrawal notice closed without an instruction."))
            return redirect(back)
    access.note(request, AccessKind.RECORD, target=notice)
    return render(
        request,
        "portalresearch/decline.html",
        {
            "page_title": _("Close without instruction"),
            "form": form,
            "study": study,
            "notice": notice,
            "back": back,
        },
    )
