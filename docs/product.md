# Product scope

OpenBGA Clinical Research LIMS is a laboratory information management system for
research studies. One deployment serves one laboratory and its client organizations.
The laboratory works from a sponsor's study schedule. The investigator site knows whom
a code refers to and keeps that key outside the LIMS.

## Who uses it

| Team | Question the team can answer |
| --- | --- |
| A central laboratory serving several sponsors | Which visits have missing containers or open discrepancies, and who is following up? |
| A hospital or university research core | Which protocol version and time point apply to this participant's specimen? |
| A contract research organization with its own laboratory | Which revision went to the sponsor, which file carried it, and what did the sponsor accept? |
| An investigator site working with the laboratory | What is expected for this visit, what did our site send and which questions can we answer? |

## What one record means

A **study** has a sponsor, assigned staff and investigator sites. The study manager publishes
a protocol version with visit plans. Each plan has a relative day, a time point if needed,
a calendar window and one or more expected containers. A container can group several
test requirements with the same transport and storage condition. Each requirement specifies one test and its result format, with a unit
for a numeric result or allowed values for a coded result. Day 1 is the participant's
reference day. The preceding day is day −1.

A **visit** ties a coded participant to a plan. It retains the original plan after an
amendment. Assigned study managers, supervisors and accessioning staff can mark it missed
or cancelled with a reason before any specimen activity. The window must have opened to
mark a visit missed. The site declares a single manifest for that visit. Distinct time
points use separate visits, even if a courier reference covers more than one.

A **specimen** can be expected and sent, expected and absent, or an unexpected arrival.
The original declaration survives receipt. Staff can record custody and child containers.
A discrepancy can have a staff owner, a site response and a documented laboratory decision.
Unknown collection time stays unknown. A known collection outside the visit's calendar
window requires review. The comparison uses the laboratory's configured time zone. Staff
must explicitly accept or reject an item received on timing hold. A rejected item cannot
enter the results worklist. At dispatch, each expected container has one manifest
line. Its barcode, when supplied, and custody history are shared by all its tests.

