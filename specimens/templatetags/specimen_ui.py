"""Container labels shared by receiving and the site portal."""

from django import template

register = template.Library()


@register.filter
def container_codes(first):
    """Show the first test first, even if an earlier test moved onto this container."""
    if first is None:
        return ""
    return ", ".join([first.test_code, *(row.test_code for row in first.additional_tests.all())])
