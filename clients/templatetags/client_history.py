"""Display client audit events without changing their recorded action codes."""

from django import template
from django.utils.translation import gettext_lazy as _

from core.templatetags.ui import action_label

register = template.Library()

EVENT_LABELS = {
    "client.created": _("Client created"),
    "client.updated": _("Client updated"),
    "client_contact.added": _("Client contact added"),
    "client_contact.updated": _("Client contact updated"),
    "site.created": _("Site created"),
    "site.updated": _("Site updated"),
    "portal_access.set": _("Portal access set"),
    "portal_access.reset": _("Portal access reset"),
}


@register.filter
def client_event_label(code):
    return EVENT_LABELS[code] if code in EVENT_LABELS else action_label(code)
