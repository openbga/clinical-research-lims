"""Personal API tokens in the staff account menu."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core.concurrency import one_reading, reading_account
from core.forms import StaffChoiceField, StyledForm
from core.lab_profile_forms import GroupedForm
from core.lookups import RemoteSelect, staff_label

from . import api_tokens
from .confirmation import ConfirmIdentity
from .models import User
from .roles import has_role, require_role


class TokenAccountChoice(StaffChoiceField):
    # Keep the username in view even when two people have the same name.
    label_from_instance = staticmethod(staff_label)


class IssueTokenForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    groups = ((gettext_lazy("API token"), ["account", "label", "end_date"]),)
    account = TokenAccountChoice(
        label=gettext_lazy("Staff account"),
        queryset=User.objects.none(),
        widget=RemoteSelect("token-accounts"),
        empty_label=gettext_lazy("Choose a staff member"),
        help_text=gettext_lazy("The token uses this account’s current study access."),
    )
    label = forms.CharField(
        label=gettext_lazy("Label"),
        max_length=64,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        help_text=gettext_lazy(
            "Use a distinct label for this account. Leave out study and personal details."
        ),
    )
    end_date = forms.DateField(
        label=gettext_lazy("End date"),
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text=gettext_lazy("Last day of use. Choose today or up to 365 days from today."),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = api_tokens.eligible_accounts()


@transaction.non_atomic_requests
@login_required
@never_cache
@require_GET
def tokens_page(request):
    with one_reading():
        actor = reading_account(request)
        tokens = api_tokens.visible_tokens(actor).order_by("-issued_at", "-pk")
        return render(
            request,
            "accounts/api_tokens.html",
            {
                "page_title": _("API tokens"),
                "can_issue": has_role(actor, "admin"),
                "tokens": Paginator(tokens, 25).get_page(request.GET.get("page")),
            },
        )


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@sensitive_variables("secret")
def issue(request):
    require_role(request.user, "admin")
    form = IssueTokenForm(request.POST if request.method == "POST" else None)
    context = {"page_title": _("Issue token"), "cancel_url": reverse("account-api-tokens")}
    if form.is_bound and form.is_valid():
        data = form.cleaned_data
        try:
            token, secret = api_tokens.issue_token(
                actor=request.user,
                account_id=data["account"].pk,
                label=data["label"],
                end_date=data["end_date"],
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            # Render this answer directly. Never put the credential in a redirect,
            # Django message or session, even temporarily.
            return render(
                request,
                "accounts/api_token_issue.html",
                {**context, "token": token, "secret": secret},
            )
    return render(request, "accounts/api_token_issue.html", {**context, "form": form})


@login_required
@require_POST
def revoke(request, token_id):
    try:
        api_tokens.revoke_token(actor=request.user, token_id=token_id)
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, _("Token revoked."))
    return redirect("account-api-tokens")
