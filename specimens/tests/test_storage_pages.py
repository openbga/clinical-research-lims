"""Occupancy is lab-wide. Container identity and inventory follow current study scope."""

import csv

import pytest
from django.urls import reverse

from core.models import AccessKind, AccessRecord
from specimens.models import StorageBox, StoragePlacement, StorageUnit
from studies.tests.factories import make_visit

from .factories import make_specimen

pytestmark = pytest.mark.django_db


def route(name, obj):
    return reverse(name, args=[obj.pk])


@pytest.fixture
def box():
    unit = StorageUnit.objects.create(code="FZ-1", name="Freezer", condition="frozen")
    return StorageBox.objects.create(unit=unit, code="BX-1", rows=6, columns=5)


def test_manage_storage(client, account, receiver):
    client.force_login(account("manager", "supervisor"))
    index = reverse("storage-list")
    create = reverse("storage-unit-create")
    assert f'href="{create}"' in client.get(index).content.decode()
    fields = {"code": "FR-1", "name": "North", "condition": "refrigerated"}
    assert client.post(create, fields).url == index
    unit = StorageUnit.objects.get()
    duplicate = client.post(create, {**fields, "code": "fr-1"})
    assert duplicate.context["form"].has_error("code")
    assert b"North" in duplicate.content

    add = route("storage-box-create", unit)
    fields = {"code": "B-1", "rows": 3, "columns": 4}
    assert client.post(add, {**fields, "rows": 0}).context["form"].has_error("rows")
    assert client.post(add, fields).url == index
    box = StorageBox.objects.get()
    grid = route("storage-box", box)
    assert grid in client.get(index).content.decode()
    retire = route("storage-box-retire", box)
    assert retire in client.get(grid).content.decode()
    assert client.post(retire, {}).context["form"].has_error("reason")
    reason = {"reason": "Replaced"}
    assert client.post(retire, reason).url == grid
    assert b"Retired" in client.get(grid).content
    retire_unit = route("storage-unit-retire", unit)
    token = client.get(retire_unit).context["form"]["original_state"].value()
    assert client.post(retire_unit, {**reason, "original_state": token}).url == index
    assert add not in client.get(index).content.decode()

    client.force_login(receiver)
    assert f'href="{create}"' not in client.get(index).content.decode()
    for url in (create, add, retire, retire_unit):
        assert client.get(url).status_code == 403
        assert client.post(url, reason).status_code == 403


@pytest.mark.requirement("RET-012", "RET-014")
def test_box_shows_only_authorized_barcodes_and_rechecks_retirement(client, account, visit, box):
    supervisor = account("storage", "supervisor")
    reader = account("box-reader", "analyst")
    visit.participant.study.members.create(user=reader)
    grid = route("storage-box", box)
    retire = route("storage-box-retire", box)
    client.force_login(supervisor)
    assert retire in client.get(grid).content.decode()
    assert client.get(retire).status_code == 200
    first = make_specimen(visit, barcode="VISIBLE-1")
    other = make_specimen(make_visit(code="OTHER"), barcode="PRIVATE-1")
    for column, specimen in enumerate((first, other), 1):
        StoragePlacement.objects.create(
            unit=box.unit, box=box, row=2, column=column, specimen=specimen
        )
    refused = client.post(retire, {"reason": "Replaced"})
    assert "Move all containers out" in str(refused.context["form"].non_field_errors())
    assert not StorageBox.objects.get().retired

    client.force_login(reader)
    index = client.get(reverse("storage-list"))
    unit = index.context["units"].get()
    assert unit.occupied == unit.boxes.get().occupied == 2
    assert b"OTHER" not in index.content
    page = client.get(grid)
    assert first.barcode.encode() in page.content
    assert route("specimen-detail", first) in page.content.decode()
    assert other.barcode.encode() not in page.content
    assert route("specimen-detail", other) not in page.content.decode()
    grid_body = page.content.split(b"<tbody>")[1].split(b"</tbody>")[0]
    assert grid_body.count(b"Occupied") == 1
    assert grid_body.count(b"Empty") == 28
    visit.participant.study.members.filter(user=reader).update(is_active=False)
    revoked = client.get(grid)
    assert revoked.status_code == 200 and revoked.context["occupied"] == 2
    assert first.barcode.encode() not in revoked.content
    assert route("specimen-detail", first) not in revoked.content.decode()


