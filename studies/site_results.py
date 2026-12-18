"""Per-study test visibility and named recipients at individual study sites."""

from datetime import date

from allauth.core import context
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Value
from django.db.models.functions import Upper
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation, grant_ends
from accounts.acting import hold_actor, hold_actors
from accounts.models import User
from accounts.roles import require_role
from clients.models import ClientSite, PortalAccess
from clients.portal import portal_sites
from core.audit import record_event

from .locking import advance_activity, is_locked, require_open
from .models import ProtectedTest, Requirement, SiteRecipientDecision, SiteTestDecision, StudySite
from .permissions import MANAGERS, lock_study_scope, staff_studies
from .services import active_site

STALE = _("Site result settings changed. Reload and try again.")
INVALID_TEST = _("Choose a published test that is not protected.")
INVALID_ACCOUNT = _("Choose an account with current access to this study site.")


def _manager(actor, study_id):
    require_role(actor, *MANAGERS)
    if not staff_studies(actor).filter(pk=study_id).exists():
        raise PermissionDenied


def _matching(tests, code):
    # Match the PostgreSQL key used by masking, including across amendments.
    return tests.alias(code_key=Upper("test_code")).filter(code_key=Upper(code))


def _tests():
    newer = _matching(
        SiteTestDecision.objects.filter(
            study_id=OuterRef("study_id"), revision__gt=OuterRef("revision")
        ),
        OuterRef("test_code"),
    )
    protected = _matching(
        ProtectedTest.objects.filter(study_id=OuterRef("study_id")), OuterRef("test_code")
    )
    return SiteTestDecision.objects.annotate(current=~Exists(newer)).annotate(
        effective=Q(current=True, shown=True) & ~Exists(protected)
    )


def shown_tests(study_id, code):
    return _matching(_tests().filter(study_id=study_id, effective=True), code)


def _access():
    return PortalAccess.objects.filter(
        grant_ends.in_force(),
        user__is_active=True,
        client_id=F("user__client_id"),
        client__is_active=True,
    )


def _recipients():
    newer = SiteRecipientDecision.objects.filter(
        study_site_id=OuterRef("study_site_id"),
        user_id=OuterRef("user_id"),
        revision__gt=OuterRef("revision"),
    )
    access = _access().filter(
        Q(whole_organization=True) | Q(sites=OuterRef("study_site__site_id")),
        user_id=OuterRef("user_id"),
        client_id=OuterRef("study_site__site__client_id"),
    )
    return SiteRecipientDecision.objects.annotate(current=~Exists(newer)).annotate(
        effective=Q(
            current=True, granted=True, study_site__is_active=True, study_site__site__is_active=True
        )
        & grant_ends.in_force()
        & Exists(access)
    )


def effective_recipients():
    return _recipients().filter(effective=True)


def visibility_history(actor, study_id):
    _manager(actor, study_id)
    return _tests().filter(study_id=study_id).select_related("actor").order_by("-pk")


def recipient_history(actor, study_id):
    _manager(actor, study_id)
    return (
        _recipients()
        .filter(study_site__study_id=study_id)
        .select_related("actor", "user", "study_site__site__client")
        .order_by("-pk")
    )


def _latest_pk(rows):
    return rows.order_by("pk").values_list("pk", flat=True).last() or 0


def visibility_revision(actor, study_id):
    return _latest_pk(visibility_history(actor, study_id))


def recipient_revision(actor, study_id):
    return _latest_pk(recipient_history(actor, study_id))


def _published(study_id):
    protected = _matching(ProtectedTest.objects.filter(study_id=study_id), OuterRef("test_code"))
    return Requirement.objects.filter(
        plan__protocol__study_id=study_id,
        plan__protocol__published_at__isnull=False,
    ).exclude(Exists(protected))


def test_choices(actor, study_id):
    _manager(actor, study_id)
    if is_locked(study_id):
        return []
    return list(
        _published(study_id)
        .exclude(Exists(shown_tests(study_id, OuterRef("test_code"))))
        .annotate(key=Upper("test_code"))
        .order_by("key", "pk")
        .distinct("key")
    )


def recipient_choices(actor, study_id):
    _manager(actor, study_id)
    if is_locked(study_id):
        return []
    links = list(
        StudySite.objects.filter(
            study_id=study_id,
            is_active=True,
            site__is_active=True,
            site__client__is_active=True,
        )
        .select_related("site__client")
        .order_by("code")
    )
    active = set(
        effective_recipients()
        .filter(study_site__study_id=study_id)
        .values_list("study_site_id", "user_id")
    )
    choices = []
    for grant in (
        _access()
        .filter(client_id__in={link.site.client_id for link in links})
        .select_related("user")
        .prefetch_related("sites")
        .order_by("user__username")
    ):
        sites = {site.pk for site in grant.sites.all()}
        for link in links:
            if (
                link.site.client_id == grant.client_id
                and (grant.whole_organization or link.site_id in sites)
                and (link.pk, grant.user_id) not in active
            ):
                choices.append((link, grant.user))
    return choices


