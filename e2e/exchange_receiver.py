"""A local synthetic EDC1 receiver for the browser exchange journey."""

import csv
import re
from hashlib import sha256
from io import StringIO

SPONSOR_COLUMNS = (
    "STUDY",
    "PROTOCOL",
    "SITE",
    "PARTICIPANT",
    "VISIT",
    "TIMEPOINT",
    "COLLECTED_AT",
    "SPECIMEN",
    "MATERIAL",
    "EDC_TEST",
    "EDC_VALUE",
    "UNIT",
    "RELEASE",
    "REVISION",
    "RELEASED_AT",
    "CHANGE",
    "PRIOR_BATCH",
    "PRIOR_RELEASE",
    "PRIOR_REVISION",
)
RECEIPT_COLUMNS = ("profile", "transfer", "receipt", "package_sha256", "release", "status")


class SyntheticEdcReceiver:
    def __init__(self):
        self._deliveries = {}

    def receive(self, package, *, transfer, expected_rows, reject_release=None):
        """Validate the downloaded package against the receiver's independently specified rows."""
        if len(package) > 1024 * 1024:
            raise ValueError("EDC package exceeds 1 MiB.")
        envelope, separator, payload = package.partition(b"\r\n")
        parts = envelope.decode("ascii").split(",")
        if not separator or len(parts) != 5:
            raise ValueError("Invalid EDC envelope.")
        profile, batch, version, count, digest = parts
        if (profile, batch, version) != ("EDC1", transfer, "1"):
            raise ValueError("Unexpected EDC profile, transfer or specification version.")
        key = (profile, batch)
        if key in self._deliveries:
            delivered, receipt = self._deliveries[key]
            if package != delivered:
                raise ValueError("Different bytes for an existing EDC transfer.")
            return receipt

        if digest != sha256(payload).hexdigest():
            raise ValueError("EDC CSV checksum mismatch.")
        if not re.fullmatch("[1-9][0-9]{0,2}", count) or not 1 <= int(count) <= 100:
            raise ValueError("Invalid EDC row count.")
        reader = csv.DictReader(StringIO(payload.decode("utf-8"), newline=""), strict=True)
        if tuple(reader.fieldnames or ()) != SPONSOR_COLUMNS:
            raise ValueError("Unexpected sponsor columns.")
        rows = list(reader)
        if (
            len(rows) != int(count)
            or len(rows) != len(expected_rows)
            or reader.line_num != len(rows) + 1
        ):
            raise ValueError("EDC row count mismatch.")
        by_test = {(row["SPECIMEN"], row["EDC_TEST"]): row for row in rows}
        if len(by_test) != len(rows):
            raise ValueError("Duplicate barcode and sponsor test.")
        releases = {row["RELEASE"] for row in rows}
        if len(releases) != len(rows) or any(
            not re.fullmatch("[1-9][0-9]{0,18}", r or "") for r in releases
        ):
            raise ValueError("Invalid or duplicate EDC release ID.")
        if by_test != expected_rows:
            raise ValueError("Unexpected sponsor row mapping.")
        if reject_release is not None and reject_release not in releases:
            raise ValueError("A synthetic rejection must name an expected release.")

        output = StringIO(newline="")
        writer = csv.writer(output, lineterminator="\r\n")
        writer.writerow(RECEIPT_COLUMNS)
        number = len(self._deliveries) + 1
        package_digest = sha256(package).hexdigest()
        for row in rows:
            status = "rejected" if row["RELEASE"] == reject_release else "accepted"
            writer.writerow((profile, batch, number, package_digest, row["RELEASE"], status))
        receipt = output.getvalue().encode("utf-8")
        self._deliveries[key] = (package, receipt)
        return receipt
