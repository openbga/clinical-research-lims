"""Announcements showing now for whoever is looking at the page.

  {% load announcements %}{% announcements %}
  {% announcements placement="aside" %}   sign-in page, beside the form

Used on the sign-in page, the staff dashboard and the client portal home page. The audience is
taken from the request's account in core.announcements, not from the page that renders the tag.
The `announcement_text` filter renders a message: plain text, with **bold** as its only mark.
"""

import re

from django import template
from django.template.defaultfilters import linebreaksbr
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _

from core.announcements import announcements_for

register = template.Library()

# **words** on one line, with no space just inside the marks.
BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")


@register.filter
def announcement_text(value):
    """An announcement's message as HTML: the whole text escaped first, then **words** wrapped
    as <strong> and line breaks kept. No other markup; marks without a pair stay as typed."""
    return linebreaksbr(mark_safe(BOLD.sub(r"<strong>\1</strong>", escape(value))))


@register.inclusion_tag("includes/announcements.html", takes_context=True)
def announcements(context, placement=""):
    """placement="aside": the sign-in page's box beside the form, which keeps the form's height and
    scrolls inside (layouts/entrance.html, entrance_aside)."""
    user = getattr(context.get("request"), "user", None)
    return {
        "announcements": list(announcements_for(user)) if user is not None else [],
        "placement": placement,
    }


@register.simple_tag(takes_context=True)
def demo_picker(context):
    """Offer only the choices already published in the current public demo notice.

    No environment variables or account records are read. If the notice is withdrawn,
    edited into an unrecognized format or absent, the normal sign-in page stands alone.
    """
    from django import forms

    from accounts.roles import ROLES, role_label
    from core.management.commands.seed_demo import ACCOUNTS_ANNOUNCEMENT, ANNOUNCED_ACCOUNTS

    user = context["request"].user
    if user.is_authenticated:
        return None
    notice = announcements_for(user).filter(title=ACCOUNTS_ANNOUNCEMENT).first()
    if not notice or not notice.body.startswith("Public demonstration with synthetic data."):
        return None
    password = re.search(r"^Password for each: (.+)$", notice.body, re.MULTILINE)
    names = set(re.findall(r"^\*\*(demo_\w+)\*\*: ", notice.body, re.MULTILINE))
    labels = {
        **{role: role_label(role) for role in ROLES},
        "client": _("Site coordinator"),
        "client_site": _("Site coordinator · restricted site"),
    }
    choices = [
        (name, labels[name.removeprefix("demo_")])
        for name, _ in ANNOUNCED_ACCOUNTS
        if name in names
    ]
    if not password or not choices:
        return None

    class DemoChoice(forms.Form):
        role = forms.ChoiceField(
            label=_("Demo account"),
            choices=[("", _("Choose a role to fill the form")), *choices],
            required=False,
        )

    return {"role": DemoChoice()["role"], "published": password[1]}
