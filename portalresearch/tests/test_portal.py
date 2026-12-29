"""An investigator site sees scheduled work and replies, never laboratory-only details."""

import re
from datetime import datetime, time, timedelta
from decimal import Decimal

import pytest
from django.conf import settings
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from accounts.models import User
from clients.models import Client, ClientContact, ClientSite, PortalAccess
from core.models import AccessCapacity, AccessRecord, AuditEvent
from kits.definitions import approve_definition, create_definition, retire_definition
from kits.models import Material
from results.models import Disposition, Quality, RequestDisposition, Result
from results.tests.factories import make_grouped_visit, release_result
from specimens import services
from specimens.models import Discrepancy, Shipment, Specimen
from studies.models import StudyMember, Visit
from studies.scheduling import change_visit_status
from studies.tests.closeout_helpers import lock, reopen, sheet
from studies.tests.factories import make_visit

pytestmark = pytest.mark.django_db


@pytest.fixture
def staff():
    user = User.objects.create_user("staff-private", email="staff-private@example.invalid")
    user.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    return user


@pytest.fixture
def visit(staff):
    return make_visit(staff)


@pytest.fixture
def account(visit, client):
    site = visit.participant.site
    user = User.objects.create_user(
        "investigator", email="site@example.invalid", client=site.client
    )
    grant = PortalAccess.objects.create(user=user, client=site.client)
    grant.sites.add(site)
    client.force_login(user)
    return user


def visit_url(visit, action="visit"):
    return reverse(f"portal-{action}", args=[visit.pk])


def payload(visit, first="BOX-001", second="BOX-002"):
    a, b = visit.requirements()
    return {
        "reference": "MAN-281",
        "dispatched_at": (timezone.now() - timedelta(hours=1)).isoformat(),
        f"barcode_{a.pk}": first,
        f"barcode_{b.pk}": second,
    }


def declare_omission(staff, visit):
    a, b = visit.requirements()
    services.dispatch(
        actor=staff,
        visit_id=visit.pk,
        reference="Site reference",
        dispatched_at=timezone.now(),
        barcodes={a.pk: f"BOX-{visit.pk}", b.pk: ""},
        confirm_omissions=True,
    )
    return Discrepancy.objects.get(specimen__visit=visit)


def test_an_undispatched_visit_has_the_right_form_and_no_manifest(client, account, visit):
    assert client.get(visit_url(visit, "manifest")).status_code == 404
    assert not AccessRecord.objects.exists()
    listing = client.get(reverse("research-portal"))
    assert listing.status_code == 200
    assert b"Awaiting dispatch" in listing.content
    assert visit.participant.code in listing.content.decode()
    assert not AccessRecord.objects.exists()  # Opening a record, not its list, is noted.
    response = client.get(visit_url(visit))
    assert response.status_code == 200
    assert b"Expected containers" in response.content
    assert b"Matrix A" in response.content and b"MX2" in response.content
    assert b"Record dispatch" in response.content
    assert "no-store" in response["Cache-Control"]
    read = AccessRecord.objects.get()
    assert read.account_id == account.pk and read.capacity == AccessCapacity.CLIENT
    assert read.object_type == "studies.visit" and read.object_id == str(visit.pk)
    form = client.get(visit_url(visit, "dispatch"), headers={"X-VR-Form": "1"})
    assert b"data-vr-form-page" in form.content and b"<!doctype html>" not in form.content
    assert b"csrfmiddlewaretoken" in form.content and b"Manifest reference" in form.content
    assert b"data-vr-keep" not in form.content


def test_site_sees_only_the_approved_kit_code_and_version(client, account, visit, staff):
    tube = Material.objects.create(
        code="T-42", description="Internal tube", storage="Dry", unit="tube"
    )
    kit = create_definition(
        actor=staff,
        plan=visit.plan,
        code="BASE-42",
        agreement="Private reference",
        reason="Internal setup",
        containers={item.pk: (tube, Decimal(1)) for item in visit.requirements()},
    )
    url = visit_url(visit)
    assert b"BASE-42" not in client.get(url).content
    kit = approve_definition(staff, kit, expected_revision=kit.revision, reason="Private approval")
    page = strip_tags(client.get(url).content.decode())
    assert "BASE-42 · Version 1" in page
    for hidden in ("Private reference", "Internal setup", "Private approval", "Internal tube"):
        assert hidden not in page
    retire_definition(staff, kit, expected_revision=kit.revision, reason="Replace the kit")
    assert b"BASE-42" not in client.get(url).content


