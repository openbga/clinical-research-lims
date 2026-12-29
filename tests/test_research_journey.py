"""One team's work crosses five apps. Counts, permissions and links must stay in step."""

import pytest
from django.core.management import call_command
from django.urls import reverse

from accounts.models import User
from results.models import Result
from specimens.models import Specimen
from studies.models import Study, Visit
from studies.services import change_member
from transfers.models import State, Transfer
from transfers.services import compare_acknowledgement, record_step, review_acknowledgement

pytestmark = pytest.mark.django_db


@pytest.fixture
def team(monkeypatch, settings):
    # These tests exercise the ordinary demo setup, without benchmarking password hashing.
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    call_command("seed_demo", verbosity=0)
    return {u.username.removeprefix("demo_"): u for u in User.objects.all()}


def test_supervisor_queues_match_the_destination_and_one_visit_per_dispatch(client, team):
    client.force_login(team["supervisor"])
    response = client.get(reverse("dashboard"))
    queues = response.context["queues"]
    assert {q["label"]: (q["count"], q["unit"]) for q in queues if q["area"] == "records"} == {
        "Protocol drafts": (1, "study"),
        "Awaiting receipt": (3, "specimen"),
        "Open discrepancies": (5, "discrepancy"),
        "Awaiting result entry": (4, "test_request"),
        "Returned for correction": (1, "test_request"),
        "Awaiting repeat": (0, "test_request"),
        "Quality holds": (1, "test_request"),
        "Alert values to notify": (1, "alert"),
        "Awaiting independent review": (2, "test_request"),
        "Transfer setup": (0, "study"),
        "Affected deliveries": (0, "study"),
        "Results to prepare": (1, "study"),
        "Prepared files to review": (0, "study"),
        "Awaiting sponsor response": (1, "study"),
        "Acknowledgements to review": (0, "study"),
    }
    for label in ("1 test request", "2 test requests", "3 specimens", "5 discrepancies"):
        assert f'<span class="visually-hidden">{label}</span>' in response.content.decode()
    for queue in queues:
        page = client.get(queue["url"])
        assert page.status_code == 200, queue["url"]
        assert page.context["filter_form"].is_valid(), queue["url"]
        assert page.context["page_obj"].paginator.count == queue["count"], queue["url"]
    visits = list(response.context["pending_visits"])
    assert len(visits) == 5
    assert all(row.status == Visit.Status.SCHEDULED for row in visits)
    assert not any(hasattr(row, "shipment") for row in visits)
    for row in visits:
        assert reverse("visit-detail", args=[row.pk]) in response.content.decode()
    page = client.get(reverse("visit-list"), {"status": "scheduled", "dispatch": "pending"})
    assert {row.pk for row in page.context["page_obj"]} == {row.pk for row in visits}


def test_each_staff_role_gets_its_own_actions_and_worklist(client, team):
    expected = {
        "study_manager": {"Protocol drafts", "Open discrepancies"},
        "client_services": {"Open discrepancies", "Awaiting receipt"},
        "analyst": {
            "Awaiting result entry",
            "Awaiting repeat",
            "Returned for correction",
            "Quality holds",
        },
        "reviewer": {"Awaiting independent review", "Alert values to notify"},
        "data_manager": {
            "Transfer setup",
            "Affected deliveries",
            "Results to prepare",
            "Prepared files to review",
            "Awaiting sponsor response",
            "Acknowledgements to review",
        },
        "billing": set(),
    }
    for role, labels in expected.items():
        client.force_login(team[role])
        dashboard = client.get(reverse("dashboard"))
        assert dashboard.status_code == 200
        queues = [q for q in dashboard.context["queues"] if q["area"] == "records"]
        assert {q["label"] for q in queues} == labels, role
        for q in queues:
            assert client.get(q["url"]).status_code == 200, (role, q["url"])
        if role == "billing":
            assert b"AURORA-01" not in dashboard.content
            assert client.get(reverse("study-list")).status_code == 403
    for role in ("client", "client_site"):
        client.force_login(team[role])
        assert client.get("/").url == reverse("portal:home")
        assert client.get(reverse("research-portal")).status_code == 200
        for route in ("study-list", "visit-list", "result-list", "transfer-list"):
            assert client.get(reverse(route)).status_code == 403


