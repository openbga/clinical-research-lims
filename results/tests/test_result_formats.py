"""A test keeps the format from its own visit, across entry, review and import."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from accounts.models import User
from clients.models import PortalAccess
from core.models import AuditEvent
from results import csv_entry, services
from results.models import Result
from results.selectors import released_results
from results.tests.factories import release_result, worker
from specimens.tests.factories import make_specimen
from studies.models import StudyMember
from studies.tests.factories import amend_result_formats, make_visit

MIXED = (
    csv_entry.HEADER
    + b"EX-123,MX1,AU,-00.0200,pass,\r\n"
    + b"EX-456,MX1,,007,pass,\r\n"
    + 'EX-789,MX2,,"Bande, ""Zéro""",hold,Check source\r\n'.encode()
)


@pytest.fixture
def mixed(team):
    amend_result_formats(team.supervisor, team.study)
    visit = make_visit(study=team.study, site=team.visit.participant.site)
    first, second = visit.requirements()
    team.coded = make_specimen(visit, requirement=first, barcode="EX-456")
    team.text = make_specimen(visit, requirement=second, barcode="EX-789")
    return team


def test_result_column_constraints_and_legacy_numeric_insert(mixed):
    with connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO results_result (specimen_id, revision, test_code, number,
               decimal_places, unit, qc, reason, entered_by_id, entered_at)
               VALUES (%s, 1, 'MX1', 0.025, 4, 'AU', 'pass', '', %s, now())""",
            [mixed.specimen.pk, mixed.analyst.pk],
        )
    legacy = Result.objects.get()
    assert (legacy.display_value, legacy.qualitative, legacy.code) == ("0.0250 AU", "", "")
    for invalid in [
        {},
        {"number": 0, "decimal_places": 0, "unit": "AU"},
        {"code": "007", "number": 0},
        {"code": "007", "decimal_places": 0},
        {"code": "007", "unit": "AU"},
        {"code": "007", "qualitative": "Example"},
        {"code": "7"},
        {"code": "a-2"},
        {"qualitative": "007"},
    ]:
        with pytest.raises(DatabaseError), transaction.atomic():
            Result.objects.create(
                specimen=mixed.coded,
                revision=1,
                test_code="MX1",
                entered_by=mixed.analyst,
                qc="pass",
                **invalid,
            )
    assert Result.objects.get() == legacy


def test_format_is_determined_by_the_original_published_requirement(mixed):
    for specimen, invalid in [
        (mixed.specimen, ["A-2", "Example"]),
        (mixed.coded, [7, "7", "007 ", "a-2", "00", ""]),
        (
            mixed.text,
            [
                1,
                "",
                " ",
                "X" * 101,
                " +1",
                "=X",
                "-1",
                "@name",
                "＝X",
                "X\t",
                "\nX",
                "X\0Y",
                "X\u200bY",
                "X\u2028Y",
            ],
        ),
    ]:
        for value in invalid:
            with pytest.raises(ValidationError) as exc:
                services.submit_result(
                    actor=mixed.analyst,
                    specimen_id=specimen.pk,
                    expected_revision=0,
                    value=value,
                    qc="pass",
                )
            assert "value" in exc.value.message_dict
    assert not Result.objects.exists()
    numeric = release_result(mixed.specimen, mixed.analyst, mixed.reviewer, value="007")
    code = release_result(mixed.coded, mixed.analyst, mixed.reviewer, value="007")
    text = release_result(mixed.text, mixed.analyst, mixed.reviewer, value="é" * 100)
    assert numeric.test_code == code.test_code == "MX1"
    assert numeric.display_value == "7 AU"
    assert code.code == "007" and text.qualitative == "é" * 100
    for entry in [code, text]:
        assert entry.number is None and entry.decimal_places is None
        assert entry.display_value == entry.value and entry.unit == ""
        assert entry in released_results(mixed.manager, mixed.study)
    with pytest.raises(DatabaseError), transaction.atomic():
        Result.objects.filter(pk=code.pk).update(code="010")


@pytest.mark.parametrize(
    ("field", "first", "second"),
    [
        ("coded", "007", "010"),
        ("text", "Band A", "Band B"),
    ],
)
def test_correction_and_review_rules_apply_to_all_formats(mixed, field, first, second):
    specimen = getattr(mixed, field)
    entry = dict(
        actor=mixed.supervisor, specimen_id=specimen.pk, expected_revision=0, qc="hold", value=first
    )
    review = dict(
        actor=mixed.reviewer, specimen_id=specimen.pk, expected_revision=1, decision="release"
    )
    with pytest.raises(ValidationError, match="reason"):
        services.submit_result(**entry)
    services.submit_result(**entry, reason="Review quality check")
    with pytest.raises(ValidationError, match="no result"):
        services.review_result(**review)
    with pytest.raises(ValidationError, match="changed"):
        services.submit_result(**entry, reason="Stale entry")
    entry.update(expected_revision=1, qc="pass", actor=mixed.analyst)
    with pytest.raises(ValidationError, match="reason"):
        services.submit_result(**entry)
    services.submit_result(**entry, reason="Confirmed")
    with pytest.raises(ValidationError, match="changed"):
        services.review_result(**review)
    review.update(expected_revision=2)
    with pytest.raises(PermissionDenied):
        services.review_result(**{**review, "actor": mixed.supervisor})
    with pytest.raises(ValidationError, match="independent"):
        services.submit_result(**{**entry, "expected_revision": 2}, reason="Skip review")
    services.review_result(**review)
    entry.update(expected_revision=2, reason="Correction")
    with pytest.raises(ValidationError, match="must change"):
        services.submit_result(**entry)
    entry.update(value=second)
    services.submit_result(**entry)
    assert not released_results(mixed.manager).exists()
    review.update(expected_revision=3, decision="return")
    with pytest.raises(ValidationError, match="reason"):
        services.review_result(**review)
    services.review_result(**review, reason="Check source")
    final = release_result(specimen, mixed.analyst, mixed.reviewer, value=second, reason="Verified")
    assert released_results(mixed.manager).get() == final
    assert [r.value for r in specimen.results.order_by("revision")] == [
        first,
        first,
        second,
        second,
    ]
    for event in AuditEvent.objects.filter(object_type="results.result"):
        assert not event.reason and not event.before
        assert set(event.after) <= {"revision", "review", "qc"}


def test_mixed_preview_validates_every_line_and_rechecks_signed_values(mixed):
    preview = {"actor": mixed.analyst, "study_id": mixed.study.pk}
    for before, after, error in [
        (b"MX1,,007", b"MX1,AU,007", "Line 3 must match"),
        (b"MX1,,007", b"MX1,,7", "Line 3.*allowed code"),
        (b"MX2,,", b"MX2,AU,", "Line 4 must match"),
        (b"Bande", b"=Bande", "Line 4.*one line"),
        (b"Bande", b"q" * 101, "Line 4.*100 characters"),
        (b"Check source", b"", "Line 4.*reason"),
    ]:
        with pytest.raises(ValidationError, match=error):
            services.preview_import(**preview, content=MIXED.replace(before, after))
    rows, token = services.preview_import(**preview, content=MIXED)
    assert [row.value for row in rows] == ["-0.0200", "007", 'Bande, "Zéro"']
    assert all(isinstance(row, csv_entry.Row) and len(row) == 6 for row in rows)
    # A signed preview still cannot authorize a value outside the protocol's list.
    study_id, signed_rows, targets = csv_entry.read_preview(mixed.analyst, token)
    signed_rows[1] = signed_rows[1]._replace(value="UNKNOWN")
    wrong = csv_entry.sign(mixed.analyst, study_id, signed_rows, targets)
    with pytest.raises(ValidationError, match="Line 3.*allowed code"):
        services.confirm_import(actor=mixed.analyst, token=wrong)
    mixed.text.revision += 1
    mixed.text.save(update_fields=["revision"])
    with pytest.raises(ValidationError, match="changed"):
        services.confirm_import(actor=mixed.analyst, token=token)
    _, token = services.preview_import(**preview, content=MIXED)
    StudyMember.objects.filter(user=mixed.analyst).update(is_active=False)
    with pytest.raises(PermissionDenied):
        services.confirm_import(actor=mixed.analyst, token=token)
    assert not Result.objects.exists()


@pytest.mark.requirement("RES-023")
def test_import_view_confirms_a_mixed_file_and_preserves_the_signed_values(mixed, client):
    client.force_login(mixed.analyst)
    url = reverse("result-import")
    page = client.post(
        url, {"study": mixed.study.pk, "file": SimpleUploadedFile("example.csv", MIXED)}
    )
    assert "no-store" in page["Cache-Control"] and b"data-vr-keep" not in page.content
    assert "Bande, &quot;Zéro&quot;" in page.content.decode()
    assert [row.specimen.requirement.result_format for row in page.context["rows"]] == [
        "numeric",
        "coded",
        "qualitative",
    ]
    token = page.context["form"]["preview"].value()
    assert client.post(url, {"preview": token, "value": "A-2"}).url == reverse("result-list")
    numeric, code, text = Result.objects.order_by("pk")
    assert [r.display_value for r in (numeric, code, text)] == [
        "-0.0200 AU",
        "007",
        'Bande, "Zéro"',
    ]
    assert text.qc == "hold" and not released_results(mixed.manager).exists()
    events = AuditEvent.objects.filter(action="result.submitted")
    assert {event.after["line"] for event in events} == {2, 3, 4}
    assert len({event.after["csv_batch"] for event in events}) == 1


@pytest.mark.parametrize(
    ("language", "row_error", "success"),
    [
        (
            "es",
            "Línea 3. Introduzca un código permitido exactamente como figura en la lista "
            "de la prueba.",
            "Se importó 1 resultado. Cada resultado aprobado requiere una revisión independiente.",
        ),
        (
            "de",
            "Zeile 3. Geben Sie einen zulässigen Code genau so ein, wie er für diesen Test "
            "in der Liste steht.",
            "1 Ergebnis wurde importiert. Jedes Ergebnis mit bestandener Qualitätskontrolle "
            "muss unabhängig geprüft werden.",
        ),
        (
            "fr",
            "Ligne 3. Saisissez un code autorisé exactement tel qu’il figure dans la liste "
            "de cette analyse.",
            "1 résultat importé. Chaque résultat conforme nécessite une vérification indépendante.",
        ),
    ],
)
def test_import_localizes_nested_errors_and_confirms_across_languages(
    mixed, client, settings, language, row_error, success
):
    client.force_login(mixed.analyst)
    url = reverse("result-import")
    assert client.get(reverse("result-template")).content == csv_entry.HEADER

    preview = client.post(
        url,
        {
            "study": mixed.study.pk,
            "file": SimpleUploadedFile("single.csv", b"\r\n".join(MIXED.split(b"\r\n")[:2])),
        },
    )
    token = preview.context["form"]["preview"].value()
    study_id, rows, targets = csv_entry.read_preview(mixed.analyst, token)
    assert study_id == mixed.study.pk
    assert targets[0].requirement_id == mixed.specimen.requirement_id
    assert rows == [csv_entry.Row("EX-123", "MX1", "AU", "-0.0200", "pass", "")]

    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    invalid = SimpleUploadedFile("mixed.csv", MIXED.replace(b"MX1,,007", b"MX1,,7"))
    response = client.post(url, {"study": mixed.study.pk, "file": invalid})
    assert response.context["form"]["file"].errors == [row_error]
    assert not Result.objects.exists()
    assert client.get(reverse("result-template")).content == csv_entry.HEADER

    client.force_login(mixed.supervisor)
    assert client.post(url, {"preview": token}).status_code == 403
    assert not Result.objects.exists()
    client.force_login(mixed.analyst)
    response = client.post(url, {"preview": token}, follow=True)
    assert response.status_code == 200
    assert success in response.content.decode()
    result = Result.objects.get()
    assert (result.value, result.display_value, result.qc) == ("-0.0200", "-0.0200 AU", "pass")
    assert result.specimen.requirement == mixed.specimen.requirement
    assert result.specimen.requirement.plan.protocol.number == 1


def test_coded_choice_is_fixed_and_only_authorized_staff_see_observations(mixed, client):
    entry = reverse("result-entry", args=[mixed.coded.pk])
    detail = reverse("result-detail", args=[mixed.text.pk])
    client.force_login(mixed.analyst)
    values = {
        "expected_revision": 0,
        "qc": "pass",
        "value": "a-2",
        "unit": "AU",
        "test_code": "X",
        "result_format": "qualitative",
    }
    response = client.post(entry, values)
    assert "value" in response.context["form"].errors
    assert not Result.objects.exists()
    assert client.post(entry, {**values, "value": "A-2"}).status_code == 302
    assert Result.objects.get().display_value == "A-2"
    release_result(mixed.text, mixed.analyst, mixed.reviewer, value="Example <private>")
    page = client.get(detail)
    assert page.content.count(b"Example &lt;private&gt;") == 2
    assert b"Example <private>" not in page.content
    assert b"private&gt;" not in client.get(reverse("result-list")).content
    site = mixed.text.visit.participant.site
    portal = User.objects.create_user("site", "site@example.invalid", client=site.client)
    PortalAccess.objects.create(user=portal, client=site.client, whole_organization=True)
    for actor, expected in (
        (portal, 403),
        (mixed.manager, 403),
        (worker("analyst", "elsewhere"), 404),
    ):
        client.force_login(actor)
        assert client.get(detail).status_code == expected
        assert client.post(entry, values).status_code == expected
    client.force_login(portal)
    page = client.get(reverse("portal-visit", args=[mixed.text.visit_id]))
    assert page.status_code == 200
    assert b"private&gt;" not in page.content and b"A-2" not in page.content
