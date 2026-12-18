"""Shared-container workflow labels translate around literal study and test data."""

import re
from html import unescape

import pytest
from django.conf import settings
from django.contrib.auth.models import Permission
from django.template.loader import render_to_string
from django.test import Client
from django.test.html import parse_html
from django.urls import reverse
from django.utils import translation

from accounts.models import User
from accounts.roles import MASKING_CAPABILITY
from clients.models import PortalAccess
from results.models import Decision, Disposition
from results.services import decide_request, submit_result
from results.tests.factories import make_grouped_team, make_grouped_visit, release_result, worker
from specimens import services as receiving
from specimens.tests.factories import arrival, manifest
from studies import masking, protocols
from studies.tests.closeout_helpers import lock

LANGUAGES = {
    "es": {
        "actions": "Acciones para MX1 en Baseline",
        "add": "Añadir prueba",
        "move": "Mover prueba",
        "destination": "Recipiente de destino",
        "choose": "Seleccionar un recipiente",
        "separate": "Recipiente separado",
        "containers": "2 recipientes previstos",
        "test_codes": "Códigos de prueba",
        "laboratory_results": "Resultados de laboratorio",
        "requests": ["0 solicitudes de prueba", "1 solicitud de prueba", "4 solicitudes de prueba"],
        "closed_counts": [
            "0 solicitudes cerradas sin resultado",
            "1 solicitud cerrada sin resultado",
            "4 solicitudes cerradas sin resultado",
        ],
        "entry": "Registrar resultado",
        "amend": "Modificar resultado",
        "amendment_pending": "Modificación pendiente",
        "release_history": "La revisión 1 permanece en el historial.",
        "transfers_of_test": "las transferencias de esta prueba",
        "pause": "se suspenden",
        "independent_reviewer": "un revisor independiente",
        "other_test_transfers": "Las demás pruebas aptas pueden enviarse.",
        "unsent_file": "Todo archivo sin enviar que incluya la versión liberada anterior",
        "stale": "obsoleto",
        "review": "Revisar resultado",
        "record_decision": "Registrar decisión",
        "returned": "Devolver para corregir",
        "close": "Cerrar sin resultado",
        "closed": "Cerrada sin resultado",
        "closure": "Motivo del cierre",
        "last_value": "Último valor sin liberar",
        "reopen": "Reabrir solicitud",
        "reopened": "Solicitud reabierta",
        "reason": "Motivo",
        "required": "Este campo es obligatorio.",
        "invalid_code": "Seleccione un código de la lista de esta prueba.",
        "cancel": "Cancelar",
        "masked": "Enmascarado",
        "denied": "No tiene acceso a esta página",
        "change_title": "Gestionar varias pruebas en un recipiente",
        "change_summary": "Agrupe las pruebas en un mismo recipiente previsto",
        "change_notes": "Haga una copia de seguridad y ensaye las migraciones",
        "technical_notes": "Notas técnicas",
        "results_link": "Ir a Resultados",
    },
    "de": {
        "actions": "Aktionen für MX1 in Baseline",
        "add": "Test hinzufügen",
        "move": "Test verschieben",
        "destination": "Zielbehälter",
        "choose": "Behälter auswählen",
        "separate": "Separater Behälter",
        "containers": "2 erwartete Behälter",
        "test_codes": "Testcodes",
        "laboratory_results": "Laborergebnisse",
        "requests": ["0 Testaufträge", "1 Testauftrag", "4 Testaufträge"],
        "closed_counts": [
            "0 Aufträge ohne Ergebnis geschlossen",
            "1 Auftrag ohne Ergebnis geschlossen",
            "4 Aufträge ohne Ergebnis geschlossen",
        ],
        "entry": "Ergebnis erfassen",
        "amend": "Ergebnis ändern",
        "amendment_pending": "Änderung ausstehend",
        "release_history": "Revision 1 bleibt im Verlauf erhalten.",
        "transfers_of_test": "Transfers für diesen Test",
        "pause": "ausgesetzt",
        "independent_reviewer": "eine unabhängige Person",
        "other_test_transfers": "Andere transferfähige Tests können weiterhin übermittelt werden.",
        "unsent_file": "Jede noch nicht übermittelte Datei mit der früheren Freigabe",
        "stale": "veraltet",
        "review": "Ergebnis prüfen",
        "record_decision": "Entscheidung erfassen",
        "returned": "Zur Korrektur zurückgeben",
        "close": "Ohne Ergebnis schließen",
        "closed": "Ohne Ergebnis geschlossen",
        "closure": "Grund für den Abschluss",
        "last_value": "Letzter nicht freigegebener Wert",
        "reopen": "Auftrag wieder öffnen",
        "reopened": "Auftrag wieder geöffnet",
        "reason": "Grund",
        "required": "Dieses Feld ist zwingend erforderlich.",
        "invalid_code": "Wählen Sie einen Code aus der Liste für diesen Test.",
        "cancel": "Abbrechen",
        "masked": "Maskiert",
        "denied": "Sie haben keinen Zugriff auf diese Seite",
        "change_title": "Mehrere Tests pro Behälter verfolgen",
        "change_summary": "Gruppieren Sie Tests auf einem erwarteten Behälter",
        "change_notes": "Erstellen Sie eine Sicherung und erproben Sie die Migrationen",
        "technical_notes": "Technische Hinweise",
        "results_link": "Zu „Ergebnisse“",
    },
    "fr": {
        "actions": "Actions pour MX1 dans Baseline",
        "add": "Ajouter une analyse",
        "move": "Déplacer l’analyse",
        "destination": "Contenant de destination",
        "choose": "Choisir un contenant",
        "separate": "Contenant distinct",
        "containers": "2 contenants attendus",
        "test_codes": "Codes d’analyse",
        "laboratory_results": "Résultats de laboratoire",
        "requests": ["0 demande d’analyse", "1 demande d’analyse", "4 demandes d’analyse"],
        "closed_counts": [
            "0 demande close sans résultat",
            "1 demande close sans résultat",
            "4 demandes closes sans résultat",
        ],
        "entry": "Saisir un résultat",
        "amend": "Modifier le résultat",
        "amendment_pending": "Modification en attente",
        "release_history": "La révision 1 reste dans l’historique.",
        "transfers_of_test": "transferts pour cette analyse",
        "pause": "suspend",
        "independent_reviewer": "une personne indépendante",
        "other_test_transfers": "Les autres analyses admissibles peuvent toujours être envoyées.",
        "unsent_file": "Tout fichier non envoyé qui contient la version précédemment libérée",
        "stale": "obsolète",
        "review": "Vérifier le résultat",
        "record_decision": "Enregistrer la décision",
        "returned": "Renvoyer pour correction",
        "close": "Clore sans résultat",
        "closed": "Close sans résultat",
        "closure": "Motif de clôture",
        "last_value": "Dernière valeur non libérée",
        "reopen": "Rouvrir la demande",
        "reopened": "Demande rouverte",
        "reason": "Motif",
        "required": "Ce champ est obligatoire.",
        "invalid_code": "Choisissez un code dans la liste de cette analyse.",
        "cancel": "Annuler",
        "masked": "Masqué",
        "denied": "Vous n’avez pas accès à cette page",
        "change_title": "Suivre plusieurs analyses sur un contenant",
        "change_summary": "Regroupez les analyses sur un même contenant attendu",
        "change_notes": "Effectuez une sauvegarde et répétez les migrations",
        "technical_notes": "Notes techniques",
        "results_link": "Aller à « Résultats »",
    },
}