@pytest.mark.requirement("POR-004")
def test_dispatch_and_query_reply_preserve_the_original_declaration(client, account, visit):
    url = visit_url(visit, "dispatch")
    data = payload(visit, second="")
    response = client.post(url, data)
    assert response.status_code == 200
    assert b"Confirm the blank barcodes" in response.content
    assert b"BOX-001" in response.content
    assert not Shipment.objects.exists()
    data["confirm_omissions"] = "on"
    saved = client.post(url, data, headers={"X-VR-Form": "1"})
    assert saved.status_code == 204 and saved["HX-Redirect"] == visit_url(visit)
    assert Shipment.objects.get().declared_by == account
    assert client.post(url, payload(visit)).url == visit_url(visit, "manifest")
    assert Specimen.objects.count() == 2
    issue = Discrepancy.objects.get()
    answer_url = reverse("portal-answer", args=[issue.pk])
    question = client.get(visit_url(visit)).content.decode()
    assert issue.question in question and answer_url in question
    assert issue.finding not in question and "staff-private" not in question
    assert "Reply needed" in question
    assert client.get(answer_url).status_code == 200
    assert client.post(answer_url, {"answer": " "}).status_code == 200
    assert not Discrepancy.objects.filter(answered_at__isnull=False).exists()
    reply = "Container <A> not included"
    assert client.post(answer_url, {"answer": reply}).url == visit_url(visit)
    assert client.post(answer_url, {"answer": "Overwritten"}).url == visit_url(visit)
    issue.refresh_from_db()
    assert issue.answer == reply and issue.answered_by == account and not issue.resolved_at
    event = AuditEvent.objects.get(action="discrepancy.answered")
    assert event.actor == account and reply not in str(event.after)
    page = client.get(visit_url(visit)).content.decode()
    assert "Site replied" in page and answer_url not in page
    assert "Container &lt;A&gt; not included" in page
    manifest = client.get(visit_url(visit, "manifest")).content.decode()
    assert "Collection time" in manifest and "Unknown" in manifest
    assert "MAN-281" in manifest and "BOX-001" in manifest and "Not sent" in manifest
    assert issue.question not in manifest and "Container &lt;A" not in manifest


def test_grouped_codes_follow_the_container_without_result_details(client, account, visit, staff):
    grouped = make_grouped_visit(staff, site=visit.participant.site)
    codes = "MX1, MX2, MX3"
    form_url = visit_url(grouped, "dispatch")
    record_url = visit_url(grouped)
    original_url = visit_url(grouped, "manifest")
    record = client.get(record_url)
    assert len(record.context["requirements"]) == 2
    assert codes in record.content.decode()
    form = client.get(form_url, headers={"X-VR-Form": "1"})
    assert form.content.count(b'name="barcode_') == 2
    assert f"Matrix A · {codes} barcode" in form.content.decode()
    assert b"data-vr-keep" not in form.content
    data = payload(grouped, first="GROUPED-01", second="")
    assert client.post(form_url, {**data, "confirm_omissions": "on"}).url == record_url
    item = grouped.specimens.get(barcode="GROUPED-01")
    assert item.test_requests.count() == 3 and grouped.specimens.count() == 2
    missing = services.mark_missing(
        actor=staff, specimen_id=item.pk, expected_revision=item.revision, reason="Internal finding"
    )
    answer = reverse("portal-answer", args=[missing.pk])
    assert codes in client.get(answer).content.decode()
    assert client.post(answer, {"answer": "Separate dispatch"}).url == record_url
    item.refresh_from_db()
    services.receive(
        actor=staff,
        specimen_id=item.pk,
        expected_revision=item.revision,
        barcode=item.barcode,
        received_at=timezone.now(),
        location="Internal location",
        decision="accepted",
        reason="Internal resolution",
    )
    # Distinct private evidence on two siblings must never affect the site-facing record.
    Result.objects.create(
        specimen=item,
        test_code="MX3",
        revision=1,
        qualitative="Internal observation",
        entered_by=staff,
        qc=Quality.HOLD,
        reason="Internal explanation",
    )
    RequestDisposition.objects.create(
        request=item.test_requests.get(requirement__test_code="MX2"),
        action=Disposition.CLOSE,
        sequence=1,
        actor=staff,
        reason="Internal decision",
    )
    with CaptureQueriesContext(connection) as reads:
        record, original = client.get(record_url), client.get(original_url)
    assert all('"results_' not in query["sql"] for query in reads)
    assert len(record.context["specimens"]) == len(original.context["lines"]) == 2
    assert b"Separate dispatch" in record.content and b"Separate dispatch" not in original.content
    for page in (record, original):
        html = page.content.decode()
        text = strip_tags(html)
        assert all(value in text for value in (codes, "MX4", item.barcode, "Not sent"))
        for private in ("Internal", "QC hold", "Closed without result"):
            assert private not in html
        assert not re.search(r"\b(?:007|A-2)\b", text)
        for attribute in ("href", "action"):
            assert f'{attribute}="{reverse("result-list")}' not in html
    account.portal_access.sites.clear()
    for url in (record_url, original_url, form_url, answer):
        assert client.get(url).status_code == 404