@pytest.mark.requirement("RET-015", "RET-016")
def test_full_inventory_access_and_download(client, receiver, visit, box, site_user):
    study = visit.participant.study
    first, second = visit.requirements()
    stored = make_specimen(visit, barcode="A-1", requirement=first)
    direct = make_specimen(visit, barcode="A-2", requirement=second)
    StoragePlacement.objects.create(unit=box.unit, box=box, row=3, column=4, specimen=stored)
    StoragePlacement.objects.create(unit=box.unit, specimen=direct)
    make_specimen(make_visit(study=study), barcode="UNSTORED-1")
    other = make_specimen(make_visit(code="OTHER"), barcode="OTHER-1")
    StoragePlacement.objects.create(unit=box.unit, specimen=other)
    shared = make_specimen(make_visit(receiver, code="SHARED"), barcode="SHARED-1")
    StoragePlacement.objects.create(unit=box.unit, specimen=shared)
    listing = route("storage-inventory", study)
    download = route("storage-download", study)
    client.force_login(receiver)
    assert listing in client.get(reverse("storage-list")).content.decode()
    inventory = client.get(listing)
    assert [row.specimen for row in inventory.context["page_obj"]] == [stored, direct]
    page = client.get(listing, {"q": "BX-1"})
    assert b"A-1" in page.content and b"A-2" not in page.content
    assert download in page.content.decode()
    assert route("storage-box", box) in page.content.decode()
    assert client.head(download).status_code == 200
    files = AccessRecord.objects.filter(kind=AccessKind.FILE)
    assert not files.exists()
    result = client.get(download)
    assert result["Content-Disposition"] == 'attachment; filename="inventory.csv"'
    assert "no-store" in result["Cache-Control"]
    assert list(csv.reader(result.content.decode().splitlines())) == [
        ["study", "barcode", "unit", "box", "row", "column", "storage_condition"],
        [study.code, "A-1", "FZ-1", "BX-1", "3", "4", "frozen"],
        [study.code, "A-2", "FZ-1", "", "", "", "frozen"],
    ]
    event = files.get()
    assert event.account == receiver
    assert event.object_type == "studies.study" and event.object_id == str(study.pk)
    assert client.get(download).content == result.content
    repeat = files.exclude(pk=event.pk).get()
    assert repeat.account == receiver and repeat.request_ref != event.request_ref
    assert repeat.object_type == "studies.study" and repeat.object_id == str(study.pk)
    study.members.filter(user=receiver).update(is_active=False)
    for url in (listing, download):
        assert client.get(url).status_code == 404
    client.force_login(site_user)
    for url in (reverse("storage-list"), route("storage-box", box), listing, download):
        assert client.get(url).status_code == 403
    assert files.count() == 2


def test_storage_query_budget(client, receiver, visit, box, django_assert_max_num_queries):
    for n in range(26):
        container = make_specimen(make_visit(study=visit.participant.study))
        StoragePlacement.objects.create(
            unit=box.unit, box=box, specimen=container, row=n // 5 + 1, column=n % 5 + 1
        )
    client.force_login(receiver)
    with django_assert_max_num_queries(42):
        grid = client.get(route("storage-box", box))
        assert grid.context["occupied"] == 26
    with django_assert_max_num_queries(42):
        page = client.get(route("storage-inventory", visit.participant.study))
        assert len(page.context["page_obj"]) == 25
        assert page.context["page_obj"].paginator.count == 26


@pytest.mark.requirement("RET-013")
def test_unit_retirement_rechecks_boxes_added_since_confirmation(client, account, box):
    client.force_login(account("supervisor", "supervisor"))
    retire = route("storage-unit-retire", box.unit)
    token = client.get(retire).context["form"]["original_state"].value()
    add = route("storage-box-create", box.unit)
    assert client.post(add, {"code": "BX-2", "rows": 3, "columns": 2}).status_code == 302
    response = client.post(retire, {"reason": "EX-1", "original_state": token})
    errors = response.context["form"].non_field_errors()
    assert "This record changed after you opened it" in str(errors)
    assert not StorageUnit.objects.get().retired
    assert box.unit.boxes.filter(retired=False).count() == 2
    fresh = client.get(retire).context["form"]["original_state"].value()
    assert client.post(retire, {"reason": "EX-1", "original_state": fresh}).status_code == 302
    assert StorageUnit.objects.get().retired
    assert box.unit.boxes.filter(retired=True).count() == 2
