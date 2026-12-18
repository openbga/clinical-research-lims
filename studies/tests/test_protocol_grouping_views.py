"""Grouped draft controls and staff pages never substitute a test count for a container count."""

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse

from accounts.models import User
from accounts.roles import MASKING_CAPABILITY
from results.tests.factories import make_grouped_visit
from specimens import services as receiving
from specimens.tests.factories import arrival, manifest
from studies import masking, protocols, scheduling, services
from studies.models import Requirement, Visit
from studies.permissions import staff_studies
from studies.selectors import visit_queue, visits_to_reconcile
from studies.tests.closeout_helpers import lock
from studies.tests.factories import make_visit
from studies.views import _audit_rows


def url(route, record):
    return reverse(route, args=[record.pk])


def test_history_distinguishes_repeated_tests_after_plan_rename_and_removal(
    study, manager, client, django_assert_num_queries
):
    draft = study.protocols.get()
    scope = dict(actor=manager, study_id=study.pk, protocol_id=draft.pk, reason="Revise tests")
    morning, evening = [
        draft.plans.create(name="Visit A", timepoint=point, day=1)
        for point in ("Morning", "Evening")
    ]
    for revision, plan in [(1, morning), (3, evening)]:
        first, second = [
            plan.requirements.create(
                test_code=code, storage_condition="ambient", specimen_type="Matrix A", unit="AU"
            )
            for code in ("MX1", "MX2")
        ]
        added = protocols.save_requirement(
            **scope,
            expected_revision=revision,
            plan_id=plan.pk,
            container_id=first.pk,
            test_code="MX3",
            unit="AU",
        )
        protocols.move_test(
            **scope,
            expected_revision=revision + 1,
            plan_id=plan.pk,
            requirement_id=added.pk,
            container_id=second.pk,
        )

    for revision, item in enumerate(morning.requirements.order_by("-pk"), 5):
        protocols.remove_requirement(
            **scope,
            expected_revision=revision,
            plan_id=morning.pk,
            requirement_id=item.pk,
        )
    protocols.remove_plan(**scope, expected_revision=8, plan_id=morning.pk)
    protocols.save_plan(
        **scope, expected_revision=9, plan_id=evening.pk, name="Visit B", timepoint="Later", day=2
    )

    with django_assert_num_queries(1):
        history = _audit_rows(draft)
    client.force_login(manager)
    html = client.get(url("protocol-detail", draft)).content.decode()
    test = "MX3 · Matrix A · Ambient · Numeric · AU"
    for plan in [morning, evening]:
        added = f"{plan} · {test} · Container MX1"
        moved = f"{added} → {test} · Container MX2"
        events = {
            event.action: event
            for event in history
            if event.after.get("test_code") == "MX3" and event.after["plan"] == plan.pk
        }
        assert events["protocol.test_added"].detail == added
        change = events["protocol.test_moved"]
        assert change.before["plan_label"] == change.after["plan_label"] == str(plan)
        assert change.detail == moved and moved in html
    removed = next(
        event
        for event in history
        if event.before.get("test_code") == "MX3" and event.action == "protocol.requirement_removed"
    )
    assert removed.detail == f"Visit A · Morning · {test} · Container MX2"


@pytest.fixture
def grouped(manager, client):
    old = make_grouped_visit(manager)
    draft = protocols.amend_protocol(
        actor=manager,
        study_id=old.participant.study_id,
        source_id=old.plan.protocol_id,
        label="Version 2",
        reason="Check the planned containers",
    )
    client.force_login(manager)
    return old, draft.plans.get()


def test_add_validation_inherited_type_and_older_edits_never_move_a_test(grouped, client):
    old, plan = grouped
    first = plan.requirements.get(test_code="MX1")
    other = plan.requirements.get(test_code="MX4")
    back = reverse("protocol-detail", args=[plan.protocol_id], query={"plan": plan.pk})
    add = url("requirement-test-add", first)
    form = client.get(add).context["form"]
    assert form["specimen_type"].field.disabled and form["specimen_type"].value() == "Matrix A"
    assert form["reason"].field.required
    posted = dict(
        expected_revision=1,
        test_code="mx2",
        unit="AU",
        reason="Keep the same container",
        container_id=other.pk,
        specimen_type="Forged type",
    )
    bad = client.post(add, posted).context["form"]
    assert bad["reason"].value() == posted["reason"] and bad["specimen_type"].value() == "Matrix A"
    assert "already expects" in str(bad.errors)
    posted.update(test_code="Mx5")
    assert client.post(add, posted).url == back
    test = plan.requirements.get(test_code="Mx5")
    assert test.container == first and test.specimen_type == "Matrix A"
    # A numeric form from before the upgrade includes neither format nor membership.
    older = dict(
        expected_revision=2,
        specimen_type="Matrix A",
        test_code="Mx5",
        unit="Q",
        reason="Correct the unit",
    )
    edit = url("requirement-edit", test)
    assert client.get(edit).context["form"]["specimen_type"].field.disabled
    assert client.post(edit, older).url == back
    test.refresh_from_db()
    assert test.unit == "Q" and test.result_format == "numeric" and test.container == first
    assert (
        client.post(
            edit, {**older, "expected_revision": 3, "container_id": other.pk, "unit": "U"}
        ).url
        == back
    )
    test.refresh_from_db()
    assert test.unit == "U" and test.container == first
    assert client.get(url("requirement-test-add", test)).status_code == 404
    assert client.get(url("requirement-test-add", old.requirements().first())).status_code == 404
    for action in ["requirement-remove", "requirement-move"]:
        assert client.get(url(action, first)).status_code == 404
        denied = client.post(
            url(action, first), dict(expected_revision=4, container_id=other.pk, reason="Group")
        )
        assert b"Move or remove" in denied.content
    assert plan.protocol.study.protocols.get(published_at=None).revision == 4


