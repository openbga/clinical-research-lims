"""Transport for first observations only. The signed preview lasts for one confirmation.

The preview form carries only what its page displays plus record references. Signing protects
integrity, not secrecy. No upload, filename or draft is retained in the session or database.
"""

import csv
import re
from io import StringIO
from typing import NamedTuple

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_variables

MAX_ROWS = 100
MAX_BYTES = 128 * 1024
# Allow for JSON string escaping and base64 encoding of a full-size upload.
MAX_TOKEN = 10 * MAX_BYTES
SALT = "results.csv-entry.v4"
EXPIRED = gettext_lazy("This preview is invalid or expired. Choose the file and preview it again.")


class Row(NamedTuple):
    barcode: str
    test_code: str
    unit: str
    value: str
    qc: str
    reason: str


class Target(NamedTuple):
    pk: int
    revision: int
    visit_id: int
    requirement_id: int
    request_id: int
    disposition_sequence: int
    protection_id: int
    grant_id: int
    role_ids: list[int]
    member_revision: int
    deactivation_id: int
    range_id: int | None
    range_date: str
    alert_limit_id: int | None


HEADER = (",".join(Row._fields) + "\r\n").encode("utf-8")

# csv.reader(strict=True) still treats a quote inside an unquoted field as
# ordinary text. The instrument agreement only permits doubled quotes inside
# a quoted field. The original six-column importer keeps its CSV dialect.
_FIELD = r'(?:"(?:[^"\r\n]++|"")*+"|[^,"\r\n]*+)'
_RECORD = re.compile(rf"{_FIELD}(?:,{_FIELD})*+")


@sensitive_variables()
def _physical_records(stream):
    for line, record in enumerate(stream, 1):
        if not _RECORD.fullmatch(record.rstrip("\r\n")):
            raise ValidationError(_("Check the CSV formatting at line %(line)s.") % {"line": line})
        yield record


@sensitive_variables()
def read_records(content, columns, width_error, *, strict_quotes=False):
    if not isinstance(content, bytes) or len(content) > MAX_BYTES:
        raise ValidationError(_("Choose a CSV file no larger than 128 KiB."))
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError(_("Save the CSV file as UTF-8 and try again.")) from None
    stream = StringIO(text, newline="")
    reader = csv.reader(_physical_records(stream) if strict_quotes else stream, strict=True)
    rows = []
    try:
        if next(reader, []) != list(columns):
            raise ValidationError(_("Use the column names and order from the CSV template."))
        for line, fields in enumerate(reader, 2):
            if line > MAX_ROWS + 1:
                raise ValidationError(_("Include at most 100 result rows per file."))
            if len(fields) != len(columns):
                raise ValidationError(width_error % {"line": line})
            if reader.line_num != line or any("\x00" in field for field in fields):
                raise ValidationError(
                    _("Line %(line)s contains a line break or a null character.") % {"line": line}
                )
            rows.append(fields)
    except csv.Error:
        raise ValidationError(
            _("Check the CSV formatting at line %(line)s.") % {"line": len(rows) + 2}
        ) from None
    if not rows:
        raise ValidationError(_("Add at least one row after the header."))
    return rows


@sensitive_variables()
def read_rows(content):
    records = read_records(
        content,
        Row._fields,
        _("Line %(line)s needs six fields, including a reason column."),
    )
    return [Row(*fields) for fields in records]


@sensitive_variables()
def sign(actor, study_id, rows, targets):
    return signing.dumps([actor.pk, study_id, rows, targets], salt=SALT)


@sensitive_variables()
def read_preview(actor, token):
    if not isinstance(token, str) or len(token) > MAX_TOKEN:
        raise ValidationError(EXPIRED)
    try:
        user_id, study_id, rows, targets = signing.loads(token, salt=SALT, max_age=15 * 60)
    except signing.BadSignature:
        raise ValidationError(EXPIRED) from None
    if actor is None or actor.pk != user_id:
        raise PermissionDenied
    return study_id, [Row(*fields) for fields in rows], [Target(*item) for item in targets]