def test_locked_grouped_visit_can_only_dispatch_after_reopening_and_restoration(
    client, account, visit, staff
):
    grouped = make_grouped_visit(staff, site=visit.participant.site)
    study = grouped.participant.study
    scope = dict(actor=staff, study_id=study.pk, visit_id=grouped.pk)
    missed = change_visit_status(
        **scope,
        status=Visit.Status.MISSED,
        expected_revision=grouped.revision,
        reason="Private schedule review",
    )
    action = visit_url(grouped, "dispatch")
    data = payload(grouped)
    assert client.post(action, data).url == visit_url(grouped)
    lock(staff, study)
    for actor, url in ((staff, reverse("specimen-dispatch", args=[grouped.pk])), (account, action)):
        client.force_login(actor)
        response = client.post(url, data)
        assert b"Study locked" in response.content and b"BOX-001" in response.content
    assert not grouped.specimens.exists()
    reopen(staff, study, sheet(staff, study).token)
    assert client.post(action, data).url == visit_url(grouped)
    restored = change_visit_status(
        **scope,
        status=Visit.Status.SCHEDULED,
        expected_revision=missed.revision,
        reason="Private schedule correction",
    )
    assert restored.plan_id == grouped.plan_id
    assert client.post(action, data).url == visit_url(grouped)
    assert grouped.specimens.count() == 2
    manifest = client.get(visit_url(grouped, "manifest"))
    assert b"MX1, MX2, MX3" in manifest.content and b"Private schedule" not in manifest.content


@pytest.mark.parametrize("bound", ["foreign", "other_site", "inactive", "ended", "unlinked"])
@pytest.mark.requirement("POR-002")
def test_scope_protects_every_read_and_write(client, account, visit, staff, bound):
    """A hidden query and its visit both respond as absent, including on POST."""
    if bound in {"foreign", "other_site"}:
        org = Client.objects.create(name="Elsewhere") if bound == "foreign" else account.client
        site = ClientSite.objects.create(client=org, name="Private office")
        visit = make_visit(staff, site=site, code="ELSE-02")
    issue = declare_omission(staff, visit)
    if bound == "inactive":
        ClientSite.objects.filter(pk=visit.participant.site_id).update(is_active=False)
    elif bound == "ended":
        PortalAccess.objects.filter(user=account).update(ends_at=timezone.now() - timedelta(days=1))
    elif bound == "unlinked":
        visit.participant.study.study_sites.update(is_active=False)

    listing = client.get(reverse("research-portal"))
    assert listing.status_code == 200
    assert visit.participant.code not in listing.content.decode()
    assert not client.get(reverse("research-portal"), {"status": "reply"}).context["page_obj"]
    answer_url = reverse("portal-answer", args=[issue.pk])
    for url in (
        visit_url(visit),
        visit_url(visit, "dispatch"),
        visit_url(visit, "manifest"),
        answer_url,
    ):
        assert client.get(url).status_code == 404
    assert client.post(visit_url(visit, "dispatch"), payload(visit)).status_code == 404
    assert client.post(answer_url, {"answer": "Withheld"}).status_code == 404
    issue.refresh_from_db()
    assert not issue.answered_at
    assert not AccessRecord.objects.exists()


