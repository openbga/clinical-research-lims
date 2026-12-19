"""Study-scoped kit tab and version decisions."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from accounts.roles import require_role
from core import access
from core.models import AccessKind, AuditEvent
from studies.actions import staff_form
from studies.forms import ReasonForm
from studies.locked_forms import locked_form
from studies.locking import StudyLocked, is_locked
from studies.models import Requirement, VisitPlan
from studies.permissions import MANAGERS
from studies.views import study_read, study_tabs

from . import definitions
from .definition_forms import ComponentForm, DefinitionForm
from .models import KitDefinition

EVENTS = {
    "kit.drafted": gettext_lazy("Draft created"),
    "kit.component_added": gettext_lazy("Component added"),
    "kit.approved": gettext_lazy("Kit approved"),
    "kit.retired": gettext_lazy("Kit retired"),
}


def _cold(containers):
    return any(
        item.storage_condition and item.storage_condition != Requirement.StorageCondition.AMBIENT
        for item in containers
    )


def _url(study_id, kit=None):
    return reverse(
        "study-kits",
        args=[study_id],
        # A new revision must reload the tab even when the dialog opened at #contents.
        query={"kit": kit.pk, "revision": kit.revision} if kit else None,
        fragment="contents" if kit else None,
    )


@study_read
def overview(request, studies, pk):
    require_role(request.user, *MANAGERS)
    study = get_object_or_404(studies, pk=pk)
    plans = list(
        VisitPlan.objects.filter(protocol__study=study, protocol__published_at__isnull=False)
        .select_related("protocol")
        .order_by("-protocol__number", "day", "pk")
    )
    kits = list(
        KitDefinition.objects.filter(study=study)
        .select_related("plan__protocol")
        .order_by("-plan__protocol__number", "plan__day", "plan_id", "-pk")
    )
    approved = {kit.plan_id: kit for kit in kits if kit.state == KitDefinition.State.APPROVED}
    for plan in plans:
        plan.approved = approved.get(plan.pk)
    selected = max(kits, key=lambda k: k.pk, default=None)
    if "kit" in request.GET:
        selected = next((k for k in kits if str(k.pk) == request.GET["kit"]), None)
        if not selected:
            raise Http404
    context = {
        "study": study,
        "tabs": study_tabs(study, kits=True),
        "page_title": _("Kits"),
        "plans": plans,
        "kits": kits,
        "kit": selected,
    }
    if selected:
        context["toc"] = [
            ("published", _("Published visits")),
            ("versions", _("Kit versions")),
            ("contents", _("Kit contents")),
            ("history", _("History")),
        ]
        lines = list(selected.lines.select_related("container"))
        history = AuditEvent.objects.filter(
            object_type=selected._meta.label_lower, object_id=str(selected.pk)
        ).select_related("actor")
        for event in history:
            event.title = EVENTS[event.action]
        context.update(
            lines=lines,
            history=history,
            cold=_cold(line.container for line in lines if line.container_id),
            approved=approved.get(selected.plan_id),
        )
        access.note(request, AccessKind.RECORD, target=selected)
        access.note(request, AccessKind.HISTORY, target=selected)
    access.note(request, AccessKind.RECORD, target=study)
    return render(request, "kits/definitions.html", context)


def _form(request, plan, form, title, save, *, kit=None, cold=False, destructive=False):
    study_id = plan.protocol.study_id
    back = _url(study_id, kit)
    if is_locked(study_id):
        return locked_form(request, form, back, target=kit or plan)
    if form.is_bound and form.is_valid():
        try:
            result = save()
        except StudyLocked:
            return locked_form(request, form, back, target=kit or plan)
        except ValidationError as error:
            if hasattr(error, "message_dict"):
                for key, errors in error.message_dict.items():
                    form.add_error(key if key in form.fields else None, errors)
            else:
                form.add_error(None, error)
        else:
            messages.success(request, _("Changes saved."))
            return redirect(_url(study_id, result))
    access.note(request, AccessKind.RECORD, target=kit or plan)
    return render(
        request,
        "kits/definition_form.html",
        {
            "plan": plan,
            "kit": kit,
            "cold": cold,
            "form": form,
            "page_title": title,
            "cancel_url": back,
            "destructive": destructive,
            "submit": title if kit else _("Save draft"),
            "lines": kit.lines.select_related("container") if kit else [],
        },
    )


@staff_form(MANAGERS)
def create(request, studies, data, pk):
    plan = get_object_or_404(
        VisitPlan.objects.select_related("protocol__study"),
        pk=pk,
        protocol__study__in=studies,
        protocol__published_at__isnull=False,
    )
    containers = list(plan.requirements.filter(container__isnull=True))
    form = DefinitionForm(data, containers=containers)
    return _form(
        request,
        plan,
        form,
        _("New kit"),
        lambda: definitions.create_definition(request.user, plan, **form.values()),
        cold=_cold(containers),
    )


ACTIONS = {
    "kit-component-add": (gettext_lazy("Add component"), ComponentForm, definitions.add_component),
    "kit-definition-approve": (
        gettext_lazy("Approve kit"),
        ReasonForm,
        definitions.approve_definition,
    ),
    "kit-definition-retire": (
        gettext_lazy("Retire kit"),
        ReasonForm,
        definitions.retire_definition,
    ),
}


@staff_form(MANAGERS)
def change(request, studies, data, pk):
    title, form_class, save = ACTIONS[request.resolver_match.url_name]
    kit = get_object_or_404(
        KitDefinition.objects.select_related("plan__protocol__study"), pk=pk, study__in=studies
    )
    retire = save is definitions.retire_definition
    if data is None and (
        kit.state == KitDefinition.State.RETIRED
        or (not retire and kit.state != KitDefinition.State.DRAFT)
    ):
        raise Http404
    form = form_class(data, initial={"expected_revision": kit.revision})
    return _form(
        request,
        kit.plan,
        form,
        title,
        lambda: save(request.user, kit, **form.cleaned_data),
        kit=kit,
        destructive=retire,
        cold=_cold(kit.plan.requirements.all()),
    )