def test_only_explicit_scoped_destinations_and_fresh_revisions_can_move_tests(grouped, client):
    old, plan = grouped
    first, other = plan.requirements.filter(container=None)
    test, sibling = first.additional_tests.all()
    different = plan.requirements.create(
        test_code="DIFFERENT", storage_condition="ambient", specimen_type="Matrix B", unit="AU"
    )
    foreign = plan.protocol.plans.create(name="Other", day=2).requirements.create(
        test_code="NOT-HERE",
        storage_condition="ambient",
        specimen_type=first.specimen_type,
        unit="AU",
    )
    path = url("requirement-move", test)
    response = client.get(path)
    field = response.context["form"]["container_id"]
    assert field.value() is None and field.field.required
    assert field.field.choices == [
        ("", "Choose a container"),
        ("separate", "Separate container"),
        (str(other.pk), "MX4 · Matrix A"),
    ]
    assert b"NOT-HERE" not in response.content and b"DIFFERENT" not in response.content
    posted = dict(expected_revision=1, reason="Move to the other container")
    for invalid in [
        "",
        test.pk,
        first.pk,
        sibling.pk,
        different.pk,
        foreign.pk,
        old.requirements().first().pk,
    ]:
        form = client.post(path, {**posted, "container_id": invalid}).context["form"]
        assert set(form.errors) == {"container_id"}
        assert form["reason"].value() == posted["reason"]
    assert "container_id" in client.post(path, posted).context["form"].errors
    assert client.post(path, {**posted, "container_id": other.pk}).status_code == 302
    stale = client.post(path, {**posted, "container_id": "separate"}).context["form"]
    assert "Reload" in str(stale.non_field_errors())
    assert (
        stale["reason"].value() == posted["reason"] and stale["container_id"].value() == "separate"
    )
    test.refresh_from_db()
    assert test.container == other
    assert (
        client.post(
            path, {**posted, "expected_revision": 2, "container_id": "separate"}
        ).status_code
        == 302
    )
    test.refresh_from_db()
    assert test.container is None and test.allowed_codes == ["007", "A-2"]
    assert "separate" not in dict(client.get(path).context["form"]["container_id"].field.choices)


def test_protocol_controls_require_assignment_role_and_open_study(grouped, client, manager, staff):
    old, plan = grouped
    first = plan.requirements.get(test_code="MX1")
    extra = first.additional_tests.first()
    add = url("requirement-test-add", first)
    move = url("requirement-move", extra)
    detail = url("protocol-detail", plan.protocol)
    analyst = staff("reader", "analyst")
    study = old.participant.study
    services.add_member(actor=manager, study_id=study.pk, user_id=analyst.pk)
    portal = User.objects.create_user(
        "site", "site@example.invalid", client=old.participant.site.client
    )
    client.force_login(analyst)
    html = client.get(detail).content.decode()
    assert "MX2" in html and add not in html and move not in html
    posted = dict(
        expected_revision=1,
        container_id="separate",
        test_code="MX5",
        unit="AU",
        reason="Test notes",
    )
    for actor, status in [(analyst, 403), (staff("peer", "study_manager"), 404), (portal, 403)]:
        client.force_login(actor)
        for path in (add, move):
            assert client.get(path).status_code == status
            assert client.post(path, posted).status_code == status
    client.force_login(manager)
    scheduling.change_visit_status(
        actor=manager,
        study_id=study.pk,
        visit_id=old.pk,
        expected_revision=1,
        status=Visit.Status.CANCELLED,
        reason="Stop visit",
    )
    lock(manager, study)
    html = client.get(detail).content.decode()
    assert "Study locked" in html and add not in html and move not in html
    for path in (add, move):
        assert client.get(path).url == detail
        page = client.post(path, posted)
        assert b"Test notes" in page.content and b"Study locked" in page.content
    assert first.additional_tests.count() == 2 and plan.requirements.count() == 4