def test_assignment_change_affects_counts_detail_and_frozen_download_in_one_session(client, team):
    study = Study.objects.get(code="AURORA-01")
    supervisor = team["supervisor"]
    sample = Specimen.objects.get(barcode="AUR-001-A")
    file = Transfer.objects.filter(specification__study=study).first()
    assert Result.objects.filter(specimen=sample).exists()
    resources = [
        ("study-detail", study.pk),
        ("study-metrics", study.pk),
        ("visit-detail", sample.visit_id),
        ("specimen-detail", sample.pk),
        ("result-detail", sample.pk),
        ("transfer-detail", file.pk),
        ("transfer-download", file.pk),
    ]
    urls = [reverse(name, args=[pk]) for name, pk in resources]
    client.force_login(supervisor)
    report = client.get(reverse("study-metrics", args=[study.pk]))
    urls.extend(
        [report.context["download"], report.context["tables"][0]["rows"][0]["cells"][0]["url"]]
    )
    for url in urls:
        assert client.get(url).status_code == 200, url
    change_member(
        actor=team["study_manager"],
        study_id=study.pk,
        user_id=supervisor.pk,
        expected_revision=study.members.get(user=supervisor).revision,
        reason="The example supervisor has left this study.",
    )
    dashboard = client.get("/")
    assert b"AURORA-01" not in dashboard.content
    assert b"ORBIT-02" in dashboard.content
    assert not any(
        q["count"]
        for q in dashboard.context["queues"]
        if q["area"] == "records"
        and q["label"] not in {"Protocol drafts", "Awaiting sponsor response"}
    )
    for url in urls:
        assert client.get(url).status_code in (403, 404), url


def test_masking_keeps_result_counts_and_limits_transfer_queues_to_readers(client, team):
    from django.contrib.auth.models import Permission

    from accounts.roles import MASKING_CAPABILITY
    from studies import masking

    supervisor = team["supervisor"]
    manager = team["study_manager"]
    manager.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))
    first = Study.objects.get(code="AURORA-01")
    second = Study.objects.get(code="ORBIT-02")
    client.force_login(supervisor)

    def change(study, intent):
        target = {"test_code": "MX1"} if intent == "protect" else {"user_id": supervisor.pk}
        request = dict(actor=manager, study_id=study.pk, intent=intent, **target)
        masking.decide(
            **request, token=masking.confirmation_token(**request), reason="Access review"
        )

    def check(ready, sent):
        dashboard = client.get(reverse("dashboard"))
        queues = {item["label"]: item for item in dashboard.context["queues"]}
        for name, expected in (
            ("Awaiting result entry", 4),
            ("Returned for correction", 1),
            ("Quality holds", 1),
            ("Awaiting independent review", 2),
            ("Alert values to notify", ready),
            ("Results to prepare", ready),
            ("Awaiting sponsor response", sent),
        ):
            assert queues[name]["count"] == expected
            assert client.get(queues[name]["url"]).context["page_obj"].paginator.count == expected
        # The checklist still blocks closeout on the hidden file, without offering its link.
        response = client.get(reverse("study-closeout", args=[second.pk]))
        sheet = response.context["sheet"]
        assert sheet.counts["sent"] == 1 and not sheet.ready
        link = reverse("transfer-study", args=[second.pk])
        assert (link in response.content.decode()) is bool(sent)

    change(first, "protect")
    change(second, "protect")
    check(0, 0)
    change(second, "grant")
    check(0, 1)
    change(first, "grant")
    change(second, "revoke")
    check(1, 0)


