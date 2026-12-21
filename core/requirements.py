"""Product requirements, versioned with the tests that cite their stable IDs."""

REQUIREMENTS = {
    "REC-001": ("Receiving", "Receipt requires an authorized role and current study access."),
    "REC-002": ("Receiving", "The received barcode must match the declared container."),
    "REC-003": ("Receiving", "Receipt cannot precede dispatch or be in the future."),
    "REC-004": ("Receiving", "Late receipt requires a reason and resolves the missing item."),
    "REC-005": ("Receiving", "A custody transfer must change the container’s location."),
    "RES-001": ("Results", "Numeric revisions preserve the entered decimal places and unit."),
    "RES-002": ("Results", "An account that entered any revision cannot review the request."),
    "RES-003": ("Results", "A quality hold requires a reason and prevents release."),
    "RES-004": ("Results", "A pending correction suspends the previous release for export."),
    "RES-005": ("Results", "Entry and review each commit together with their audit event."),
    "TRF-001": ("Transfers", "Preparation checks the preview against current released rows."),
    "TRF-002": ("Transfers", "A pending correction blocks handoff of the affected file."),
    "TRF-003": ("Transfers", "Reissues and corrections refer back to the earlier delivery."),
    "TRF-004": ("Transfers", "Row acknowledgements leave the batch decision separate."),
    "TRF-005": ("Transfers", "Only a sent batch can receive a single final response."),
}
