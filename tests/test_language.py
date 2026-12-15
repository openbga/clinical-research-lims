"""Language choice is browser presentation only, with no alternate application routes."""

from datetime import date, datetime
from decimal import Decimal

import pytest
from django import forms
from django.conf import settings
from django.template import Context, Template
from django.test import Client
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.cache import has_vary_header

from core.models import SecondFactorRule

LANGUAGES = [("en", "Help"), ("es", "Ayuda"), ("de", "Hilfe"), ("fr", "Aide")]


class TestRequestLanguageIsolation:
    @pytest.fixture(scope="class", params=["de", None])
    @classmethod
    def incoming_language(cls, request):
        with translation.override(request.param):
            yield request.param
            # Class teardown runs after the per-test language fixture restores the locale.
            assert translation.get_language() == request.param

    @pytest.mark.django_db
    def test_localized_request_restores_language(self, client, incoming_language):
        assert translation.get_language() == incoming_language
        page = client.get(reverse("account_login"), HTTP_ACCEPT_LANGUAGE="fr")
        assert page.status_code == 200
        assert page["Content-Language"] == "fr"
        assert 'aria-label="Aide"' in page.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize(("code", "help_label"), LANGUAGES)
def test_sign_in_and_shells_use_browser_language_on_existing_routes(
    code, help_label, client, staff, client_org, portal_user
):
    client_org.name = "Synthetic 1.0050"
    client_org.save()
    for user, path in (
        (None, "/accounts/login/"),
        (staff("example-language", "analyst"), "/"),
        (portal_user(client_org), "/portal/"),
    ):
        if user:
            client.force_login(user)
        response = client.get(path, HTTP_ACCEPT_LANGUAGE=f"{code}-XX,{code};q=0.8")
        assert response.status_code == 200
        assert response["Content-Language"] == code
        assert has_vary_header(response, "Accept-Language")
        assert has_vary_header(response, "Cookie")
        text = response.content.decode()
        assert f'<html lang="{code}"' in text and f'aria-label="{help_label}"' in text
        assert 'action="/language/"' in text and "data-vr-language" in text
        assert f'value="{code}" lang="{code}" class="dropdown-item" aria-current="true"' in text
        assert all(name in text for name in ("English", "Español", "Deutsch", "Français"))
        if user:
            assert user.get_username() in text
            assert "no-store" in response["Cache-Control"]
        if path == "/portal/":
            assert client_org.name in text


@pytest.mark.django_db
def test_only_a_csrf_protected_post_can_choose_a_supported_language():
    client = Client(enforce_csrf_checks=True)
    url = reverse("set-language")
    login = reverse("account_login")
    app = client.get(login, HTTP_ACCEPT_LANGUAGE="it")
    assert app["Content-Language"] == "en"
    assert client.get(url, {"language": "es"}).status_code == 405
    assert client.post(url, {"language": "de"}).status_code == 403
    assert settings.LANGUAGE_COOKIE_NAME not in client.cookies
    csrf = {"csrfmiddlewaretoken": client.cookies[settings.CSRF_COOKIE_NAME].value}
    for code in ("", "it", "es-MX", "DE"):
        assert client.post(url, {"language": code, **csrf}).status_code == 400
        assert settings.LANGUAGE_COOKIE_NAME not in client.cookies
    destination = login + "?next=%2Fclients%2F&tab=2"
    response = client.post(url, {"language": "es", "next": destination, **csrf})
    assert response.status_code == 302 and response.url == destination
    cookie = response.cookies[settings.LANGUAGE_COOKIE_NAME]
    assert cookie.value == "es" and cookie["max-age"] == 365 * 24 * 60 * 60
    assert cookie["httponly"] and cookie["samesite"] == "Lax"
    assert "no-store" in response["Cache-Control"]
    assert client.get(destination, HTTP_ACCEPT_LANGUAGE="de")["Content-Language"] == "es"
    # Keeping a form in the tab skips navigation and still updates the next request.
    response = client.post(url, {"language": "fr", "stay": "1", **csrf})
    assert response.status_code == 204 and "Location" not in response
    assert client.get(login)["Content-Language"] == "fr"
    assert Client().get(login)["Content-Language"] == "en"


@pytest.mark.django_db
def test_untrusted_return_paths_use_the_home_page_and_never_a_referer(client, settings):
    settings.LANGUAGE_COOKIE_SECURE = True
    for target in (
        "",
        "relative",
        "//example.invalid",
        "https://example.invalid/",
        "https://testserver/",
        r"/\example.invalid",
        "///example.invalid",
        "javascript:void(0)",
    ):
        response = client.post(
            reverse("set-language"),
            {"language": "fr", "next": target},
            HTTP_REFERER="https://example.invalid",
            secure=True,
        )
        assert response.status_code == 302 and response.url == "/"
        assert response.cookies[settings.LANGUAGE_COOKIE_NAME]["secure"]


@pytest.mark.django_db
def test_an_enrolment_hold_keeps_the_same_gate(client, staff):
    SecondFactorRule.objects.update_or_create(pk=1, defaults={"staff": True})
    client.force_login(staff("example-held", "analyst"))
    setup = reverse("account-second-factor")
    page = client.get(setup)
    assert page.status_code == 200 and b"data-vr-language" not in page.content
    response = client.post(reverse("set-language"), {"language": "fr", "next": "/"})
    assert response.status_code == 302 and response.url == setup
    assert settings.LANGUAGE_COOKIE_NAME not in response.cookies


@pytest.mark.parametrize("code", [code for code, _ in LANGUAGES])
def test_language_does_not_reinterpret_the_same_form_or_decimal(code):
    with translation.override(code):
        assert forms.DateField().clean("2026-03-04") == date(2026, 3, 4)
        assert forms.DateField().clean("03/04/2026") == date(2026, 3, 4)
        with pytest.raises(forms.ValidationError):
            forms.DateField().clean("15/04/2026")
        local = forms.DateTimeField().clean("03/04/2026 10:15")
        assert local == timezone.make_aware(datetime(2026, 3, 4, 10, 15))
        assert timezone.get_current_timezone_name() == settings.TIME_ZONE
        number = Decimal("1234.5000")
        assert Template("{{ number }}").render(Context({"number": number})) == "1234.5000"
        assert str(forms.DecimalField().clean("1234.5000")) == "1234.5000"
        with pytest.raises(forms.ValidationError):
            forms.DecimalField().clean("1234,5000")
