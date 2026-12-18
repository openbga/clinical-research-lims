"""INS1 is a local file agreement. A checked file either produces an immutable
rejection or a signed proposal. Only confirmation records first results.
"""

import csv
import re
from hashlib import sha256
from io import StringIO
from typing import NamedTuple

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from core.audit import record_event
from studies.locking import advance_activity, require_open
from studies.masking import require_file_access
from studies.permissions import lock_study_scope

from . import csv_entry
from .models import InstrumentAttempt, InstrumentLine, InstrumentStatus, Result
from .permissions import ENTRY_ROLES
from .services import FirstEntryErrors, _append, _first_entries, _normalized_rows

PROFILE = "INS1"
SOURCE = "SIM01"
COLUMNS = ("profile", "study", "source", "run", "attempt", *csv_entry.Row._fields)
HEADER = (",".join(COLUMNS) + "\r\n").encode("ascii")
SALT = "results.instrument.INS1.v2"
LAST_ATTEMPT = 9999
EXHAUSTED = gettext_lazy(
    "This run has reached attempt 9999. Keep the source files and receipts. "
    "Use a new run number for a corrected file."
)
STALE = gettext_lazy("A specimen changed after preview. Check the file and preview again.")


class File(NamedTuple):
    profile: str
    study_code: str
    source: str
    run: int
    attempt: int
    checksum: str


class Preview(NamedTuple):
    file: File
    rows: list[Result]
    token: str


class Receipt(NamedTuple):
    attempt: InstrumentAttempt
    created: bool


@sensitive_variables()
def _read_file(study, content):
    records = csv_entry.read_records(
        content,
        COLUMNS,
        _("Line %(line)s needs eleven fields, including a reason column."),
        strict_quotes=True,
    )
    header = records[0][:5]
    profile, code, source, run, attempt = header
    if (profile, code, source) != (PROFILE, study.code, SOURCE) or any(
        record[:5] != header for record in records
    ):
        raise ValidationError(
            _("Repeat INS1, the selected study code, SIM01, run and attempt on every line.")
        )
    if not re.fullmatch("[1-9][0-9]{0,8}", run) or not re.fullmatch("[1-9][0-9]{0,3}", attempt):
        raise ValidationError(
            _(
                "Use positive numbers without leading zeros. Use up to 9 digits for the run "
                "and 4 for the attempt."
            )
        )
    file = File(profile, code, source, int(run), int(attempt), sha256(content).hexdigest())
    return file, [csv_entry.Row(*record[5:]) for record in records]


def _lock(actor, study_id):
    study = lock_study_scope(actor, study_id, *ENTRY_ROLES)
    # Use the same whole-file scope as history, even on a retry or for an administrator.
    require_file_access(actor, study.pk)
    require_open(study.pk)
    return study


@sensitive_variables()
def _previous(study, file):
    """The study row serializes this decision with manual entry and every other run."""
    attempts = InstrumentAttempt.objects.filter(study=study, source=file.source, run=file.run)
    previous = attempts.filter(attempt=file.attempt).first()
    if previous:
        if previous.checksum != file.checksum:
            raise ValidationError(
                _("This attempt already has a different file. Check the original receipt.")
            )
        return Receipt(previous, False)
    last = attempts.order_by("-attempt").first()
    if last and last.status == InstrumentStatus.ACCEPTED:
        raise ValidationError(
            _("This run was accepted. Correct individual results from the Results page.")
        )
    if last and last.attempt == LAST_ATTEMPT:
        raise ValidationError(EXHAUSTED)
    expected = last.attempt + 1 if last else 1
    if file.attempt != expected:
        raise ValidationError(
            _("Use attempt %(number)s for this run and include every row.") % {"number": expected}
        )
    return None