def test_no_grant_and_whole_organization(client, account, visit, staff):
    grant = account.portal_access
    grant.sites.clear()
    assert client.get(visit_url(visit)).status_code == 404
    assert b"No study visits to show" in client.get(reverse("research-portal")).content
    grant.whole_organization = True
    grant.save()
    other = make_visit(staff, site=ClientSite.objects.create(client=account.client, name="Annex"))
    assert client.get(visit_url(visit)).status_code == 200
    assert client.get(visit_url(other)).status_code == 200
    assert client.get(visit_url(make_visit(staff))).status_code == 404
    Client.objects.filter(pk=account.client_id).update(is_active=False)
    assert client.get(visit_url(visit)).status_code == 404


@pytest.mark.parametrize("loss", ["ended", "cleared"])
def test_recording_a_dispatch_or_reply_never_extends_site_access(client, account, visit, loss):
    site = visit.participant.site
    general = ClientContact.objects.create(
        client=site.client, name="Central desk", phone="555-0133"
    )
    local = ClientContact.objects.create(client=site.client, name="Site desk", phone="555-0134")
    local.sites.add(site)

    form = {**payload(visit, second=""), "confirm_omissions": "on"}
    assert client.post(visit_url(visit, "dispatch"), form).url == visit_url(visit)
    issue = Discrepancy.objects.get(specimen__visit=visit)
    answer_url = reverse("portal-answer", args=[issue.pk])
    assert client.post(answer_url, {"answer": "Omission confirmed."}).url == visit_url(visit)
    assert client.get(visit_url(visit, "manifest")).status_code == 200
    assert local in client.get(reverse("portal:home")).context["contacts"]

    grant = account.portal_access
    if loss == "ended":
        grant.ends_at = timezone.now() - timedelta(days=1)
        grant.save(update_fields=["ends_at"])
    else:
        grant.sites.clear()

    home = client.get(reverse("portal:home"))
    assert home.context["client"] == site.client
    assert list(home.context["contacts"]) == [general] and not home.context["sites"]
    assert b"No current site access" in home.content
    assert b"Site desk" not in home.content
    assert not client.get(reverse("research-portal")).context["page_obj"]
    for url in (visit_url(visit), visit_url(visit, "manifest"), answer_url):
        assert client.get(url).status_code == 404
    assert client.post(answer_url, {"answer": "Replacement"}).status_code == 404
    issue.refresh_from_db()
    assert issue.answer == "Omission confirmed." and issue.answered_by == account
    assert Shipment.objects.get(visit=visit).declared_by == account


def test_visitors_and_staff_cannot_use_portal(client, visit, staff):
    urls = [
        reverse("research-portal"),
        visit_url(visit),
        visit_url(visit, "dispatch"),
        visit_url(visit, "manifest"),
        reverse("portal-answer", args=[1]),
    ]
    for url in urls:
        assert client.get(url).url.startswith(reverse("account_login"))
    client.force_login(staff)
    for url in urls:
        assert client.get(url).status_code == 403
    assert client.post(visit_url(visit, "dispatch"), payload(visit)).status_code == 403
    assert not Shipment.objects.exists()


@pytest.mark.requirement("POR-011")
def test_receipt_and_resolution_do_not_change_the_manifest(client, account, visit, staff):
    client.post(visit_url(visit, "dispatch"), payload(visit))
    main = Specimen.objects.get(barcode="BOX-001")
    main = services.receive(
        actor=staff,
        specimen_id=main.pk,
        expected_revision=main.revision,
        barcode=main.barcode,
        received_at=timezone.now(),
        location="Internal bay",
        decision="accepted",
    )
    reviewer = User.objects.create_user(
        "private-reviewer", email="private-reviewer@example.invalid"
    )
    reviewer.groups.add(Group.objects.get_or_create(name="reviewer")[0])
    StudyMember.objects.create(user=reviewer, study=visit.participant.study)
    release_result(main, staff, reviewer, value="531.42")
    services.record_aliquot(
        actor=staff,
        specimen_id=main.pk,
        expected_revision=main.revision,
        barcode="PRIVATE-CHILD",
        occurred_at=timezone.now(),
        location="Internal bay",
    )
    extra = services.record_unexpected(
        actor=staff,
        visit_id=visit.pk,
        barcode="EXTRA-33",
        specimen_type="Matrix C",
        received_at=timezone.now(),
        location="Internal bay",
        reason="Staff-only finding",
    )
    issue = extra.discrepancies.get()
    services.resolve_query(
        actor=staff,
        discrepancy_id=issue.pk,
        expected_revision=issue.revision,
        reason="Staff-only resolution",
    )
    answer_url = reverse("portal-answer", args=[issue.pk])
    assert client.post(answer_url, {"answer": "Late reply"}).url == visit_url(visit)
    issue.refresh_from_db()
    assert not issue.answered_at
    record = client.get(visit_url(visit)).content.decode()
    original = client.get(visit_url(visit, "manifest")).content.decode()
    assert "EXTRA-33" in record and "EXTRA-33" not in original
    assert "Accepted" in record and "Rejected" in record and "Resolved" in record
    assert "BOX-001" in original and "BOX-002" in original
    for private in (
        "PRIVATE-CHILD",
        "Staff-only",
        "staff-private",
        "Internal bay",
        "private-reviewer",
        "531.42",
    ):
        assert private not in record and private not in original


