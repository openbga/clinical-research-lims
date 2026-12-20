"""Review seeded result corrections from the supervisor's study tab."""

import csv

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, pick
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_study_history(page: Page, view: View, sign_in_as):
    from studies.models import Study

    study = Study.objects.get(code="AURORA-01")
    sign_in_as("supervisor")
    page.goto(reverse("study-detail", args=[study.pk]))
    tab = page.locator(".vr-section-tabs").get_by_role("link", name="Change history")
    tab.press("Enter")
    expect(tab).to_have_attribute("aria-current", "page")
    pick(field(page, "Shortcut"), "corrections")
    page.get_by_role("button", name="Apply", exact=True).press("Enter")
    changes = page.locator('table[aria-labelledby="changes"] tbody')
    row = changes.get_by_role("row").filter(has_text="Correct a transposition.")
    expect(row).to_contain_text("2.63 AU")
    expect(row).to_contain_text("2.36 AU")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if not view.phone:
        assert changes.evaluate(
            "el => { const box = el.closest('.vr-table-wrap'); "
            "return box.scrollWidth <= box.clientWidth; }"
        )
    with page.expect_download() as download:
        page.get_by_role("link", name="Download CSV").click()
    with download.value.path().open(encoding="utf-8") as file:
        actions = [r["action"] for r in csv.DictReader(file)]
    assert actions.count("result.submitted") == 2
    row.get_by_role("link", name="Result submitted").press("Enter")
    expect(page.locator("main")).to_contain_text("Correct a transposition.")
    page.go_back()
    page.get_by_role("button", name="Record review").press("Enter")
    dialog = page.get_by_role("dialog", name="Record review")
    pick(field(dialog, "Outcome"), "clear")
    field(dialog, "Review note").fill("Checked the changes against the source.")
    dialog.get_by_role("button", name="Record review").press("Enter")
    reviews = page.locator('table[aria-labelledby="reviews"]')
    expect(reviews).to_contain_text("No findings")
    expect(reviews).to_contain_text("Corrections")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_study_history_help_and_release_notes(page: Page, sign_in_as):
    from test_language import choose

    from studies.models import Study

    study = Study.objects.get(code="AURORA-01")
    sign_in_as("supervisor")
    url = reverse("study-history", args=[study.pk], query={"shortcut": "corrections"})
    for language, action, task, title in [
        ("English", "Result submitted", "Check corrections", "Review changes to a study"),
        (
            "Español",
            "Resultado enviado",
            "Comprobar las correcciones",
            "Revisar los cambios de un estudio",
        ),
        (
            "Deutsch",
            "Ergebnis eingereicht",
            "Korrekturen prüfen",
            "Änderungen an einer Studie prüfen",
        ),
        (
            "Français",
            "Résultat soumis",
            "Vérifier les corrections",
            "Examiner les modifications d’une étude",
        ),
    ]:
        page.goto(url)
        if language != "English":
            choose(page, language)
        expect(
            page.locator('table[aria-labelledby="changes"]').get_by_role("link", name=action)
        ).to_have_count(2)
        for width in (360, 430, 1280):
            page.set_viewport_size({"width": width, "height": 850})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
        panel = page.locator("#vr-documentation")
        expect(panel.get_by_text(task, exact=True)).to_be_visible()
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()
        page.goto(reverse("whats-new"))
        expect(page.locator(".vr-change-list .vr-change-title", has_text=title)).to_have_count(1)
    assert page.console_errors == []
