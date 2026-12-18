"""Compare specimen history across a backup and restore."""

from core.management.inventory import HistoryInventoryCommand
from specimens.models import CustodyEvent, Discrepancy, Shipment, Specimen


class Command(HistoryInventoryCommand):
    help = "Print or compare counts and digests of manifests, specimens, custody and discrepancies."
    label = "specimen"
    tables = {
        "manifests": Shipment,
        "specimens": Specimen,
        "custody_events": CustodyEvent,
        "discrepancies": Discrepancy,
    }
