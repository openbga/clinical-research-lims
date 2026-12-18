"""A fixed set of transfer facts, customized column names and test codes per study.

The local result, unit and coded identifiers are copied literally. Changing an
export heading never changes the meaning or precision of the field underneath.
"""

import csv
import io
import re
from hashlib import sha256

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import RegexValidator
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_variables

from studies.models import validate_code
from studies.validators import validate_export_text

# Machine name, operator label. The order is part of the saved specification.
REQUIRED_FIELDS = {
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
RANGE_FIELDS = {
    "range_lower": gettext_lazy("Range lower limit"),
    "range_upper": gettext_lazy("Range upper limit"),
    "range_indicator": gettext_lazy("Range indicator"),
}
OPTIONAL_FIELDS = RANGE_FIELDS | {
    "specimen_condition": gettext_lazy("Specimen condition"),
    "repeat_count": gettext_lazy("Repeat count"),
}
FIELDS = REQUIRED_FIELDS | OPTIONAL_FIELDS
DEFAULT_HEADERS = {key: key.upper() for key in REQUIRED_FIELDS}
EDC_PROFILE = "EDC1"
EDC_MAX_BYTES = 1024 * 1024
validate_header = RegexValidator(
    r"\A[A-Za-z][A-Za-z0-9_]{0,39}\Z",
    gettext_lazy("Start with a letter. Use up to 40 English letters, digits or underscores."),
)


def column_keys(headers):
    """Keep the original layout unless the sponsor opts into extra columns."""
    return [*REQUIRED_FIELDS, *(key for key in OPTIONAL_FIELDS if key in headers)]


def validate_mapping(headers, test_codes, *, required_codes):
    if set(headers) != set(column_keys(headers)):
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
    # whitespace too. Only a signed decimal in a numeric field may start with '-'.
    if key in ("result", "range_lower", "range_upper") and re.fullmatch(
        r"-?[0-9]+(?:\.[0-9]+)?", value
    ):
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


class FrozenFileMismatch(PermissionDenied):
    """Refuse distribution of a file without preventing authorized history reads."""


@sensitive_variables()
def verified_csv(transfer, rows):
    """Refuse to distribute or reconcile bytes different from the frozen file."""
    try:
        content = csv_bytes(transfer.specification, rows)
    except ValidationError as exc:
        raise FrozenFileMismatch(exc.messages[0]) from None
    if checksum(content) != transfer.checksum:
        raise FrozenFileMismatch(_("The file checksum does not match the frozen transfer."))
    return content


@sensitive_variables()
def edc_bytes(transfer, rows):
    """The EDC1 envelope and its CSV are one checksum-bound file."""
    content = verified_csv(transfer, rows)
    if not 1 <= len(rows) <= 100:
        raise ValidationError(_("An EDC package needs 1 to 100 frozen rows."))
    header = (
        f"{EDC_PROFILE},{transfer},{transfer.specification.version},{len(rows)},{transfer.checksum}\r\n"
    ).encode("ascii")
    if len(header) + len(content) > EDC_MAX_BYTES:
        raise ValidationError(_("The EDC package exceeds 1 MiB."))
    return header + content