@sensitive_variables()
def _record(actor, study, file, line_count, *, errors=None, entries=None):
    advance_activity(study.pk)
    attempt = InstrumentAttempt.objects.create(
        study=study,
        actor=actor,
        profile=file.profile,
        source=file.source,
        run=file.run,
        attempt=file.attempt,
        checksum=file.checksum,
        line_count=line_count,
        status=InstrumentStatus.REJECTED if errors else InstrumentStatus.ACCEPTED,
    )
    lines = []
    if errors:
        for line in range(2, line_count + 2):
            lines.append(
                InstrumentLine(
                    attempt=attempt,
                    line=line,
                    status=InstrumentStatus.REJECTED
                    if line in errors
                    else InstrumentStatus.WITHHELD,
                    reason_code=errors.get(line, ""),
                )
            )
    else:
        for line, entry in enumerate(entries, 2):
            result = _append(actor, entry, instrument=attempt, line=line)
            lines.append(
                InstrumentLine(
                    attempt=attempt, line=line, status=InstrumentStatus.ACCEPTED, result=result
                )
            )
    InstrumentLine.objects.bulk_create(lines)
    record_event(
        actor=actor,
        action="instrument.recorded",
        obj=attempt,
        after={"status": attempt.status, "lines": line_count},
    )
    return Receipt(attempt, True)


@sensitive_variables()
@transaction.atomic
def check_file(*, actor, study_id, content) -> Preview | Receipt:
    """Only errors in first-entry data consume an attempt. No upload is archived here."""
    actor = hold_actor(actor)
    study = _lock(actor, study_id)
    file, rows = _read_file(study, content)
    prior = _previous(study, file)
    if prior:
        return prior
    try:
        entries, targets = _first_entries(actor, study.pk, rows, lock=True)
    except FirstEntryErrors as exc:
        return _record(actor, study, file, len(rows), errors=exc.codes_by_line)
    token = signing.dumps(
        [actor.pk, study.pk, file, _normalized_rows(rows, entries), targets], salt=SALT
    )
    return Preview(file, entries, token)


@sensitive_variables()
def _read_preview(actor, token):
    if not isinstance(token, str) or len(token) > csv_entry.MAX_TOKEN:
        raise ValidationError(csv_entry.EXPIRED)
    try:
        user_id, study_id, header, rows, targets = signing.loads(token, salt=SALT, max_age=15 * 60)
    except signing.BadSignature:
        raise ValidationError(csv_entry.EXPIRED) from None
    if actor is None or user_id != actor.pk:
        raise PermissionDenied
    return study_id, header, rows, targets


@sensitive_variables()
def preview_study_id(actor, token):
    """Only the signed study reference for reauthorizing a failed confirmation response."""
    return _read_preview(actor, token)[0]


@sensitive_variables()
@transaction.atomic
def confirm_file(*, actor, token) -> Receipt:
    """A stale preview never becomes a rejection. Replays resolve before eligibility."""
    actor = hold_actor(actor)
    study_id, header, rows, targets = _read_preview(actor, token)
    study = _lock(actor, study_id)
    file = File(*header)
    if (file.profile, file.study_code, file.source) != (PROFILE, study.code, SOURCE):
        raise ValidationError(csv_entry.EXPIRED)
    prior = _previous(study, file)
    if prior:
        return prior
    rows = [csv_entry.Row(*fields) for fields in rows]
    expected = [csv_entry.Target(*item) for item in targets]
    try:
        entries, current = _first_entries(actor, study.pk, rows, lock=True, expected=expected)
    except FirstEntryErrors:
        # The checked rows were valid. Never put individual row errors in a
        # confirmation redirect or issue a new receipt for a concurrent change.
        raise ValidationError(STALE) from None
    if current != expected:
        raise ValidationError(STALE)
    return _record(actor, study, file, len(rows), entries=entries)


@sensitive_variables()
def receipt_bytes(attempt, lines):
    """Stable wire values for an already authorized receipt, in physical line order."""
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("source", "run", "attempt", "sha256", "line", "status", "reason_code"))
    prefix = (attempt.source, attempt.run, attempt.attempt, attempt.checksum)
    for line in lines:
        writer.writerow((*prefix, line.line, line.status, line.reason_code))
    return output.getvalue().encode("ascii")
