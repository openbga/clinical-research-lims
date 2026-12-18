"""Result displays shared across the worklist and record pages."""

from django import template
from django.utils.html import format_html

from results.models import InstrumentStatus, RangeIndicator
from results.ranges import limits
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


@register.filter
def range_label(indicator):
    return RangeIndicator(indicator).label


@register.filter
def range_summary(entry):
    label = entry.get_range_indicator_display()
    if entry.reference_range_id:
        return f"{label} · {limits(entry.reference_range)}"
    return label