The laboratory can track an accepted container or aliquot in a **storage unit** or a
specific position in one of its boxes. Moving a container into a unit with a different
condition from the protocol requires a reason. The [study inventory](workflows.md#find-a-retained-specimen)
shows the containers currently in storage. A study can record retention terms and
[disposition instructions](workflows.md#record-specimen-disposition). A site can
notify the laboratory of withdrawal by participant code and date. The site keeps
the consent record.

A **test request** is the work for one published test on an expected container. Eligible
requests have independent entry, review and release histories. An authorized independent
reviewer can close an eligible request without a result and reopen it later. Both
decisions require a reason.
See [Group tests on one container](workflows.md#group-tests-on-one-container).

A **result** is an exact decimal, a short qualitative observation or one code from the
requirement's allowed list. The format and list come from the visit's published protocol.
All three formats use the same quality decision and independent release. A correction
leaves the previous revision available for traceability and pauses new exports for that
test request until the replacement is released. A [repeat](workflows.md#repeat-a-test) keeps
every measurement and the independent reviewer’s reason for selecting the reported value. An instrument file can bring in first
observations and record an attributed receipt with the attempt's line dispositions.

A laboratory can opt in to **result masking** by protecting selected published local test
codes in a study. Authorized managers grant access to named accounts for all protected tests
in that study. Current study scope and action roles still apply. Staff who already have access
to **Results** for the study can still see the test and its status. See the
[result masking workflow](workflows.md#mask-selected-study-results).

A **transfer** freezes the file and its mapping to the sponsor's column names and test
codes. Mappings apply across protocol versions. If two versions require different sponsor
codes at the same time, assign distinct local test codes in the amendment. Laboratory staff
send the downloaded file through an agreed external channel. They can upload a row
acknowledgement for comparison with the delivered releases and document follow-up on
missing, duplicate, unknown or rejected rows. Staff record the sponsor's decision for
the whole batch separately. The dashboard flags delivered results that differ from the
current release. A correction or reissue links to the earlier delivery of the same
test request. One barcode can appear on several rows with distinct mapped test codes.

A **study lock** makes the laboratory study records read-only under their existing access
rules. Storage movements, access restrictions, withdrawal notices and disposition remain available. Closeout checks
that visit and specimen work is settled, each eligible test request is released or closed
without a result, transfers and acknowledgement reviews are complete,
and the sponsor has accepted each current release. Decisions record who locked or
reopened the study and why. See the [closeout workflow](workflows.md#close-a-study).

## Boundaries of this release

- Use coded study data only. Do not enter participant names or identifying details in
  free text, barcodes or files. Keep treatment allocation outside the system. Access is by
  role, study and site, with named grants for protected study results. Masking protects
  values and result explanations inside the application. Trial blinding and unblinding
  remain the responsibility of the study team outside the application.
- Study operations such as consent, randomization, enrollment decisions and adverse event
  reporting stay in the study's other systems.
- The laboratory can [track kit materials and lots](workflows.md#check-kit-materials) and
  [define kits for published visits](workflows.md#define-a-visit-kit). Staff can
  [assemble, label and check kits](workflows.md#assemble-and-check-kits) and
  [send them to sites](workflows.md#send-kits-to-study-sites). Sites confirm receipt in
  the portal. Receiving staff can [trace containers to kits](workflows.md#trace-a-container-to-its-kit).
  Sites can [check stock and request kits](workflows.md#check-site-stock-and-request-kits).
- Named recipients can [read released results](workflows.md#share-released-results-with-sites)
  for selected tests at their own study sites. Protected tests stay out of the portal.
  The portal records when recipients [mark corrections as seen](workflows.md#review-corrected-results-at-a-site).
  Investigator assessments stay outside the application.
- The application records laboratory decisions. It does not determine specimen suitability,
  calculate clinical interpretations, recommend treatment or issue diagnostic reports.
- A sponsor CSV can be mapped to a study agreement. Agree on the meaning of local result
  codes, repeated barcodes and separate absence reporting with the sponsor. Closure without
  a result is recorded in the laboratory's request history. Staff can try the
  [INS1 instrument and EDC1 sponsor file exchanges](exchanges.md) with synthetic data and
  the local receiver. Staff move the files and record the final batch
  decision themselves. Direct connections and regulatory submission datasets are outside
  this release.
- Maintainers can run an [offline sponsor mapping example](exchanges.md#run-the-offline-sponsor-mapping-example)
  on bundled invented records. It checks one synthetic batch against an invented guide.
  A production submission export and sponsor intake are outside its scope.
- Study closeout applies to the laboratory records in this application. The sponsor's trial
  approval and final analysis stay in the study's other systems.
- A deployment needs its own risk assessment, operating procedures, validation and
  access review. Review [safeguards](safeguards.md) before evaluating a real study.

## Design sources

CDISC distinguishes scheduled visits and time points from actual event timing. That
distinction is why the study plan and the optional collection timestamp are separate
facts in a manifest. See [CDISC's guide to timing in SDTM](https://www.cdisc.org/kb/articles/when-did-happen-brief-guide-representing-timing-sdtm).

The lab results domain in [CDISC SDTMIG v3.3, LB](https://www.cdisc.org/standards/foundational/sdtmig/sdtmig-v3-3/html)
informed the participant, visit, time point and test context in each transfer row. The
current file is a sponsor-defined CSV. No CDISC terminology or conformance claim is included.

The distinction between the test and its quantitative, textual or coded value informed
how the published requirement governs each observation. See [HL7 FHIR R5 Observation](https://hl7.org/fhir/R5/observation.html).

Traceable exchange and discrepancy follow-up informed the separation of preparation,
handoff, acknowledgement comparison and the sponsor's final response. The sponsor and
laboratory decide what evidence and checks their study needs. See [ICH E6(R3), Annex 1 §4.2.5, EMA Step 5 edition](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=45) and [SCDM Laboratory Data Handling, pp. 6–7](https://scdm.org/wp-content/uploads/2024/07/Laboratory-Data-Handling.pdf#page=6).

[Try the workflows](workflows.md) · [Roadmap](roadmap.md)