DIALOG = {"X-VR-Form": "1"}


def _url(route, record):
    return reverse(route, args=[record.pk])


def _body(response, language, status=200):
    assert response.status_code == status
    assert response["Content-Language"] == language
    return unescape(response.content.decode())


def _dialog(browser, url, language, title, submit=None):
    response = browser.get(url, headers=DIALOG)
    body = _body(response, language)
    assert "<!doctype html>" not in body
    assert f'data-vr-form-url="{url}" data-vr-form-size="lg"' in body
    assert parse_html(f'<h1 class="vr-page-title">{title}</h1>') in parse_html(body)
    if submit:
        assert parse_html(
            f'<button class="btn btn-primary" type="submit">{submit}</button>'
        ) in parse_html(body)
    return response


def _proof(response):
    form = response.context["form"]
    data = {field.html_name: field.value() for field in form.hidden_fields()}
    assert data.keys() == {"token", "expected_revision", "expected_sequence"}
    assert len(data["token"]) == 64
    return data


def _saved(browser, route, destination, data):
    response = browser.post(route, data, headers=DIALOG)
    assert response.status_code == 204
    assert response["HX-Redirect"] == destination


@pytest.mark.django_db
@pytest.mark.parametrize("language", LANGUAGES)
def test_protocol_menu_and_dialogs_keep_the_exact_local_codes(client, language):
    ui = LANGUAGES[language]
    manager = worker("study_manager")
    visit = make_grouped_visit(manager)
    draft = protocols.amend_protocol(
        actor=manager,
        study_id=visit.participant.study_id,
        source_id=visit.plan.protocol_id,
        label="Version 2",
        reason="Synthetic comparison",
    )
    plan = draft.plans.get()
    first = plan.requirements.get(test_code="MX1")
    coded = plan.requirements.get(test_code="MX2")
    other = plan.requirements.get(test_code="MX4")
    client.force_login(manager)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    add = _url("requirement-test-add", first)
    move = _url("requirement-move", coded)
    path = _url("protocol-detail", draft)

    body = _body(client.get(path), language)
    label = re.search(
        r'data-bs-toggle="dropdown" aria-expanded="false">([^<]+)<span class="visually-hidden">'
        r"( [^<]+)</span>",
        body,
    )
    assert label and "".join(label.groups()) == ui["actions"]
    assert ui["containers"] in body and "007, A-2" in body
    for url, name in ((add, "add"), (move, "move")):
        assert f'href="{url}">{ui[name]}</a>' in body
    add_form = _dialog(client, add, language, ui["add"], ui["add"]).context["form"]
    assert add_form["specimen_type"].field.disabled
    assert add_form["specimen_type"].value() == "Matrix A"
    move_form = _dialog(client, move, language, ui["move"], ui["move"]).context["form"]
    assert move_form["container_id"].label == ui["destination"]
    assert [(value, str(text)) for value, text in move_form.fields["container_id"].choices] == [
        ("", ui["choose"]),
        ("separate", ui["separate"]),
        (str(other.pk), "MX4 · Matrix A"),
    ]
    data = {"expected_revision": 1, "container_id": "separate"}
    invalid = client.post(move, data, headers=DIALOG)
    assert ui["required"] in _body(invalid, language)
    assert invalid.context["form"]["container_id"].value() == "separate"
    coded.refresh_from_db()
    assert coded.container_id == first.pk

    _saved(client, move, f"{path}?plan={plan.pk}", {**data, "reason": "Synthetic move"})
    coded.refresh_from_db()
    assert coded.container_id is None and coded.allowed_codes == ["007", "A-2"]


