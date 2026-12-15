"""Compare a sponsor CSV to one frozen transfer. Only line numbers leave the parser
for release IDs outside this file, even if they exist in a different transfer.
"""

import csv
import re
from collections import Counter
from io import StringIO

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from .models import AcknowledgementFinding, FindingKind, State

MAX_BYTES = 128 * 1024
MAX_ROWS = 500
HEADER = ["transfer", "release", "status"]


@sensitive_variables()
def _read(content, batch):
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError(_("Save the CSV as UTF-8 and try again.")) from None

    reader = csv.reader(StringIO(text, newline=""), strict=True)
    groups = {}
    try:
        if next(reader, []) != HEADER:
            # Translators: Keep the CSV header transfer,release,status literal.
            raise ValidationError(_("Use the header transfer,release,status in that order."))
        for line, fields in enumerate(reader, 2):
            if line > MAX_ROWS + 1:
                raise ValidationError(
                    _("Include at most %(max_rows)s rows after the header.")
                    % {"max_rows": MAX_ROWS}
                )
            if reader.line_num != line or len(fields) != 3:
                raise ValidationError(
                    _("Line %(line)s needs three fields on a single line.") % {"line": line}
                )
            transfer, release, status = fields
            if transfer != batch:
                raise ValidationError(
                    _("Line %(line)s must name the selected transfer %(batch)s.")
                    % {"line": line, "batch": batch}
                )
            if not re.fullmatch("[1-9][0-9]{0,18}", release):
                raise ValidationError(_("Check the release ID on line %(line)s.") % {"line": line})
            if status not in (State.ACCEPTED, State.REJECTED):
                # Translators: Keep the CSV values accepted and rejected literal.
                raise ValidationError(
                    _("Use accepted or rejected on line %(line)s.") % {"line": line}
                )
            accepted, rejected = groups.setdefault(release, ([], []))
            (accepted if status == State.ACCEPTED else rejected).append(line)
    except csv.Error:
        raise ValidationError(
            _("Check the CSV formatting near line %(line)s.") % {"line": reader.line_num}
        ) from None
    if not groups:
        raise ValidationError(_("Add at least one row after the header."))
    return groups, reader.line_num - 1


@sensitive_variables()
def compare(content, batch, frozen_rows):
    groups, lines = _read(content, batch)
    expected = dict(frozen_rows)
    findings = []
    for release, (accepted, rejected) in groups.items():
        row_id = expected.pop(release, None)
        if row_id is None:
            kind = FindingKind.UNKNOWN
        elif len(accepted) + len(rejected) > 1:
            kind = FindingKind.DUPLICATE
        elif rejected:
            kind = FindingKind.REJECTED
        else:
            continue
        findings.append(
            AcknowledgementFinding(
                row_id=row_id, kind=kind, accepted_lines=accepted, rejected_lines=rejected
            )
        )
    counts = Counter(item.kind for item in findings)
    summary = {
        "lines": lines,
        "accepted": len(groups) - len(findings),
        "rejected": counts[FindingKind.REJECTED],
        "duplicates": counts[FindingKind.DUPLICATE],
        "unknown": counts[FindingKind.UNKNOWN],
        "missing": len(expected),
    }
    findings.extend(
        AcknowledgementFinding(
            row_id=row_id, kind=FindingKind.MISSING, accepted_lines=[], rejected_lines=[]
        )
        for row_id in expected.values()
    )
    return summary, findings
