"""Compare specimen history across a backup and restore."""

from core.management.inventory import HistoryInventoryCommand
from specimens.models import (
    Arrival,
    CustodyEvent,
    Discrepancy,
    Shipment,
    Specimen,
    StorageBox,
    StoragePlacement,
    StorageUnit,
)


class Command(HistoryInventoryCommand):
    help = "Print or compare counts and digests of specimen records and their history."
    label = "specimen"
    tables = {
        "manifests": Shipment,
        "specimens": Specimen,
        "arrivals": Arrival,
        "custody_events": CustodyEvent,
        "discrepancies": Discrepancy,
        "storage_units": StorageUnit,
        "storage_boxes": StorageBox,
        "storage_placements": StoragePlacement,
    }
