"""A fresh password for one release. Never reuse or extend a session confirmation."""

from allauth.account.adapter import get_adapter
from allauth.core import context, ratelimit
from django.contrib.auth.hashers import check_password
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation, signin_history
from accounts.models import SignInEvent, SignInFactor, User
from core import signoffs
from core.models import SignOff
from core.request_logging import current_request_id

from .models import Result


@sensitive_variables()
def verify_password(actor, password):
    """Check before taking study locks. The service compares the accepted hash under lock."""
    request = context.request
    if request is not None:
        if not ratelimit.consume(request, action="reauthenticate", user=actor):
            raise ValidationError(
                _("Too many attempts to confirm it is you. Wait a minute, then try again.")
            )
        # The adapter records failures even if the release never starts a transaction.
        if get_adapter(request).reauthenticate(actor, password):
            return request.__dict__.pop(confirmation.CHECKED, None)
    else:
        # A service call outside a browser (including the synthetic demo seed).
        stored = User.objects.values_list("password", flat=True).get(pk=actor.pk)
        if check_password(password, stored):
            return stored
        signin_history.record(
            actor, SignInEvent.Kind.REAUTHENTICATION_FAILED, None, factor=SignInFactor.PASSWORD
        )
    raise ValidationError({"confirm_password": _("Incorrect password.")})


@sensitive_variables()
def _facts(row, review):
    visit = row.specimen.visit
    reported = review.reported or review.result
    return {
        "study": visit.participant.study.code,
        "participant": visit.participant.code,
        "visit_id": visit.pk,
        "visit": visit.label,
        "barcode": row.specimen.barcode,
        "test": row.requirement.test_code,
        "revision": review.result.revision,
        "reported_id": reported.pk,
        "reported_revision": reported.revision,
        "value": reported.value,
        "unit": reported.unit,
        "decision": review.decision,
        "review": review.pk,
        "reason": review.reason,
    }


@sensitive_variables()
def approve(row, review):
    return signoffs.sign(
        signer=review.reviewer,
        meaning=SignOff.Meaning.APPROVED,
        record_type=Result._meta.label_lower,
        record_id=review.result_id,
        facts=_facts(row, review),
        request_ref=current_request_id(),
    )


@sensitive_variables()
def matches(row, review, signature):
    return (
        signoffs.intact(signature)
        and signature.meaning == SignOff.Meaning.APPROVED
        and signature.signed_by_id == review.reviewer_id
        and signoffs.signed(signature).get("record") == _facts(row, review)
    )


@sensitive_variables()
def attach_signatures(row, revisions):
    """Read once for the authorized, unmasked history, including superseded releases."""
    releases = {r.pk: r for r in revisions if r.released_at}
    for signature in SignOff.objects.filter(
        record_type=Result._meta.label_lower, record_id__in=releases
    ):
        revision = releases[signature.record_id]
        signature.matches = matches(row, revision.review, signature)
        revision.signature = signature