@pytest.mark.django_db
@pytest.mark.parametrize("language", LANGUAGES)
def test_result_revisions_and_request_decisions_keep_their_routes_and_values(client, language):
    ui = LANGUAGES[language]
    team = make_grouped_team()
    client.force_login(team.analyst)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    detail = _url("result-request-detail", team.coded)
    entry = _url("result-request-entry", team.coded)
    review = _url("result-request-review", team.coded)
    close = _url("result-request-close", team.coded)
    reopen = _url("result-request-reopen", team.coded)
    specimen = _body(client.get(_url("specimen-detail", team.specimen)), language)
    assert ui["laboratory_results"] in specimen and detail in specimen
    listing = _body(client.get(reverse("result-list")), language)
    for row, code in ((team.numeric, "MX1"), (team.coded, "MX2"), (team.text, "MX3")):
        target = _url("result-request-detail", row)
        assert f'href="{target}">EX-123 · {code}</a>' in listing
    assert f'href="{entry}">{ui["entry"]}</a>' in _body(client.get(detail), language)

    proposal = _dialog(client, entry, language, ui["entry"])
    form = proposal.context["form"]
    assert list(form.fields["value"].choices)[1:] == [("007", "007"), ("A-2", "A-2")]
    data = {**_proof(proposal), "qc": "pass"}
    invalid = client.post(entry, {**data, "value": "7"}, headers=DIALOG)
    assert ui["invalid_code"] in _body(invalid, language)
    assert not team.coded.results().exists()
    _saved(client, entry, detail, {**data, "value": "007"})
    assert team.coded.results().get().value == "007"
    assert not team.numeric.results().exists()

    client.force_login(team.reviewer)
    review_body = _body(client.get(detail), language)
    assert f'href="{review}">{ui["review"]}</a>' in review_body
    proposal = _dialog(client, review, language, ui["review"], ui["record_decision"])
    choices = dict(proposal.context["form"].fields["decision"].choices)
    assert str(choices["return"]) == ui["returned"]
    _saved(
        client,
        review,
        detail,
        {**_proof(proposal), "decision": "return", "reason": "Synthetic return"},
    )
    assert team.coded.results().get().review.decision == Decision.RETURN

    closure_reason = "Synthetic closure 00921."
    assert f'href="{close}">{ui["close"]}</a>' in _body(client.get(detail), language)
    proposal = _dialog(client, close, language, ui["close"], ui["close"])
    assert proposal.context["form"]["reason"].label == ui["reason"]
    assert f'data-vr-form-cancel href="{detail}">{ui["cancel"]}</a>' in _body(proposal, language)
    data = _proof(proposal)
    invalid = client.post(close, data, headers=DIALOG)
    assert ui["required"] in _body(invalid, language)
    assert not team.coded.dispositions.exists()
    _saved(client, close, detail, {**data, "reason": closure_reason})
    body = _body(client.get(detail), language)
    for key in ("closed", "closure", "last_value"):
        assert ui[key] in body
    assert closure_reason in body
    assert f'href="{reopen}">{ui["reopen"]}</a>' in body
    proposal = _dialog(client, reopen, language, ui["reopen"], ui["reopen"])
    assert closure_reason in _body(proposal, language)
    _saved(client, reopen, detail, {**_proof(proposal), "reason": "Synthetic reopening"})
    assert ui["reopened"] in _body(client.get(detail), language)
    assert list(team.coded.dispositions.values_list("action", flat=True)) == [
        Disposition.CLOSE,
        Disposition.REOPEN,
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("language", LANGUAGES)
def test_amendment_notice_is_localized_and_scoped_to_the_visible_request(client, language):
    ui = LANGUAGES[language]
    team = make_grouped_team()
    request = team.numeric
    previous_value, revised_value = "18.50070", "18.50071"
    reason = "Synthetic amendment 000427."
    release_result(request, team.analyst, team.reviewer, value=previous_value)
    client.force_login(team.analyst)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    detail = _url("result-request-detail", request)
    entry = _url("result-request-entry", request)

    proposal = _dialog(client, entry, language, ui["amend"])
    action = _body(proposal, language)
    _saved(
        client,
        entry,
        detail,
        {**_proof(proposal), "qc": "pass", "value": revised_value, "reason": reason},
    )
    pending = _body(client.get(detail), language).split("</main>", 1)[0]
    assert ui["amendment_pending"] in pending and ui["release_history"] in pending
    assert all(value in pending for value in (previous_value, revised_value, reason))
    for body in (action, pending):
        assert all(
            ui[key].casefold() in body.casefold()
            for key in (
                "transfers_of_test",
                "pause",
                "independent_reviewer",
                "other_test_transfers",
                "unsent_file",
                "stale",
            )
        )

    sibling = _body(client.get(_url("result-request-detail", team.coded)), language)
    assert ui["amendment_pending"] not in sibling.split("</main>", 1)[0]

    team.supervisor.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))
    protect = {
        "actor": team.supervisor,
        "study_id": team.study.pk,
        "intent": "protect",
        "test_code": request.requirement.test_code,
    }
    masking.decide(
        **protect,
        token=masking.confirmation_token(**protect),
        reason="Synthetic protection",
    )
    masked = _body(client.get(detail), language)
    live_status = masked.split("</main>", 1)[0]
    assert ui["masked"] in live_status and "EX-123 · MX1" in live_status
    assert ui["amendment_pending"] not in live_status and ui["release_history"] not in live_status
    denied = _body(client.get(entry, headers=DIALOG), language, status=403)
    for body in (masked, denied):
        assert all(value not in body for value in (previous_value, revised_value, reason))


