"""Display the same worklist state in a grid row and a record header."""

from django import template

from results.selectors import TONES, State

register = template.Library()


@register.filter
def result_status(state):
    return {"label": State(state).label, "tone": TONES[state]}
