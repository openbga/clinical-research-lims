"""Compare specimen history across a backup and restore."""

from core.management.inventory import HistoryInventoryCommand
from portalresearch.models import WithdrawalNotice, WithdrawalResolution
from specimens.models import (
    Arrival,
    CustodyEvent,
    Discrepancy,
    DispositionApproval,
    DispositionExecution,
    DispositionInstruction,
    DispositionItem,
    RetainedCancellation,
    RetainedDispatch,
    RetainedLine,
    RetainedReceipt,
    RetainedResolution,
    RetainedShipment,
    RetentionRule,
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
        "retention_rules": RetentionRule,
        "withdrawal_notices": WithdrawalNotice,
        "withdrawal_resolutions": WithdrawalResolution,
        "disposition_instructions": DispositionInstruction,
        "disposition_items": DispositionItem,
        "disposition_approvals": DispositionApproval,
        "disposition_executions": DispositionExecution,
        "retained_shipments": RetainedShipment,
        "retained_lines": RetainedLine,
        "retained_cancellations": RetainedCancellation,
        "retained_dispatches": RetainedDispatch,
        "retained_receipts": RetainedReceipt,
        "retained_resolutions": RetainedResolution,
    }
