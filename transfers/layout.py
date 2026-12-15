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
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from studies.models import validate_code
from studies.validators import validate_export_text

# Machine name, operator label. The order is part of the saved specification.
FIELDS = {
    "study": gettext_lazy("Study code"),
    "protocol": gettext_lazy("Protocol version"),
    "site": gettext_lazy("Site code"),
    "participant": gettext_lazy("Participant code"),
    "visit": gettext_lazy("Visit"),
    "timepoint": gettext_lazy("Time point"),
    "collected_at": gettext_lazy("Collected at (UTC)"),
    "specimen": gettext_lazy("Specimen barcode"),
    "material": gettext_lazy("Specimen type"),
    "test": gettext_lazy("Sponsor test code"),
    "result": gettext_lazy("Original result"),
    "unit": gettext_lazy("Original unit"),
    "release": gettext_lazy("Release ID"),
    "revision": gettext_lazy("Result revision"),
    "released_at": gettext_lazy("Released at (UTC)"),
    "change": gettext_lazy("Delivery type"),
    "prior_batch": gettext_lazy("Previous transfer"),
    "prior_release": gettext_lazy("Previous release ID"),
    "prior_revision": gettext_lazy("Previous result revision"),
}
DEFAULT_HEADERS = {key: key.upper() for key in FIELDS}
validate_header = RegexValidator(
    r"\A[A-Za-z][A-Za-z0-9_]{0,39}\Z",
    gettext_lazy("Start with a letter. Use up to 40 English letters, digits or underscores."),
)


def validate_mapping(headers, test_codes, *, required_codes):
    if set(headers) != FIELDS.keys():
        raise ValidationError(_("Enter a column heading for each field."))
    if set(test_codes) != set(required_codes):
        raise ValidationError(_("The published tests changed. Reload and check the test codes."))
    if not test_codes:
        raise ValidationError(_("Publish a protocol with tests first."))
    for value in headers.values():
        validate_header(value)
    for value in test_codes.values():
        if len(value) > 40:
            raise ValidationError(_("Use up to 40 characters per sponsor test code."))
        validate_code(value)
    for entries, error in (
        (headers, _("Use a different heading for each field or test.")),
        (test_codes, _("Use a different sponsor test code for each field or test.")),
    ):
        if len({value.casefold() for value in entries.values()}) != len(entries):
            raise ValidationError(error)


def _validate_cell(key, value, ordinal):
    # Avoid silently rewriting sponsor data. Check normalization and leading
    # whitespace too. Only a signed decimal in the numeric field may start with '-'.
    if key == "result" and re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value):
        return
    try:
        validate_export_text(value)
    except ValidationError as error:
        raise ValidationError(
            _(
                "Row %(ordinal)s: %(field)s cannot be exported safely as CSV. "
                "Check the source for control characters or a leading formula sign."
            )
            % {"ordinal": ordinal, "field": FIELDS[key]}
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
