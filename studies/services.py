"""Study, team and investigator-site setup. Study mutations serialize on the study row.

Record membership before assigning work. A staff assignment does not grant a laboratory role,
and a site assignment does not grant portal access to an account.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils.translation import gettext_lazy as _

from accounts.acting import hold_actor, hold_actors
from accounts.models import User
from accounts.roles import effective_roles, require_role
from clients.models import Client, ClientSite
from core.audit import record_event, snapshot

from .locking import advance_activity, begin_change, require_open
from .models import LabKitUse, Protocol, Study, StudyMember, StudySite
from .permissions import MANAGERS, READERS, lock_study, lock_study_scope


def require_reason(reason):
    if not reason.strip():
        raise ValidationError({"reason": _("Give a reason for this change.")})
    return reason.strip()


def require_revision(record, expected_revision):
    if record.revision != expected_revision:
        raise ValidationError(
            _("This record changed after you opened the form. Reload and compare before saving.")
        )


def _held_manager(actor):
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    require_role(current, *MANAGERS)
    return current


@transaction.atomic
def create_study(*, actor, code, title, sponsor, label):
    actor = _held_manager(actor)
    study = Study(code=code.strip(), title=title.strip(), sponsor=sponsor.strip())
    study.full_clean()
    # Other setup writes serialize on this row. Only this first insert can race a duplicate.
    try:
        with transaction.atomic():
            study.save()
    except IntegrityError as error:
        if getattr(getattr(error.__cause__, "diag", None), "constraint_name", None) != "study_code":
            raise
        raise ValidationError({"code": _("This study code is already in use.")}) from error
    record_event(actor=actor, action="study.created", obj=study, after=snapshot(study))
    # Administrators already have all-study access. Do not leave a hidden assignment that would
    # survive removal of the administrator role.
    if "admin" not in effective_roles(actor):
        member = StudyMember.objects.create(study=study, user=actor)
        record_event(actor=actor, action="study.member_added", obj=member, after=snapshot(member))
    draft = Protocol(study=study, number=1, label=label.strip())
    draft.full_clean()
    draft.save()
    record_event(actor=actor, action="protocol.drafted", obj=draft, after=snapshot(draft))
    return study


@transaction.atomic
def enable_lab_kits(*, actor, study_id, reason):
    actor = _held_manager(actor)
    study = lock_study(actor, study_id, *MANAGERS)
    if study.uses_lab_kits:
        raise ValidationError(_("This study already uses laboratory kits."))
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500 or "\x00" in reason:
        raise ValidationError({"reason": _("Enter a reason of 1 to 500 characters.")})
    use = LabKitUse.objects.create(study=study, actor=actor, reason=reason.strip())
    record_event(
        actor=actor,
        action="study.lab_kits_enabled",
        obj=study,
        before={"uses_lab_kits": False},
        after={"uses_lab_kits": True},
        reason=use.reason,
    )
    return study


def _team_change(actor, study_id, user_id):
    # Hold both accounts in gate order before locking the study. Recheck the target even when
    # selected from a list of eligible staff.
    held = {u.pk: u for u in hold_actors([actor, User(pk=user_id)])}
    actor = held.get(actor.pk)
    study = lock_study_scope(actor, study_id, *MANAGERS)
    user = held.get(user_id)
    if user is None or user.client_id is not None:
        raise ValidationError(_("Choose a laboratory account."))
    if actor.pk == user_id:
        raise ValidationError(_("Ask another manager to change your own assignment."))
    return actor, study, user


def _eligible_member(user):
    roles = effective_roles(user)
    if "admin" in roles:
        raise ValidationError(_("Administrators already have access to all studies."))
    if not roles.intersection(READERS):
        raise ValidationError(_("Choose an active staff member with a study role."))


@transaction.atomic
def add_member(*, actor, study_id, user_id):
    actor, study, user = _team_change(actor, study_id, user_id)
    begin_change(study.pk)
    _eligible_member(user)
    member = StudyMember(study=study, user=user)
    member.full_clean()
    member.save()
    record_event(actor=actor, action="study.member_added", obj=member, after=snapshot(member))
    return member


@transaction.atomic
def change_member(*, actor, study_id, user_id, expected_revision, reason):
    actor, study, user = _team_change(actor, study_id, user_id)
    member = study.members.filter(user=user).first()
    if member is None:
        raise ValidationError(_("This account is not on the study team."))
    if not member.is_active:
        require_open(study.pk)
        _eligible_member(user)
    return _change_access(actor, member, "study.assignment", expected_revision, reason)


def active_site(site_id, *, no_key=False):
    """Hold the directory organization then its site, matching the directory's lock order."""
    client_id = ClientSite.objects.filter(pk=site_id).values_list("client_id", flat=True).first()
    if (
        Client.objects.select_for_update(no_key=no_key)
        .filter(pk=client_id, is_active=True)
        .exists()
    ):
        site = (
            ClientSite.objects.select_for_update(no_key=no_key)
            .filter(pk=site_id, client_id=client_id, is_active=True)
            .first()
        )
        if site is not None:
            return site
    raise ValidationError(_("Choose an active site at an active organization."))


@transaction.atomic
def add_site(*, actor, study_id, site_id, code):
    actor = _held_manager(actor)
    study = lock_study(actor, study_id, *MANAGERS)
    link = StudySite(study=study, site=active_site(site_id), code=code.strip())
    link.full_clean()
    link.save()
    record_event(actor=actor, action="study.site_added", obj=link, after=snapshot(link))
    return link


@transaction.atomic
def change_site(*, actor, study_id, site_id, expected_revision, reason):
    actor = _held_manager(actor)
    study = lock_study_scope(actor, study_id, *MANAGERS)
    link = study.study_sites.filter(site_id=site_id).first()
    if link is None:
        raise ValidationError(_("This site is not linked to the study."))
    if not link.is_active:
        require_open(study.pk)
        active_site(site_id)
    return _change_access(actor, link, "study.site", expected_revision, reason)


def _change_access(actor, link, action, expected_revision, reason):
    require_revision(link, expected_revision)
    reason = require_reason(reason)
    advance_activity(link.study_id)
    before = snapshot(link)
    link.is_active = not link.is_active
    link.revision += 1
    link.save(update_fields=["is_active", "revision"])
    record_event(
        actor=actor,
        action=action + ("_restored" if link.is_active else "_suspended"),
        obj=link,
        before=before,
        after=snapshot(link),
        reason=reason,
    )
    return link