def test_visit_queue_filters_and_preserves_the_return_path(client, account, visit, staff):
    url = reverse("research-portal")
    before = visit.scheduled_on - timedelta(days=2)
    earlier = make_visit(staff, site=visit.participant.site, code="TRIAL-B", scheduled_on=before)
    issue = declare_omission(staff, earlier)
    assert list(client.get(url).context["page_obj"]) == [earlier, visit]
    assert list(client.get(url, {"sort": "-scheduled"}).context["page_obj"]) == [visit, earlier]
    assert list(client.get(url, {"status": "reply"}).context["page_obj"]) == [earlier]
    assert list(client.get(url, {"status": "awaiting"}).context["page_obj"]) == [visit]
    assert list(client.get(url, {"q": "trial-b"}).context["page_obj"]) == [earlier]
    assert not client.get(url, {"q": "absent"}).context["page_obj"]
    dates = {"scheduled_from": before, "scheduled_to": before}
    assert list(client.get(url, dates).context["page_obj"]) == [earlier]
    invalid = client.get(url, {**dates, "scheduled_from": visit.scheduled_on})
    assert b"These filters cannot be applied" in invalid.content
    assert not invalid.context["page_obj"]
    assert not client.get(url, {"status": "unknown"}).context["page_obj"]
    record = client.get(visit_url(earlier), {"list": "status=reply&unrelated=discard"})
    assert record.context["list_url"] == f"{url}?status=reply"
    services.answer_query(actor=account, discrepancy_id=issue.pk, answer="Sent separately")
    assert not client.get(url, {"status": "reply"}).context["page_obj"]
    assert list(client.get(url, {"status": "declared"}).context["page_obj"]) == [earlier]


def test_site_list_query_cost_is_bounded_across_pages(
    client, account, visit, staff, django_assert_max_num_queries
):
    for _ in range(25):
        make_visit(staff, site=visit.participant.site)
    with django_assert_max_num_queries(28):
        rows = client.get(reverse("research-portal")).context["page_obj"]
    assert len(rows) == 25 and rows.paginator.count == 26


@pytest.mark.requirement("POR-003")
def test_invalid_or_outdated_declarations_save_nothing(client, account, visit):
    url = visit_url(visit, "dispatch")
    data = payload(visit)
    future = {**data, "dispatched_at": (timezone.now() + timedelta(hours=1)).isoformat()}
    assert b"cannot be in the future" in client.post(url, future).content
    different_set = {**data, "barcode_999999": "EXTRA"}
    assert b"Reload the visit" in client.post(url, different_set).content
    duplicates = payload(visit, first="Match", second="MATCH")
    assert b"different barcode" in client.post(url, duplicates).content
    account.portal_access.sites.clear()
    assert client.post(url, data).status_code == 404
    assert not Shipment.objects.exists() and not Specimen.objects.exists()


