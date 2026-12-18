"""Growing lists in setup dialogs. The forms still validate against the same scopes."""

from accounts.models import User
from accounts.roles import require_role
from clients.models import ClientSite
from core.lookups import Lookup, register, staff_label

from .permissions import MANAGERS, READERS, staff_studies


def sites_for_setup(user):
    require_role(user, *MANAGERS)
    return ClientSite.objects.filter(is_active=True, client__is_active=True).select_related(
        "client"
    )


def eligible_staff(user):
    require_role(user, *MANAGERS)
    return (
        User.objects.filter(is_active=True, client__isnull=True, groups__name__in=READERS)
        .exclude(pk=user.pk)
        .exclude(groups__name="admin")
        .distinct()
    )


def studies_for_staff(request):
    require_role(request.user, *READERS)
    return staff_studies(request.user)


def study_label(study):
    return f"{study.code} · {study.title}"


def register_lookups():
    from results.selectors import entry_studies, file_studies, instrument_entry_studies

    for name, studies in (
        ("result-entry-studies", entry_studies),
        ("instrument-entry-studies", instrument_entry_studies),
        ("instrument-history-studies", file_studies),
    ):
        register(
            Lookup(
                name,
                lambda request, selector=studies: selector(request.user),
                ("code", "title", "sponsor"),
                ("code", "pk"),
            )
        )
    register(
        Lookup(
            "study-sites",
            lambda request: sites_for_setup(request.user),
            ("code", "name", "client__name"),
            ("client__name", "name", "pk"),
        )
    )
    register(
        Lookup(
            "study-team",
            lambda request: eligible_staff(request.user),
            ("username", "first_name", "last_name"),
            ("first_name", "last_name", "pk"),
            label=staff_label,
        )
    )
    register(
        Lookup(
            "staff-studies",
            studies_for_staff,
            ("code", "title", "sponsor"),
            ("code", "pk"),
        )
    )
    register(
        Lookup(
            "study-picker",
            studies_for_staff,
            ("code", "title", "sponsor"),
            ("code", "pk"),
            label=study_label,
        )
    )