def test_new_layout_and_changed_delivery_cannot_look_clear_to_the_data_manager(client, team):
    from results.models import Quality
    from results.services import submit_result
    from studies.services import add_member, create_study

    study = create_study(
        actor=team["study_manager"],
        code="SKY-03",
        title="Synthetic study",
        sponsor="Example Research Foundation",
        label="A",
    )
    add_member(actor=team["study_manager"], study_id=study.pk, user_id=team["data_manager"].pk)
    sample = Specimen.objects.get(barcode="ORB-011-A")
    submit_result(
        actor=team["analyst"],
        specimen_id=sample.pk,
        value="6.240",
        qc=Quality.HOLD,
        expected_revision=1,
        reason="Example awaiting review.",
    )
    client.force_login(team["data_manager"])
    dashboard = client.get("/")
    queues = {q["label"]: q for q in dashboard.context["queues"]}
    for name, code in (("Transfer setup", "SKY-03"), ("Affected deliveries", "ORBIT-02")):
        assert queues[name]["count"] == 1
        page = client.get(queues[name]["url"])
        assert [row.code for row in page.context["page_obj"]] == [code]
        assert b"6.240" not in page.content
    assert b"6.240" not in dashboard.content


@pytest.mark.requirement("TRF-013")
def test_final_response_does_not_clear_the_last_acknowledgement_queue(client, team):
    manager = team["data_manager"]
    aurora = Study.objects.get(code="AURORA-01")
    orbit = Study.objects.get(code="ORBIT-02")
    # Limit the manager to ORBIT, leaving an outstanding comparison on both studies.
    change_member(
        actor=team["study_manager"],
        study_id=aurora.pk,
        user_id=manager.pk,
        expected_revision=aurora.members.get(user=manager).revision,
        reason="Transfer responsibility reassigned",
    )

    def compare(study, decision):
        batch = Transfer.objects.get(specification__study=study)
        release = batch.rows.first().cells["release"]
        comparison, _ = compare_acknowledgement(
            actor=team["supervisor"],
            study_id=study.pk,
            transfer_id=batch.pk,
            content=f"transfer,release,status\n{batch},{release},{decision}\n".encode(),
        )
        return comparison

    compare(aurora, "rejected")
    first = compare(orbit, "rejected")
    second = compare(orbit, "accepted")  # ORBIT has a second release missing from this file.
    target = dict(actor=manager, study_id=orbit.pk, transfer_id=first.transfer_id)
    record_step(**target, action=State.ACCEPTED, reference="EX-FINAL")
    label = "Acknowledgements to review"
    clear = b'role="status">Nothing is waiting for you right now.'

    def queue(response):
        return next(q for q in response.context["queues"] if q["label"] == label)

    client.force_login(team["supervisor"])
    assert queue(client.get("/"))["count"] == 2
    client.force_login(manager)
    for comparison in (first, second):
        dashboard = client.get("/")
        assert not dashboard.context["queues_clear"]
        assert clear not in dashboard.content
        pending = queue(dashboard)
        assert pending["count"] == 1 and pending["unit"] == "study"
        assert list(client.get(pending["url"]).context["page_obj"]) == [orbit]
        review_acknowledgement(
            **target, acknowledgement_id=comparison.pk, reason="Sponsor clarified the reply"
        )
    dashboard = client.get("/")
    assert queue(dashboard)["count"] == 0 and dashboard.context["queues_clear"]
    assert clear in dashboard.content


@pytest.mark.django_db(transaction=True)
def test_role_prefetch_lives_only_for_the_current_page_snapshot(team, django_assert_num_queries):
    from types import SimpleNamespace

    from django.contrib.auth.models import Group

    from accounts.roles import effective_roles
    from core.concurrency import one_reading, reading_account

    supervisor = team["supervisor"]
    role = Group.objects.get(name="supervisor")
    with one_reading():
        current = reading_account(SimpleNamespace(user=supervisor))
        with django_assert_num_queries(0):
            assert effective_roles(current) == {"supervisor"}
        # The prefetched groups belong to this instance alone.
        with django_assert_num_queries(1):
            assert effective_roles(supervisor) == {"supervisor"}
    # An ordinary read of the old object must not give it the old assignment.
    supervisor.groups.remove(role)
    assert not effective_roles(current)
    with one_reading():
        assert not effective_roles(reading_account(SimpleNamespace(user=current)))


@pytest.mark.django_db(transaction=True)
def test_supervisor_dashboard_bounded_in_a_real_page_read(
    client, team, django_assert_max_num_queries
):
    client.force_login(team["supervisor"])
    client.get("/")
    with django_assert_max_num_queries(25):
        response = client.get("/")
    assert response.status_code == 200 and len(response.context["queues"]) == 16