@pytest.mark.parametrize("status", [Visit.Status.MISSED, Visit.Status.CANCELLED])
@pytest.mark.requirement("STU-010")
def test_exception_is_visible_but_cannot_accept_a_manifest(client, account, visit, staff, status):
    action = visit_url(visit, "dispatch")
    assert client.get(action).status_code == 200
    changed = change_visit_status(
        actor=staff,
        study_id=visit.participant.study_id,
        visit_id=visit.pk,
        status=status,
        expected_revision=visit.revision,
        reason="Private scheduling note",
    )
    url = reverse("research-portal")
    assert list(client.get(url, {"status": status}).context["page_obj"]) == [visit]
    assert not client.get(url, {"status": "awaiting"}).context["page_obj"]
    page = client.get(visit_url(visit)).content.decode()
    assert str(status.label) in page and "cannot accept a dispatch" in page
    assert "Private scheduling note" not in page and action not in page
    assert client.get(action).url == visit_url(visit)
    assert client.post(action, payload(visit)).url == visit_url(visit)
    assert not Shipment.objects.exists()
    change_visit_status(
        actor=staff,
        study_id=visit.participant.study_id,
        visit_id=visit.pk,
        status=Visit.Status.SCHEDULED,
        expected_revision=changed.revision,
        reason="Restored by the study team",
    )
    assert action in client.get(visit_url(visit)).content.decode()


def test_outside_window_questions_refer_to_collection_in_the_original_lab_zone(
    client, account, visit, settings
):
    day = visit.scheduled_on - timedelta(days=2)
    collected = datetime.combine(day, time(23, 15))
    data = {**payload(visit), "collected_at": collected.isoformat()}
    url = visit_url(visit, "dispatch")
    form = client.get(url).content.decode()
    assert "Planned window" in form and settings.TIME_ZONE in form and "Collection time" in form
    assert client.post(url, data).url == visit_url(visit)
    shipment = Shipment.objects.get()
    assert shipment.collection_date == day and shipment.outside_window
    issues = Discrepancy.objects.filter(kind=Discrepancy.Kind.WINDOW)
    assert issues.count() == 2
    answer_url = reverse("portal-answer", args=[issues.first().pk])
    # The original calendar day and time zone explain the review, even when displayed elsewhere.
    with timezone.override("Pacific/Auckland"):
        for route in (visit_url(visit), visit_url(visit, "manifest"), answer_url):
            page = client.get(route).content.decode()
            assert f"{day} 23:15" in page and settings.TIME_ZONE in page
            assert "Outside window" in page
    assert client.post(answer_url, {"answer": "The visit started early."}).url == visit_url(visit)
    listing = client.get(reverse("research-portal"), {"status": "reply"})
    assert list(listing.context["page_obj"]) == [visit]  # The second question still needs a reply.


def test_collection_can_precede_a_later_dispatch_without_a_timing_query(
    client, account, staff, visit
):
    day = visit.scheduled_on - timedelta(days=3)
    earlier = make_visit(staff, site=visit.participant.site, scheduled_on=day)
    url = visit_url(earlier, "dispatch")
    data = payload(earlier)
    bad = {**data, "collected_at": (timezone.now() - timedelta(minutes=5)).isoformat()}
    assert b"Collection cannot be later than dispatch" in client.post(url, bad).content
    assert not Shipment.objects.exists()
    data["collected_at"] = datetime.combine(day, time(9, 15)).isoformat()
    assert client.post(url, data).url == visit_url(earlier)
    assert Shipment.objects.get().outside_window is False
    assert not Discrepancy.objects.exists()
    assert f"{day} 09:15" in client.get(visit_url(earlier, "manifest")).content.decode()