def _check(actor, study_id, extending, reason):
    study = lock_study_scope(actor, study_id, *MANAGERS)
    if extending:
        require_open(study.pk)
    request = context.request
    if request is not None:
        if request.user.pk != actor.pk:
            raise PermissionDenied
        if not confirmation.current(request):
            raise ValidationError(_(confirmation.AGAIN))
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500 or "\x00" in reason:
        raise ValidationError({"reason": _("Enter a reason of 1 to 500 characters.")})
    return study


def _record(study, decision, action):
    advance_activity(study.pk)
    decision.save(force_insert=True)
    # Keep reasons, test codes and account names out of the general study timeline.
    record_event(actor=decision.actor, action=action, obj=study, after={"decision": decision.pk})
    return decision


def _visibility(study, actor, code, shown, reason, protection=None):
    previous = (
        _matching(SiteTestDecision.objects.filter(study=study), Value(code))
        .order_by("-revision")
        .first()
    )
    if shown == bool(previous and previous.shown):
        raise ValidationError(STALE)
    return _record(
        study,
        SiteTestDecision(
            study=study,
            actor=actor,
            test_code=code,
            shown=shown,
            protection=protection,
            reason=reason.strip(),
            revision=previous.revision + 1 if previous else 1,
        ),
        "study.site_test_shown" if shown else "study.site_test_hidden",
    )


def hide_on_protection(study, protection):
    """Called within masking.decide under its study lock, alongside the protection event."""
    current = _matching(SiteTestDecision.objects.filter(study=study), Value(protection.test_code))
    if current.order_by("-revision").values_list("shown", flat=True).first():
        _visibility(
            study, protection.actor, protection.test_code, False, "Test protected", protection
        )


@sensitive_variables()
@transaction.atomic
def set_visibility(
    *, actor, study_id, test_code, shown, reason, expected_revision, expected_recipients=None
):
    actor = hold_actor(actor)
    study = _check(actor, study_id, shown, reason)
    if (
        type(expected_revision) is not int
        or visibility_revision(actor, study_id) != expected_revision
        or (
            expected_recipients is not None
            and recipient_revision(actor, study_id) != expected_recipients
        )
    ):
        raise ValidationError(STALE)
    if (
        type(shown) is not bool
        or not isinstance(test_code, str)
        or "\x00" in test_code
        or not _published(study_id).filter(test_code=test_code).exists()
    ):
        raise ValidationError(INVALID_TEST)
    return _visibility(study, actor, test_code, shown, reason)


@sensitive_variables()
@transaction.atomic
def set_recipient(
    *,
    actor,
    study_id,
    study_site_id,
    user_id,
    granted,
    reason,
    expected_revision,
    last_day=None,
    expected_visibility=None,
    expected_label=None,
):
    if not getattr(actor, "pk", None):
        raise PermissionDenied
    if type(granted) is not bool or type(user_id) is not int or not 0 < user_id < 2**63:
        raise ValidationError(INVALID_ACCOUNT)
    held = {u.pk: u for u in hold_actors([actor, User(pk=user_id)])}
    actor = held.get(actor.pk)
    study = _check(actor, study_id, granted, reason)
    if (
        type(expected_revision) is not int
        or recipient_revision(actor, study_id) != expected_revision
        or (
            expected_visibility is not None
            and visibility_revision(actor, study_id) != expected_visibility
        )
    ):
        raise ValidationError(STALE)
    link = study.study_sites.filter(pk=study_site_id).first()
    if not link:
        raise ValidationError(INVALID_ACCOUNT)
    latest = _recipients().filter(study_site=link, user_id=user_id).order_by("-revision").first()
    user = held.get(user_id)
    if not user:
        raise ValidationError(INVALID_ACCOUNT)
    # Directory changes lock independently of the study. Removal also works after
    # deactivation, but the manager must still see the same site and account label.
    if granted:
        link.site = active_site(link.site_id)
    else:
        link.site = ClientSite.objects.select_for_update().get(pk=link.site_id)
    if expected_label is not None and expected_label != f"{link} · {user.username}":
        raise ValidationError(STALE)
    if granted:
        if (
            not link.is_active
            or not portal_sites(user).filter(pk=link.site_id, client__is_active=True).exists()
        ):
            raise ValidationError(INVALID_ACCOUNT)
        if latest and latest.effective:
            raise ValidationError(STALE)
        if last_day is not None and type(last_day) is not date:
            raise ValidationError(INVALID_ACCOUNT)
        error = grant_ends.check_new_day(last_day, None, past=grant_ends.PORTAL_PAST_DAY)
        if error:
            raise ValidationError({"last_day": _(error)})
    elif not latest or not latest.granted or last_day is not None:
        raise ValidationError(STALE)
    return _record(
        study,
        SiteRecipientDecision(
            study_site=link,
            actor=actor,
            user_id=user_id,
            granted=granted,
            reason=reason.strip(),
            ends_at=grant_ends.end_of(last_day),
            revision=latest.revision + 1 if latest else 1,
        ),
        "study.site_recipient_added" if granted else "study.site_recipient_removed",
    )