@pytest.mark.django_db
@pytest.mark.parametrize("language", LANGUAGES)
def test_masked_request_renders_localized_status_without_its_evidence(client, language):
    ui = LANGUAGES[language]
    team = make_grouped_team()
    hold_reason = "Synthetic held observation 000427."
    submit_result(
        actor=team.analyst,
        request_id=team.numeric.pk,
        value="18.50070",
        qc="hold",
        expected_revision=0,
        reason=hold_reason,
    )
    reason = "Synthetic protected reason 000579."
    decide_request(
        actor=team.reviewer,
        request_id=team.numeric.pk,
        action=Disposition.CLOSE,
        reason=reason,
        expected_revision=1,
        expected_sequence=0,
    )
    team.supervisor.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))
    protect = {
        "actor": team.supervisor,
        "study_id": team.study.pk,
        "intent": "protect",
        "test_code": "MX1",
    }
    masking.decide(
        **protect,
        token=masking.confirmation_token(**protect),
        reason="Synthetic protection",
    )

    client.force_login(team.reviewer)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    detail = _url("result-request-detail", team.numeric)
    reopen = _url("result-request-reopen", team.numeric)
    status_page = _body(client.get(detail), language)
    live_status, main_end, _ = status_page.partition("</main>")
    assert main_end
    assert ui["masked"] in live_status and ui["closed"] in live_status
    assert "EX-123 · MX1" in live_status and team.study.code in live_status
    denied = _body(client.get(reopen, headers=DIALOG), language, status=403)
    assert parse_html(f'<h1 class="vr-page-title">{ui["denied"]}</h1>') in parse_html(denied)
    for body in (status_page, denied):
        assert "18.50070" not in body and reason not in body and hold_reason not in body
        assert f'href="{reopen}"' not in body
        # Static Help can describe controls for which the current reader has no grant.
        assert all(ui[key] not in body.partition("</main>")[0] for key in ("closure", "last_value"))
    sibling = _body(client.get(_url("result-request-detail", team.coded)), language)
    close = _url("result-request-close", team.coded)
    assert f'href="{close}">{ui["close"]}</a>' in sibling
    assert ui["masked"] not in sibling.partition("</main>")[0]
    assert client.get(_url("result-request-review", team.coded)).status_code == 302


