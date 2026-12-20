"""Display study history in the reader's language while keeping its action codes."""

from django import template
from django.utils.translation import gettext_lazy as _

from core.templatetags.ui import action_label

register = template.Library()

EVENT_LABELS = {
    "result.submitted": _("Result submitted"),
    "result.returned": _("Result returned"),
    "result.released": _("Result released"),
    "result.repeat_requested": _("Repeat requested"),
    "result.request_closed": _("Request closed"),
    "result.request_reopened": _("Request reopened"),
    "result.notification_recorded": _("Notification recorded"),
    "result.notification_corrected": _("Notification corrected"),
    "specimen.registered": _("Specimen registered"),
    "specimen.missing": _("Specimen missing"),
    "specimen.received": _("Specimen received"),
    "specimen.rejected": _("Specimen rejected"),
    "specimen.arrival_recorded": _("Arrival recorded"),
    "specimen.arrival_corrected": _("Arrival corrected"),
    "specimen.timing_reviewed": _("Collection time reviewed"),
    "specimen.kit_reviewed": _("Kit issue reviewed"),
    "custody.recorded": _("Custody recorded"),
    "shipment.declared": _("Shipment declared"),
    "discrepancy.opened": _("Discrepancy opened"),
    "discrepancy.resolved": _("Discrepancy resolved"),
    "discrepancy.assigned": _("Discrepancy assigned"),
    "discrepancy.answered": _("Discrepancy answered"),
    "transfer.specification": _("Transfer specification recorded"),
    "transfer.prepared": _("Transfer prepared"),
    "transfer.sent": _("Transfer sent"),
    "transfer.accepted": _("Transfer accepted"),
    "transfer.rejected": _("Transfer rejected"),
    "transfer.void": _("Transfer voided"),
    "transfer.compared": _("Acknowledgement compared"),
    "transfer.acknowledgement_reviewed": _("Acknowledgement reviewed"),
    "study.created": _("Study created"),
    "study.lab_kits_enabled": _("Laboratory kits enabled"),
    "study.member_added": _("Study member added"),
    "study.assignment_restored": _("Study assignment restored"),
    "study.assignment_suspended": _("Study assignment suspended"),
    "study.site_added": _("Study site added"),
    "study.site_restored": _("Study site restored"),
    "study.site_suspended": _("Study site suspended"),
    "study.range_recorded": _("Reference range recorded"),
    "study.range_corrected": _("Reference range corrected"),
    "study.alert_limit_recorded": _("Alert limits recorded"),
    "study.alert_limit_corrected": _("Alert limits corrected"),
    "study.locked": _("Study locked"),
    "study.reopened": _("Study reopened"),
    "study.site_test_shown": _("Test shown to sites"),
    "study.site_test_hidden": _("Test hidden from sites"),
    "study.site_recipient_added": _("Result recipient added"),
    "study.site_recipient_removed": _("Result recipient removed"),
    "study.test_protected": _("Test protected"),
    "study.result_access_granted": _("Result access granted"),
    "study.result_access_revoked": _("Result access revoked"),
    "protocol.drafted": _("Protocol drafted"),
    "protocol.amendment_started": _("Protocol amendment started"),
    "protocol.version_edited": _("Protocol version edited"),
    "protocol.visit_added": _("Protocol visit added"),
    "protocol.visit_edited": _("Protocol visit edited"),
    "protocol.visit_removed": _("Protocol visit removed"),
    "protocol.requirement_added": _("Protocol requirement added"),
    "protocol.test_added": _("Test added to container"),
    "protocol.test_moved": _("Test moved"),
    "protocol.requirement_edited": _("Protocol requirement edited"),
    "protocol.requirement_removed": _("Protocol requirement removed"),
    "protocol.published": _("Protocol published"),
    "participant.registered": _("Participant registered"),
    "visit.scheduled": _("Visit scheduled"),
    "visit.missed": _("Visit missed"),
    "visit.cancelled": _("Visit cancelled"),
    "visit.restored": _("Visit restored"),
}


@register.filter
def study_event_label(code):
    return EVENT_LABELS[code] if code in EVENT_LABELS else action_label(code)
