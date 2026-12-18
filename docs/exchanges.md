# Instrument and EDC file exchanges

INS1 and EDC1 are file agreements for a synthetic study. INS1 brings first observations
from a simulated instrument into **Results**. EDC1 packages a frozen sponsor CSV for an
electronic data capture (EDC) test receiver. Staff move the files and record the handoff
and final sponsor response in **Sponsor transfers**.

## Access to study files

Once a study protects any test, all INS1 activity and sponsor transfer work for that study
require a current named result access grant as well as the usual action role and study
scope. This includes INS1 checks, retries and receipts for rejected attempts. It also
includes sponsor CSV and EDC1 preparation, archived downloads, handoff, responses and
acknowledgement comparisons. The grant applies to the whole file and its related
history. Authorized downloads keep the exact archived bytes.

Ordinary first-result CSV import in **Results** checks access row by row. It accepts a
file for unprotected tests in a protected study under the usual entry rules, including an
unprotected test on a shared barcode. The whole file is refused before value checking if a
row targets a test masked to the importer or gives an unknown test code for a barcode with
a test masked to that account.
See the [masking workflow](workflows.md#mask-selected-study-results).

## Upload conventions

| Rule | INS1 input | EDC1 reply |
| --- | --- | --- |
| File | UTF-8 CSV, up to 128 KiB, optional initial byte order mark | Same |
| Data lines | 1–100 | 1–500 |
| CSV syntax | Commas, double quotes to enclose fields, doubled quotes for a literal quote | Same |
| Record layout | Exact header and column order. One physical line per record. No blank lines or NUL characters. | Same |

Line 1 is the header. Use the wire values as written, including letter case, in every
interface language. SHA-256 digests are 64 lowercase hexadecimal characters. Hash the
exact bytes, including any byte order mark and line endings. A change to either changes
the digest even when all field values are identical.

## INS1 instrument input

Assigned analysts and laboratory supervisors can upload files in their open studies.
Administrators can act across studies. Each row must match an eligible container and
a test request awaiting first entry. Match the barcode and published test code and unit
exactly. As in ordinary first-result CSV, a barcode can appear once per published test.
A repeated barcode and test code pair fails the check. An existing result or closure
blocks first entry for that request.
Leave the unit empty for qualitative and coded results. Use a decimal point, preserve
trailing zeros and keep codes such as `007` as text. Use `pass` or `hold` for `qc` and
give a reason of up to 500 characters for a hold.
The normal [result format rules](workflows.md#enter-results-in-the-published-format) apply.

Repeat `INS1`, the selected study code, source `SIM01`, run and attempt on every data
line. Run is a positive integer of up to nine digits, and attempt is a positive integer
of up to four digits. Use ASCII digits without leading zeros. Start each run at attempt `1`.

The following file assumes the synthetic study `EXCHANGE-01` has two requests on
container `EX-101` awaiting their first results. The numeric test uses `AU` and the
coded test allows `007`. Line 2 deliberately gives the wrong unit.

```csv
profile,study,source,run,attempt,barcode,test_code,unit,value,qc,reason
INS1,EXCHANGE-01,SIM01,42,1,EX-101,MX1,ALT,6.250,pass,
INS1,EXCHANGE-01,SIM01,42,1,EX-101,MX3,,007,pass,
```

Open **Results**, then **Instrument files** and **Check instrument file**. Select the
study and CSV, then **Check file**. A malformed file or inconsistent study, source,
run or attempt creates no receipt. With a valid envelope, a failing result row saves a
receipt for a rejected attempt and records zero observations. In this example line 2
is `rejected` with `protocol` and line 3 is `withheld`.

| Receipt outcome | Meaning | Next action |
| --- | --- | --- |
| `rejected` | The line repeats a barcode and test code pair (`duplicate`), lacks an eligible request for first entry (`unavailable`), mismatches the test or unit (`protocol`), or fails the `value`, `qc` or `reason` check. | After a saved rejection, correct the file and submit all rows with the next attempt number. Here, change `ALT` to `AU` and use attempt `2` on both lines. |
| `withheld` | The line passed, but another line failed. | Include this line in the corrected file. |
| `accepted` | The confirmed first observation was recorded, including any QC hold. | Use the usual results workflow to resolve holds, obtain independent release and record any later correction with a reason. |

Receipts display **Repeated barcode** for the `duplicate` reason. Earlier versions
could reject a repeated barcode even when the test codes differed. Check the date and
original upload before interpreting a saved rejection.

A clean check opens a preview for 15 minutes. Choose **Confirm import** to record the
whole file. Confirmation checks each request again. If the preview expires or eligibility
changes before confirmation, no attempt is consumed. Check the file again using the same
attempt number. See [deployment guidance](operations.md#deploying-multi-test-containers)
for CSV and INS1 previews left open during the multi-test upgrade.

**Download receipt** returns `source,run,attempt,sha256,line,status,reason_code`. Only
rejected lines have a reason code. The retry key is the study, source, run and attempt.
Resubmit the exact attempt `1` bytes to find its original rejection, even after attempt
`2` succeeds. Changed bytes with the same key conflict. A confirmed run cannot take a
new attempt. If the response to a confirmation is lost, upload the original file again
to retrieve its outcome without entering the observations twice.

Verify every row of the replacement against the archived input. The application has no
original values for rejected or withheld lines. If attempt `9999` is rejected, retain
the source evidence and use a fresh run number at attempt `1` with all corrected and
withheld rows.

## Sponsor rows for shared barcodes

The sponsor CSV and the CSV inside EDC1 carry one row per included release. A barcode
can appear on several rows with distinct mapped test codes, including across deliveries.
Use the study and site context in the agreed mapping. Within a batch, distinguish
observations by the barcode and mapped test code, with a distinct release ID for each row.
Use that release ID and the delivered transfer for acknowledgement and EDC replies.

The first handoff for a request is `NEW`. When a batch is rejected, sending the same
release again is `REISSUE`. Sending a later release is `CORRECTION` if that request
has a prior handoff. Use the previous transfer and release ID carried in the row to
match the earlier delivery, even when the sponsor test mapping has changed. The
default columns are `PRIOR_BATCH` and `PRIOR_RELEASE`. A pending correction or repeat
affects only its test request and blocks any unsent preparation containing the earlier release.
A void preparation creates no delivery history.

Closure without a result stays in the laboratory's request history. It produces no
observation or sponsor row. Agree with the sponsor on repeated barcodes, use of the
prior release references for replacements, and a separate way to report absence.

After a repeat, the sponsor receives only the observation the reviewer chose. The
release ID, revision and release time identify the decision even when the reviewer
chose an earlier observation. Repeat reasons and the reviewer’s justification stay
in the laboratory’s history. A heading for **Repeat count** adds the number of
additional observations at release. A test with no repeats has `0`. A correction
of an observation leaves this count unchanged.

A specification can add any of three range columns by giving each a heading.
Lower and upper limits use the reported observation’s original decimal precision and unit.
An absent limit is empty. The indicator is `low`, `within` (limits included), `high`
or `none` for a numeric result without a recorded range, including earlier revisions.
All three cells are empty for qualitative and coded results. A later range correction
leaves released rows and previously prepared files unchanged.

A heading for **Specimen condition** adds the latest recorded condition codes at
preparation, repeated for each included test on that container. The codes appear in
this order in one quoted cell, separated by commas without spaces, for example
`"haemolysed,label_damaged"`. The available codes are `haemolysed`, `lipaemic`,
`icteric`, `clotted`, `leaked`, `insufficient_volume`, `label_damaged` and `other`.
An empty cell means no codes were recorded. The file excludes the temperature state,
logger reference and notes.

A change to these codes blocks an unsent preparation that includes them. Void it
and check a fresh preview. For an earlier delivery, the archive keeps the original
codes. Check **Affected deliveries** and agree on follow-up with the sponsor.
A condition correction alone does not create a new release or reissue.

## EDC1 package and reply

Assigned data managers and laboratory supervisors can prepare batches in their open studies.
Administrators can act across studies. Prepare independently released results under the
study's sponsor mapping. Open the batch in **Sponsor transfers** and select **Download EDC package**.
After sending the package through the agreed channel, choose **Record handoff**. The handoff
applies to the whole transfer. Enter a reference that points to external delivery evidence
identifying the exact file sent, its format and its SHA-256 digest. To simulate delivery manually,
keep the file local and use an invented reference linked to a synthetic record of those details.

After handoff, **Download archive CSV** and **Download archived EDC package** can reproduce
both formats from the same frozen transfer when they pass their respective checks. This
includes an EDC package for a historical delivery made as CSV. Archive downloads
reproduce verified bytes. Consult the external delivery evidence to establish which
file was sent. Obsolete, unsent preparations require a new preparation. A void batch
cannot be sent.

The `.edc` file is at most 1 MiB and contains 1–100 frozen result rows. Its first line
is ASCII, with five comma-separated fields and a CRLF line ending. The exact frozen
UTF-8 sponsor CSV, including its header, starts immediately afterward.

```text
EDC1,<transfer>,<spec_version>,<row_count>,<csv_sha256>
```

Use the transfer identifier as displayed, for example `TR-000042`. The specification
version and row count are unpadded integers. The row count excludes the CSV header.
The first line's `csv_sha256` covers just the CSV. The reply's `package_sha256` covers
the entire `.edc` file, including the first line and its CRLF.

Under **Compare EDC receipt**, upload a CSV with this exact layout. For a manual exercise,
replace `PACKAGE_SHA256` with **EDC package SHA-256** from the batch's **Transfer file** panel.
Use the actual transfer and frozen release IDs from your synthetic batch. `RELEASE` is
the default heading for release IDs in the frozen CSV. The reply header stays fixed across
mappings.

```csv
profile,transfer,receipt,package_sha256,release,status
EDC1,TR-000042,1,PACKAGE_SHA256,821,accepted
EDC1,TR-000042,1,PACKAGE_SHA256,822,rejected
```

Repeat the profile, transfer, receipt number and package digest on every row. Use a
positive receipt number of up to nine digits and positive release IDs of up to 19 digits,
with ASCII digits and no leading zeros. Give one lowercase `accepted` or `rejected` per
frozen release. A malformed reply or a package mismatch produces no comparison.

| Situation | Result and follow-up |
| --- | --- |
| The receiver's response was lost | Resend the exact package to the test receiver to recover its reply. If the upload response was lost, upload the exact reply CSV again. The saved comparison opens for the same transfer and receipt number. |
| Release `822` was rejected | The comparison records a finding. Missing, duplicate and unknown releases also produce findings. Agree how to resolve the discrepancy, then record its review. |
| The receiver needs to correct receipt `1` | Request a complete reply with a new receipt number, such as `2`. Changed bytes for receipt `1` conflict. Even if receipt `2` clears every row, review the earlier findings before study closeout. |
| The sponsor rejects the whole batch | Record the sponsor's decision and reason separately. Whole-batch rejection permits a reissue of unchanged releases. A released correction carries its own link to the earlier delivery. |

See [sponsor acknowledgement review](workflows.md#compare-a-sponsor-acknowledgement) for
follow-up and the separate final batch response. A locked study allows authorized
historical reads, including receipt and archive downloads. File checks, confirmations
and reply comparisons, including retries, require an open study.

## Run the synthetic browser test

The receiver runs inside the local browser test. It checks the first line, CSV digest,
row count and mapping. Repeating the same package returns the same receipt. Changing its
bytes under the same profile and transfer is refused. Follow the [browser test setup](../CONTRIBUTING.md#browser-journeys)
for local PostgreSQL, collected static files and Chromium. Then run the focused journey
from the repository root with an unused test database name.

```sh
TEST_DATABASE_NAME=test_exchange_local uv run --frozen --group e2e pytest -q -c e2e/pytest.ini e2e/test_exchange.py
```

## Archive and partner responsibilities

| Record | Where it is kept |
| --- | --- |
| Original instrument upload, EDC reply and source or delivery evidence | The laboratory and sponsor keep the exact bytes and evidence in the agreed protected archive. Archive originals before editing and use the application digests to match them to the receipts. |
| Instrument outcome | The application retains the attributed attempt, digest and line dispositions, with links to accepted results. Rejections keep line numbers and codes instead of uploaded values or explanations. |
| Outgoing archives and reply comparison | The application can reproduce the CSV and EDC package from the frozen transfer and mapping. Consult the evidence associated with the delivery reference for the transmitted file, format and digest. The application retains the reply's digest and receipt number, comparison findings and review history. |

Use coded study data. Keep identifying details, treatment assignments and the code key
out of files and free text. The EDC reply needs release IDs and statuses only, in addition
to the envelope fields. Protect the files and keep study information out of email, logs
and browser drafts. See [Safeguards](safeguards.md).

The local receiver exercises file handling and retries using synthetic data. For an
operational exchange, the laboratory and sponsor agree the identifiers, mapping, timing,
channel, custody, retention, recovery and responsibilities. They validate their intended
exchange on their own systems, including preservation of precision and codes, interruptions,
duplicates and reconciliation. Verify the sender through the agreed channel. The digest
checks byte identity.

## Run the offline sponsor mapping example

From a source checkout, maintainers can evaluate the invented guide `LAB-EXAMPLE` with
Python 3.14 (`python3` below). The command reads only the bundled v1 guide, terms,
mapping and manifest. It needs no application setup or database connection. The
optional JSON is for local review. Production exports and sponsor intake are outside
the exercise.

Run these commands from the repository root. The temporary parent directory lets
each run create a new output directory without overwriting earlier evidence.
Use a writable parent on a filesystem that supports hard links. If the command
reports `Cannot save evidence`, check the parent and try a fresh output directory.

```sh
example_dir=$(mktemp -d)
python3 tools/submission_evaluation.py --output-dir "$example_dir/report"
python3 tools/submission_evaluation.py --output-dir "$example_dir/export" --export
python3 tools/submission_evaluation.py --output-dir "$example_dir/replay" --export
cmp "$example_dir/report/evaluation.json" "$example_dir/export/evaluation.json"
cmp "$example_dir/export/evaluation.json" "$example_dir/replay/evaluation.json"
cmp "$example_dir/export/fixture-export.json" "$example_dir/replay/fixture-export.json"
shasum -a 256 "$example_dir/export/evaluation.json" "$example_dir/export/fixture-export.json"
```

The first run writes `evaluation.json` only. The other two also write
`fixture-export.json` when all required checks pass. Each `cmp` is silent when the
files match. A failed evaluation exits with status `1` and writes a report with
diagnostic codes and row ordinals where applicable. Usage and filesystem errors exit
with status `2`.

### Expected evidence

For batch `TR-000042`, expect `passed` to be true, with three checked rows, zero
failed rows and an empty diagnostic list. All three releases use one barcode. The
candidate preserves the original values and includes the mapped values. Collection
time is empty in this fixture. The guide excludes study day, converted values and
reasons for absent observations.

| Row | History | Original result | Mapped result |
| --- | --- | --- | --- |
| 1 | `REISSUE` after batch `TR-000041` was rejected | `-0.3400` in `AU` | `-0.3400` in `U-SIM-A` with the unit label mapped and the number unchanged |
| 2 | `CORRECTION` of release `102` | `007` | `C-SIM-X` |
| 3 | `NEW` | `Band  "Z", café` with two spaces after `Band` | The same Unicode text, including spacing and punctuation |

The report records the versions and SHA-256 digests of the inputs, the frozen CSV
digest and the candidate JSON digest. The input digests cover the parsed fixtures
serialized as UTF-8 JSON with sorted keys, two-space indentation and a final LF.
Compare the printed JSON digests with the values below. The `candidate_sha256`
in the report should match the digest of the exact `fixture-export.json` bytes.

| Evidence | Expected SHA-256 |
| --- | --- |
| Frozen CSV in the report | `c09df7033fc6817fb1c723b82b8aae0f238316f1748240285c3b0501d7e33d7c` |
| `evaluation.json` | `52021fec444879f308e4c0fa0c020f31826ec541e7f23a23f860f3f42e1d7099` |
| `fixture-export.json` | `1b1011fe232513bf90113d254057b2bb0257c30e6033305337cde2ef68865073` |

### Before a sponsor evaluation

In this example, each source participant stays at one site and maps to a distinct
synthetic subject ID. Each synthetic subject and visit pair maps back to one original
scheduled visit. Each barcode identifies one material at one original visit, and all
rows for a visit share one collection time or all leave it empty. Test codes and
units follow the original scheduled protocol. The evaluator checks the frozen rows
against the supplied release, protocol and earlier-row facts for internal
consistency. Complete delivery history and sender identity require separate
evidence. Matching digests show that the same bytes can be reproduced.

| Still to verify | What the laboratory and sponsor need |
| --- | --- |
| Sponsor requirements and rights | The exact guide and terminology versions, and permission to use and distribute the relevant guide material, terms and mappings |
| Meaning and coverage | Approved mappings for coded subjects, visits, tests, specimens, units and outcomes. Agree how to handle missing facts and absence, timing, precision, conversions, corrections and reissues. |
| Intake and reconciliation | Agreed synthetic reference cases with exact expected outputs and intake results, including missing, corrected and reissued observations and mixed outcomes on one barcode. Confirm delivery, access, reconciliation and retention responsibilities. |

Partner-specific suitability stays open until those checks are agreed and run. See the
[roadmap](roadmap.md#exploring).