@pytest.mark.django_db
@pytest.mark.parametrize("language", LANGUAGES)
def test_dashboard_closeout_and_portal_use_the_right_count_and_unit(client, language):
    ui = LANGUAGES[language]
    supervisor = worker("supervisor")
    visit = make_grouped_visit(supervisor)
    closeout = _url("study-closeout", visit.participant.study)
    client.force_login(supervisor)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    count_labels = dict(zip((0, 1, 4), ui["requests"], strict=True))
    closure_labels = dict(zip((0, 1, 4), ui["closed_counts"], strict=True))

    def check(awaiting, closed):
        dashboard = client.get(reverse("dashboard"))
        body = _body(dashboard, language)
        destination = reverse("result-list", query={"state": "new"})
        queue = next(row for row in dashboard.context["queues"] if row["url"] == destination)
        assert queue["count"] == awaiting
        if awaiting in count_labels:
            assert f'<span class="visually-hidden">{count_labels[awaiting]}</span>' in body

        checklist = client.get(closeout)
        page = _body(checklist, language)
        assert checklist.context["sheet"].closed == closed
        assert checklist.context["sheet"].counts["new"] == awaiting
        if closed in closure_labels:
            assert f"<li>{closure_labels[closed]}</li>" in page

    check(0, 0)
    receiving.dispatch(actor=supervisor, **manifest(visit, prefix="BOX"))
    containers = list(visit.specimens.order_by("barcode"))
    assert len(containers) == 2
    for specimen in containers:
        receiving.receive(actor=supervisor, **arrival(specimen))
    check(4, 0)

    # The same visit has two physical rows in the site portal even after result eligibility.
    site = visit.participant.site
    site_user = User.objects.create_user("request-site", client=site.client)
    grant = PortalAccess.objects.create(user=site_user, client=site.client)
    grant.sites.add(site)
    portal = Client()
    portal.force_login(site_user)
    portal.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    for route in ("portal-visit", "portal-manifest"):
        response = portal.get(_url(route, visit))
        page = _body(response, language)
        live_page = page.partition("</main>")[0]
        assert f'<th scope="col">{ui["test_codes"]}</th>' in live_page
        assert live_page.count(">MX1, MX2, MX3</span>") == 1
        assert live_page.count(">MX4</span>") == 1
        assert all(specimen.barcode in live_page for specimen in containers)

    requests = [row for specimen in containers for row in specimen.test_requests.all()]
    assert len(requests) == 4
    for closed, row in enumerate(requests, start=1):
        decide_request(
            actor=supervisor,
            request_id=row.pk,
            action=Disposition.CLOSE,
            expected_revision=0,
            expected_sequence=0,
            reason="Synthetic closeout count",
        )
        check(4 - closed, closed)
    event = lock(supervisor, visit.participant.study)
    assert event.checklist["closed"] == 4
    assert f"<div>{closure_labels[4]}</div>" in _body(client.get(closeout), language)
    with translation.override(language):
        previous = render_to_string(
            "studies/_closeout_summary.html",
            {"event": {"checklist": {"released": 0, "unused_draft": False}}},
        )
    assert all(label not in previous for label in closure_labels.values())


