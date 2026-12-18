"""Show an authorized person's unsaved text only on the immediate response."""

from django import forms
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from accounts.confirmation import ConfirmationField
from core import access
from core.models import AccessKind

from .locking import LOCKED


@sensitive_variables()
def locked_form(request, form, back, *, target=None):
    """Call after checking current role and scope. Never echo a file or a proof of identity."""
    submitted = []
    if form.is_bound:
        for field in form.visible_fields():
            if (
                field.field.disabled
                # A selected record posts only a database key. Do not echo it or fetch a label.
                or isinstance(
                    field.field, (ConfirmationField, forms.FileField, forms.ModelChoiceField)
                )
                or isinstance(field.field.widget, forms.PasswordInput)
            ):
                continue
            if isinstance(field.field, forms.MultipleChoiceField):
                choices = dict(field.field.choices)
                values = form.data.getlist(field.html_name)
                if values:
                    submitted.append(
                        (field.label, ", ".join(str(choices.get(v, v)) for v in values))
                    )
                continue
            text = form.data.get(field.html_name)
            if text and text.strip():
                if isinstance(field.field, forms.ChoiceField):
                    text = dict(field.field.choices).get(text, text)
                submitted.append((field.label, text))
    if not submitted:
        messages.warning(request, LOCKED)
        return redirect(back)
    if target is not None:
        access.note(request, AccessKind.RECORD, target=target)
    return render(
        request,
        "studies/locked_form.html",
        {
            "layout": "layouts/portal.html" if request.user.client_id else "base.html",
            "page_title": _("Study locked"),
            "submitted": submitted,
            "cancel_url": back,
        },
    )