def test_protocol_and_visit_keep_member_codes_visible_with_masking_guidance(
    grouped, client, manager
):
    old, plan = grouped
    manager.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))
    scope = dict(actor=manager, study_id=old.participant.study_id)
    assert set(masking.available_tests(manager, scope["study_id"])) == {"MX1", "MX2", "MX3", "MX4"}
    decision = dict(**scope, intent="protect", test_code="MX2")
    masking.decide(**decision, token=masking.confirmation_token(**decision), reason="Review")
    coded = plan.requirements.get(test_code="MX2")
    protocols.save_requirement(
        **scope,
        protocol_id=plan.protocol_id,
        plan_id=plan.pk,
        requirement_id=coded.pk,
        expected_revision=1,
        test_code="mx2",
        result_format="coded",
        allowed_codes=["007", "A-2"],
        reason="Update capitalization",
    )
    protocol = client.get(url("protocol-detail", plan.protocol))
    publish = client.get(url("protocol-publish", plan.protocol))
    for page in [protocol, publish]:
        assert b"Protection follows a local test code" in page.content
        assert b"Review any new codes" in page.content
    assert b"2 expected containers" in protocol.content
    assert b"007, A-2" in protocol.content
    assert b"Container MX1" in protocol.content
    protocols.publish_protocol(
        **scope, protocol_id=plan.protocol_id, expected_revision=2, reason="Checked"
    )
    assert set(masking.available_tests(manager, scope["study_id"])) == {"MX1", "MX3", "MX4"}
    new = make_visit(study=old.participant.study, site=old.participant.site)
    for visit, code in [(old, "MX2"), (new, "mx2")]:
        response = client.get(url("visit-detail", visit))
        assert [item.test_code for item in response.context["requirements"]] == ["MX1", "MX4"]
        assert f"{code} · Coded" in response.content.decode() and b"Qualitative" in response.content
        assert b"0 of 2 received" in response.content
        participant = client.get(url("participant-detail", visit.participant))
        assert participant.context["visits"][0].expected == 2


def test_physical_work_ends_when_each_container_is_received(staff, client):
    worker = staff("receiver", "client_services")
    visit = make_grouped_visit(worker)
    rows = visit_queue(staff_studies(worker))
    assert visits_to_reconcile(rows).get() == visit
    receiving.dispatch(actor=worker, **manifest(visit))
    one, two = visit.specimens.order_by("requirement_id")
    assert one.test_requests.count() == 3 and two.test_requests.count() == 1
    receiving.receive(actor=worker, **arrival(one))
    row = rows.get()
    assert (row.expected, row.received, row.accepted) == (2, 1, 1)
    assert visits_to_reconcile(rows).get() == row
    client.force_login(worker)
    queue = reverse("visit-list")
    for attention in ["incomplete", "reconcile"]:
        assert list(client.get(queue, {"attention": attention}).context["page_obj"]) == [visit]
    receiving.receive(actor=worker, **arrival(two))
    row = rows.get()
    assert (row.expected, row.received, row.accepted) == (2, 2, 2)
    assert not visits_to_reconcile(rows).exists()
    for attention in ["incomplete", "reconcile"]:
        assert not list(client.get(queue, {"attention": attention}).context["page_obj"])


@pytest.mark.django_db(transaction=True)
def test_many_groups_and_paged_visit_counts_have_bounded_queries(
    grouped, client, manager, django_assert_max_num_queries
):
    old, plan = grouped
    # Repeated specimen type is intentional. Each first test represents a different container.
    roots = Requirement.objects.bulk_create(
        Requirement(
            plan=plan,
            test_code=f"Z{i:02}",
            storage_condition="ambient",
            specimen_type="Matrix A",
            unit="Q",
        )
        for i in range(30)
    )
    Requirement.objects.bulk_create(
        Requirement(
            plan=plan,
            container=root,
            test_code=f"{root.test_code}A",
            storage_condition="ambient",
            specimen_type=root.specimen_type,
            result_format="qualitative",
        )
        for root in roots
    )
    detail = url("protocol-detail", plan.protocol)
    with django_assert_max_num_queries(35):
        page = client.get(detail)
    assert b"32 expected containers" in page.content and b"Z29A" in page.content
    with django_assert_max_num_queries(25):
        protocols.publish_protocol(
            actor=manager,
            study_id=plan.protocol.study_id,
            protocol_id=plan.protocol_id,
            expected_revision=1,
            reason="Review all groups",
        )
    visits = [make_visit(study=old.participant.study, site=old.participant.site) for _ in range(26)]
    make_grouped_visit(code="OTHER-TRIAL")
    with django_assert_max_num_queries(35):
        visit_page = client.get(url("visit-detail", visits[0]))
    assert len(visit_page.context["requirements"]) == 32 and b"Z29A" in visit_page.content
    queue = reverse("visit-list")
    collected = {}
    for number in [1, 2]:
        with django_assert_max_num_queries(35):
            page = client.get(queue, {"attention": "reconcile", "page": number})
        rows = page.context["page_obj"]
        assert rows.number == number and rows.paginator.count == 27
        collected.update((row.pk, row.expected) for row in rows)
        assert b"OTHER-TRIAL" not in page.content
    assert collected == {old.pk: 2, **{visit.pk: 32 for visit in visits}}
