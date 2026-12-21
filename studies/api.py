"""Read-only visit status. Browser sessions never grant access to this resource."""

import re

from django.db.models import Prefetch
from django.http import JsonResponse
from django.views.decorators.cache import never_cache

from accounts.api_tokens import admit_request
from accounts.roles import has_role
from core import access
from core.concurrency import one_reading
from specimens.models import Specimen

from .models import Requirement, Visit
from .permissions import READERS, staff_studies

PAGE_SIZE = 50


def _container(requirement, line):
    placement = getattr(line, "placement", None)
    return {
        "requirement_id": requirement.pk,
        "specimen_type": requirement.specimen_type,
        "barcode": line.barcode if line else None,
        "status": line.status if line else "expected",
        "received_at": line.received_at if line else None,
        "storage": {
            "unit": placement.unit.code,
            "box": placement.box.code if placement.box_id else None,
            "row": placement.row,
            "column": placement.column,
        }
        if placement
        else None,
    }


def _visit(visit):
    lines = {line.requirement_id: line for line in visit.expected_lines}
    return {
        "id": visit.pk,
        "participant_code": visit.participant.code,
        "visit": visit.plan.name,
        "time_point": visit.plan.timepoint,
        "scheduled_on": visit.scheduled_on,
        "status": visit.status,
        "containers": [_container(item, lines.get(item.pk)) for item in visit.plan.containers],
    }


def _page(study, after):
    # One row per original container even before dispatch or with multiple planned tests.
    visits = list(
        Visit.objects.filter(participant__study=study, pk__gt=after)
        .select_related("participant", "plan")
        .prefetch_related(
            Prefetch(
                "plan__requirements",
                queryset=Requirement.objects.filter(container=None),
                to_attr="containers",
            ),
            Prefetch(
                "specimens",
                queryset=Specimen.objects.filter(
                    requirement__isnull=False, parent=None
                ).select_related("placement__unit", "placement__box"),
                to_attr="expected_lines",
            ),
        )
        .order_by("pk")[: PAGE_SIZE + 1]
    )
    return {
        "study_id": study.pk,
        "visits": [_visit(visit) for visit in visits[:PAGE_SIZE]],
        "next_after": visits[PAGE_SIZE - 1].pk if len(visits) > PAGE_SIZE else None,
    }


def _limited():
    return JsonResponse({"error": "rate_limited"}, status=429, headers={"Retry-After": "60"})


@never_cache
def visits(request, study_id):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405, headers={"Allow": "GET"})
    tokens, allowed = admit_request(request)
    with one_reading():
        token = tokens.select_related("account").first()
        if not token or not has_role(token.account, *READERS):
            if not allowed:
                return _limited()
            return JsonResponse(
                {"error": "invalid_token"}, status=401, headers={"WWW-Authenticate": "Bearer"}
            )
        # A refused request records only the credential check, never a study outside scope.
        if not allowed:
            response = _limited()
        elif not (study := staff_studies(token.account).filter(pk=study_id).first()):
            response = JsonResponse({"error": "not_found"}, status=404)
        else:
            after = request.GET.get("after", "0")
            if (
                request.GET.keys() - {"after"}
                or len(request.GET.getlist("after")) > 1
                or not re.fullmatch("[0-9]{1,19}", after)
                or int(after) >= 2**63
            ):
                response = JsonResponse({"error": "invalid_query"}, status=400)
            else:
                response = JsonResponse(_page(study, int(after)))
                access.note(request, access.AccessKind.RECORD, target=study, api_token=token)
                return response
        access.note(request, access.AccessKind.RECORD, target=token, api_token=token)
        return response