@pytest.mark.django_db
@pytest.mark.parametrize("language", LANGUAGES)
def test_release_title_summary_notes_and_link_use_the_request_language(client, language):
    ui = LANGUAGES[language]
    client.force_login(worker("supervisor"))
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    body = _body(client.get(reverse("whats-new")), language)
    entry = re.search(
        r'<span class="vr-change-title">' + re.escape(ui["change_title"]) + r"</span>.*?</li>",
        body,
        flags=re.DOTALL,
    )
    assert entry
    card = entry.group()
    assert ui["change_summary"] in card and ui["change_notes"] in card
    assert f"<summary>{ui['technical_notes']}</summary>" in card
    assert f'<a href="{reverse("result-list")}">{ui["results_link"]}</a>' in card


@pytest.mark.django_db
@pytest.mark.parametrize(
    "language,request_label,pending,record,choice,headline",
    [
        (
            "es",
            "Solicitar repetición",
            "Pendiente de repetición",
            "Registrar repetición",
            "Observación comunicada",
            "Elegir el resultado que se comunica tras repetir el análisis",
        ),
        (
            "de",
            "Wiederholung anfordern",
            "Wiederholung ausstehend",
            "Wiederholung erfassen",
            "Gemeldete Beobachtung",
            "Ergebnis nach einer Wiederholung zur Meldung auswählen",
        ),
        (
            "fr",
            "Demander une répétition",
            "En attente de répétition",
            "Saisir la répétition",
            "Observation retenue",
            "Choisir le résultat à communiquer après une répétition",
        ),
    ],
)
def test_repeat_and_reported_choice(
    client, language, request_label, pending, record, choice, headline
):
    team = make_grouped_team()
    first = release_result(team.coded, team.analyst, team.reviewer, value="007")
    client.force_login(team.analyst)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    assert headline in _body(client.get(reverse("whats-new")), language)
    detail = _url("result-request-detail", team.coded)
    repeat = _url("result-request-repeat", team.coded)
    form = _dialog(client, repeat, language, request_label, request_label)
    _saved(client, repeat, detail, {**_proof(form), "category": "qc"})
    assert pending in _body(client.get(reverse("dashboard")), language)
    entry = _url("result-request-entry", team.coded)
    form = _dialog(client, entry, language, record)
    _saved(client, entry, detail, {**_proof(form), "value": "A-2", "qc": "pass", "reason": "EX-22"})
    client.force_login(team.reviewer)
    review = _url("result-request-review", team.coded)
    form = _dialog(client, review, language, LANGUAGES[language]["review"])
    assert choice in _body(form, language)
    _saved(
        client,
        review,
        detail,
        {**_proof(form), "decision": "release", "reported_id": first.pk, "reason": "EX-23"},
    )
    body = _body(client.get(detail), language)
    assert all(value in body for value in (choice, "007", "A-2", "EX-22", "EX-23"))
