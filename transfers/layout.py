"""A fixed set of transfer facts, customized column names and test codes per study.

The local result, unit and coded identifiers are copied literally. Changing an
export heading never changes the meaning or precision of the field underneath.
"""

import csv
import io
import re
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator

from studies.models import validate_code
from studies.validators import validate_export_text

# Machine name, operator label. The order is part of the saved specification.
FIELDS = {
    "study": "Study code",
    "protocol": "Protocol version",
    "site": "Site code",
    "participant": "Participant code",
    "visit": "Visit",
    "timepoint": "Time point",
    "collected_at": "Collected at (UTC)",
    "specimen": "Specimen barcode",
    "material": "Specimen type",
    "test": "Sponsor test code",
    "result": "Original result",
    "unit": "Original unit",
    "release": "Release ID",
    "revision": "Result revision",
    "released_at": "Released at (UTC)",
    "change": "Delivery type",
    "prior_batch": "Previous transfer",
    "prior_release": "Previous release ID",
    "prior_revision": "Previous result revision",
}
DEFAULT_HEADERS = {key: key.upper() for key in FIELDS}
validate_header = RegexValidator(
    r"\A[A-Za-z][A-Za-z0-9_]{0,39}\Z",
    "Start with a letter. Use up to 40 English letters, digits or underscores.",
)


def validate_mapping(headers, test_codes, *, required_codes):
    if set(headers) != FIELDS.keys():
        raise ValidationError("Enter a column heading for each field.")
    if set(test_codes) != set(required_codes):
        raise ValidationError("The published tests changed. Reload and check the test codes.")
    if not test_codes:
        raise ValidationError("Publish a protocol with tests first.")
    for value in headers.values():
        validate_header(value)
    for value in test_codes.values():
        if len(value) > 40:
            raise ValidationError("Use up to 40 characters per sponsor test code.")
        validate_code(value)
    for entries, name in ((headers, "heading"), (test_codes, "sponsor test code")):
        if len({value.casefold() for value in entries.values()}) != len(entries):
            raise ValidationError(f"Use a different {name} for each field or test.")


def _validate_cell(key, value, ordinal):
    # Avoid silently rewriting sponsor data. Check normalization and leading
    # whitespace too. Only a signed decimal in the numeric field may start with '-'.
    if key == "result" and re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value):
        return
    try:
        validate_export_text(value)
    except ValidationError as error:
        raise ValidationError(
            f"Row {ordinal}: {FIELDS[key]} cannot be exported safely as CSV. "
            "Check the source for control characters or a leading formula sign."
        ) from error


def csv_bytes(spec, rows):
    """Reproduce a frozen file without consulting a source record or a newer mapping."""
    output = io.StringIO(newline="")
    writer = csv.writer(output, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(heading for _, heading in spec.columns)
    for row in rows:
        for key, value in row.cells.items():
            _validate_cell(key, value, row.ordinal)
        writer.writerow(row.cells[key] for key, _ in spec.columns)
    return output.getvalue().encode("utf-8")


def checksum(content):
    return sha256(content).hexdigest()