@pytest.mark.parametrize(
    ("language", "ui"),
    [
        (
            "en",
            (
                "Study visits",
                "Awaiting dispatch",
                "Confirm the blank barcodes",
                "Reply needed",
                "Why was this expected container omitted from the dispatch?",
                "Dispatch manifest",
                "Unknown",
                "Line",
                "Study locked",
            ),
        ),
        (
            "es",
            (
                "Visitas del estudio",
                "Pendiente de envío",
                "Confirme los códigos de barras en blanco",
                "Pendiente de respuesta",
                "¿Por qué se omitió este recipiente previsto del envío?",
                "Manifiesto de envío",
                "Desconocida",
                "Línea",
                "Estudio bloqueado",
            ),
        ),
        (
            "de",
            (
                "Studienvisiten",
                "Versand ausstehend",
                "Bestätigen oder ergänzen Sie die leeren Barcodefelder",
                "Antwort erforderlich",
                "Warum wurde dieser erwartete Behälter nicht versandt?",
                "Versandmanifest",
                "Unbekannt",
                "Zeile",
                "Studie gesperrt",
            ),
        ),
        (
            "fr",
            (
                "Visites d’étude",
                "En attente d’expédition",
                "Confirmez ou renseignez les codes-barres",
                "Réponse requise",
                "Pourquoi ce contenant attendu a-t-il été omis de l’expédition ?",
                "Manifeste d’expédition",
                "Inconnue",
                "Ligne",
                "Étude verrouillée",
            ),
        ),
    ],
    ids=("en", "es", "de", "fr"),
)
def test_localized_site_scope_dispatch_and_locked_reply(
    client, account, visit, staff, language, ui
):
    listing, awaiting, validation, reply_needed, question, manifest, unknown, line, locked = ui
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    same_org = ClientSite.objects.create(client=account.client, name="Other coded site")
    other_visit = make_visit(staff, site=same_org, code="OTHER-SITE")
    hidden_query = declare_omission(staff, other_visit)
    page = client.get(reverse("research-portal"), {"status": "awaiting"})
    assert page.status_code == 200 and page.headers["Content-Language"] == language
    page_text = page.content.decode()
    assert listing in page_text and awaiting in page_text and "OTHER-SITE" not in page_text
    assert [row.pk for row in page.context["page_obj"]] == [visit.pk]
    for url in (
        visit_url(other_visit),
        visit_url(other_visit, "dispatch"),
        visit_url(other_visit, "manifest"),
        reverse("portal-answer", args=[hidden_query.pk]),
    ):
        assert client.get(url).status_code == 404
    assert client.post(visit_url(other_visit, "dispatch"), payload(other_visit)).status_code == 404
    assert (
        client.post(
            reverse("portal-answer", args=[hidden_query.pk]), {"answer": "00 NO"}
        ).status_code
        == 404
    )
    assert not AccessRecord.objects.exists()

    dispatch_url = visit_url(visit, "dispatch")
    data = payload(visit, first="00aX-01", second="")
    page = client.post(dispatch_url, data)
    assert page.status_code == 200 and validation in page.content.decode()
    assert not Shipment.objects.filter(visit=visit).exists()
    assert client.post(dispatch_url, {**data, "confirm_omissions": "on"}).url == visit_url(visit)
    issue = Discrepancy.objects.get(specimen__visit=visit)
    assert issue.question == "Why was this expected container omitted from the dispatch?"
    answer_url = reverse("portal-answer", args=[issue.pk])
    page = client.get(visit_url(visit)).content.decode()
    assert all(
        text in page for text in (reply_needed, question, f"{line} {issue.specimen_id}", "00aX-01")
    )
    assert issue.finding not in page and staff.username not in page
    assert (
        list(client.get(reverse("research-portal"), {"status": "reply"}).context["page_obj"])[0].pk
        == visit.pk
    )
    page = client.get(visit_url(visit, "manifest")).content.decode()
    assert all(text in page for text in (manifest, unknown, "MAN-281", "00aX-01"))
    assert question not in page and staff.username not in page

    assert client.get(answer_url).status_code == 200
    main = Specimen.objects.get(barcode="00aX-01")
    missing = services.mark_missing(
        actor=staff, specimen_id=main.pk, expected_revision=main.revision, reason="M1 absent"
    )
    for query in (issue, missing):
        services.resolve_query(
            actor=staff, discrepancy_id=query.pk, expected_revision=query.revision, reason="Checked"
        )
    lock(staff, visit.participant.study, reason="LOCK-00")

    page = client.post(answer_url, {"answer": "00x  MX2"})
    assert page.status_code == 200
    assert locked in page.content.decode() and "00x  MX2" in page.content.decode()
    issue.refresh_from_db()
    assert issue.resolved_at and issue.resolution == "Checked" and issue.answer == ""
    assert not AuditEvent.objects.filter(action="discrepancy.answered").exists()
    assert client.get(visit_url(visit, "manifest")).status_code == 200
    assert client.get(reverse("specimen-detail", args=[issue.specimen_id])).status_code == 403
    PortalAccess.objects.filter(user=account).update(ends_at=timezone.now() - timedelta(minutes=1))
    assert client.get(visit_url(visit, "manifest")).status_code == 404
    assert client.post(answer_url, {"answer": "00x  MX2"}).status_code == 404
