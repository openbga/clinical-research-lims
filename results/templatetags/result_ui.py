"""Result displays shared across the worklist and record pages."""

from django import template
from django.utils.html import format_html

from results.models import InstrumentStatus
from results.selectors import TONES, State

register = template.Library()


@register.filter
def result_status(state):
    return {"label": State(state).label, "tone": TONES[state]}


@register.filter
def instrument_status(state):
    return InstrumentStatus(state)


@register.filter
def result_history_title(value):
    """Keep spacing-only corrections distinguishable inside the shared history item."""
    return format_html('<span class="vr-verbatim">{}</span>', value)
