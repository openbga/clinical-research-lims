"""First-party account pages follow the selected language through sign-in and validation."""

import re
from dataclasses import dataclass

import pytest
from conftest import demo_password
from django.urls import reverse
from django.utils.translation import override
from helpers import field, make_user
from playwright.sync_api import Page, expect

from accounts.roles import ROLE_LABELS, role_label

pytestmark = pytest.mark.django_db(transaction=True)

USERNAME = "synthetic_analyst"


@dataclass(frozen=True)
class AccountText:
    option: str
    sign_in: str
    login_placeholder: str
    password: str
    account_hint: str
    sign_in_error: str
    reset: str
    email_code_link: str
    emailed_code: str
    history: str
    denied: str
    sessions: str
    current_browser: str
    change_password: str
    password_hint: str
    short_password: str
    study_manager: str


TEXT = {
    "en": AccountText(
        "English",
        "Sign in",
        "Username or email",
        "Password",
        "Use the account your laboratory issued to you.",
        "The username and/or password you specified are not correct.",
        "Reset password",
        "Email me a sign-in code",
        "Sign in with an emailed code",
        "Sign-in history",
        "Password not accepted",
        "Where you are signed in",
        "This browser",
        "Change Password",
        "Your password must contain at least 15 characters.",
        "This password is too short. It must contain at least 15 characters.",
        "Study manager",
    ),
    "es": AccountText(
        "Español",
        "Iniciar sesión",
        "Usuario o correo electrónico",
        "Contraseña",
        "Use la cuenta que le proporcionó su laboratorio.",
        "El usuario y/o la contraseña que ha indicado no son correctos.",
        "Restablecer contraseña",
        "Recibir un código por correo electrónico",
        "Iniciar sesión con un código enviado por correo electrónico",
        "Historial de inicios de sesión",
        "Contraseña rechazada",
        "Sesiones abiertas",
        "Este navegador",
        "Cambiar la contraseña",
        "Su contraseña debe tener al menos 15 caracteres.",
        "Esta contraseña es demasiado corta. Debe tener al menos 15 caracteres.",
        "Responsable del estudio",
    ),
    "de": AccountText(
        "Deutsch",
        "Anmelden",
        "Anmeldename oder E-Mail",
        "Passwort",
        "Verwenden Sie das Konto, das Ihnen Ihr Labor eingerichtet hat.",
        "Der Anmeldename und/oder das Passwort sind leider falsch.",
        "Passwort zurücksetzen",
        "Anmeldecode per E-Mail erhalten",
        "Mit einem Code per E-Mail anmelden",
        "Anmeldeverlauf",
        "Passwort nicht akzeptiert",
        "Aktive Sitzungen",
        "Dieser Browser",
        "Passwort ändern",
        "Ihr Passwort muss mindestens 15 Zeichen enthalten.",
        "Dieses Passwort ist zu kurz. Es muss mindestens 15 Zeichen enthalten.",
        "Studienleitung",
    ),
    "fr": AccountText(
        "Français",
        "Se connecter",
        "Nom d'utilisateur ou e-mail",
        "Mot de passe",
        "Utilisez le compte fourni par votre laboratoire.",
        "Le pseudo et/ou le mot de passe sont incorrects.",
        "Réinitialiser le mot de passe",
        "Recevoir un code par e-mail",
        "Se connecter avec un code reçu par e-mail",
        "Historique des connexions",
        "Mot de passe refusé",
        "Sessions ouvertes",
        "Ce navigateur",
        "Modifier le mot de passe",
        "Votre mot de passe doit comporter au moins 15 caractères.",
        "Ce mot de passe est trop court. Il doit comporter au moins 15 caractères.",
        "Responsable de l’étude",
    ),
}


def check_page(page: Page, language: str, heading: str) -> None:
    expect(page.locator("html")).to_have_attribute("lang", language)
    expect(page.get_by_role("heading", level=1, name=heading, exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("language", TEXT)
def test_account_journey_in_selected_language(page: Page, view, language, settings):
    # Open the sign-in code and recovery forms without sending any email.
    settings.ACCOUNT_LOGIN_BY_CODE_ENABLED = True
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    labels = TEXT[language]
    test_password = demo_password()
    make_user(USERNAME, test_password, "study_manager")
    page.goto(reverse("account_login"))
    if language != "en":
        menu = page.locator("[data-vr-language]")
        menu.locator("[data-bs-toggle]").click()
        menu.get_by_role("button", name=labels.option, exact=True).click()
    check_page(page, language, labels.sign_in)
    expect(page.get_by_text(labels.account_hint, exact=True)).to_be_visible()
    if view.phone:
        for width in (360, 430):
            page.set_viewport_size({**view.viewport, "width": width})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        page.set_viewport_size(view.viewport)

    page.goto(reverse("account_reset_password"))
    check_page(page, language, labels.reset)
    page.goto(reverse("account_login"))
    page.get_by_role("link", name=labels.email_code_link, exact=True).click()
    check_page(page, language, labels.emailed_code)

    page.goto(reverse("account_login") + "?next=" + reverse("account-sign-ins"))
    login = page.get_by_placeholder(labels.login_placeholder, exact=True)
    password = field(page, labels.password)
    submit = page.get_by_role("button", name=labels.sign_in, exact=True)
    login.fill(USERNAME)
    password.fill(test_password + "!")
    submit.click()
    check_page(page, language, labels.sign_in)
    expect(page.get_by_text(labels.sign_in_error, exact=True)).to_be_visible()
    login.fill(USERNAME)
    password.fill(test_password)
    submit.click()
    expect(page).to_have_url(re.compile(r"/account/sign-ins/$"))
    check_page(page, language, labels.history)
    expect(page.get_by_text(labels.denied, exact=True)).to_be_visible()

    page.get_by_role("main").get_by_role("link", name=labels.sessions, exact=True).click()
    check_page(page, language, labels.sessions)
    expect(page.get_by_text(labels.current_browser, exact=True)).to_be_visible()

    page.goto(reverse("account_change_password"))
    check_page(page, language, labels.change_password)
    expect(page.get_by_text(labels.password_hint, exact=True)).to_be_visible()
    for name, value in (
        ("oldpassword", test_password),
        ("password1", test_password[:3]),
        ("password2", test_password[:3]),
    ):
        page.get_by_role("main").locator(f'input[name="{name}"]').fill(value)
    page.get_by_role("main").get_by_role("button", name=labels.change_password, exact=True).click()
    expect(page.locator("#id_password1_error")).to_contain_text(labels.short_password)
    check_page(page, language, labels.change_password)
    assert page.console_errors == []

    with override(language):
        assert role_label("study_manager") == labels.study_manager
        assert ROLE_LABELS["study_manager"] == "Study manager"
