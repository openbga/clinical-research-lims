# OpenBGA Clinical Research LIMS roadmap

The first release follows a coded participant's visit from the study schedule to a sponsor file. The priorities below can change as study teams try the workflow.

## Built

- **Study setup.** Assign staff and investigator sites, publish a protocol schedule and amend it. Each scheduled visit keeps its original version, visit window and specimen requirements. Authorized laboratory staff can cancel a visit before specimen activity or mark it missed once its window opens.
- **Site portal.** A coordinator can see visits at authorized sites, declare what was sent and answer a laboratory query. A site grant can end on a specified day.
- **Receiving.** Check each expected container against the dispatch and what arrived. Flag collection times outside the window, record missing and unexpected items, assign discrepancies and keep a history of custody and child aliquots.
- **Multi-test containers.** Group requested tests on one expected container with a shared barcode and custody history. Review or close each test request separately. See [the multi-test workflow](workflows.md#group-tests-on-one-container).
- **Results.** Enter results individually or preview up to 100 first results for one study in a CSV. A different account reviews each release, including corrections. A QC hold or an open specimen discrepancy keeps a result out of the sponsor file.
- **Additional result formats.** Record exact decimals, short qualitative observations and codes from laboratory-defined lists. Each visit keeps its published result format. Sponsor CSVs preserve decimal precision and leading zeros in result codes.
- **Study-specific masking.** Protect results for selected local test codes and grant access to named staff. Staff who already have access to **Results** for the study can still see test status. See the [masking workflow](workflows.md#mask-selected-study-results).
- **Sponsor delivery.** Version the CSV headings and test code mapping. Prepare a file from released revisions and record the handoff and the sponsor's final batch response. Identify delivered results that differ from the current release. A supervisor can record a verified earlier handoff. A replacement file traces back to the earlier delivery.
- **Sponsor reconciliation.** Compare an incoming acknowledgement CSV with releases in the delivered batch. Follow up on missing, duplicate, unknown and rejected rows and record a review of the findings separately from the batch response.
- **Local file exchanges.** Check instrument results and retry rejected attempts. Package frozen sponsor files and compare EDC receipts. A local receiver exercises [the synthetic INS1 and EDC1 agreements](exchanges.md).
- **Offline sponsor mapping example.** Check one bundled synthetic batch against an invented guide and reproduce the report and optional JSON locally. See [the worked example](exchanges.md#run-the-offline-sponsor-mapping-example).
- **Study closeout.** Review unresolved visits, specimen discrepancies, results and sponsor transfers before locking a study. Record an approved reopening for corrections and check the study again before relocking. See the [closeout workflow](workflows.md#close-a-study).
- **Laboratory operations.** Manage accounts and client organizations, keep an attributed history and open page-specific help. Try the workflow with synthetic data in a daily-reset demo.
- **Multiple languages.** Choose English, Spanish, German or French at sign-in, in the staff workspace or in the site portal. See [interface languages](../README.md#interface-languages).

## Next

Take the items in order: Next first, then Later. Results with reference ranges, the condition of what arrived and where it is stored come first because a laboratory evaluating the product looks for them on its first visit. Repeat analysis and signed release follow because sponsors and inspectors ask how a reported value was chosen and who approved it. On 2026-12-18 the maintainers decided that investigator sites may see released results and that collection kits are in scope. Released results in the site portal, and how sites learn of corrections, come straight after signed release: investigators are expected to review central laboratory values promptly, and by then the portal can show the range, indicator and signature with each value. Study metrics and the access review give the study manager and the administrator the oversight a sponsor expects of a service provider. Kits follow, in the order their records depend on each other: collection materials and lots, then kit contents for a visit, then assembly with container codes and label sheets in Next. Sending kits to sites, tracing a received container to its kit, and site stock with resupply come first in Later, because tracing marks kits as used and stock counts them. Later items build on these.

Each item names the roles as the code does. An item is done when it runs in the public demo on seeded synthetic data, with page help in all four languages, interface translations, regression tests and a changelog entry. Keep the existing rules unless an item changes them: server-side role and study scope, the current site grant in the portal, a reason for each correction, audit events committed with the change, masking for protected tests, and read-only records once a study is locked. A large item can ship in the parts it names. Keep the item here with its remaining parts until the last part ships, then move a short summary to Built.

### Reference ranges on numeric results

Analysts and reviewers need to see whether a numeric result is inside the range that applies to it, and sponsors expect the range and an indicator beside each value in the transfer file.

- **Records:** a study manager or supervisor (`study_manager`, `supervisor`) records a range for a published numeric test in a study: local test code, unit (it must equal the unit in the requirement), lower limit, upper limit (either can be blank, not both), the first collection date it applies to, its source (laboratory or sponsor) and a reason. A new range for the same test starts a new version from its date. A version is never edited. An entry error is corrected by a replacement version with a reason, which keeps the one it replaces in history.
- **Pages:** the study page gains a **Reference ranges** list with the version history of each test. Result entry, the review page and the result detail show the range used and an indicator: Low, High, Within range or No range. The indicator is a comparison with the recorded limits, worked out in exact decimals. It is not a clinical judgement.
- **Rules:** a result uses the version in force on its collection date. Without a collection time it uses the receipt date, and the page says so. The range and indicator are stored with each submitted revision, so a later range does not change a released result. When a corrected range would have given a different indicator, the result list flags the affected releases for review. Qualitative and coded results have no range. For a protected test, the indicator follows the same masking as the value. Recording or replacing a range is an audit event.
- **Sponsor file:** three new transfer fields: range lower limit, range upper limit and range indicator. Make them optional in a specification, so earlier versions stay valid and continue to produce the same columns. A data manager or supervisor (`data_manager`, `supervisor`) adds them in a new specification version.
- **Basis:** [EMA reflection paper on laboratories analysing clinical trial samples (EMA/INS/GCP/532137/2010), §6.7](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=9) expects normal ranges for safety tests to be set before analysis. [CDISC SDTMIG v3.3, LB](https://www.cdisc.org/standards/foundational/sdtmig/sdtmig-v3-3/html) carries the range in original units and a reference range indicator for each result.
- **Depends on:** nothing unbuilt.
- **Leaves out:** ranges by sex or age band, because the application keeps no participant demographics ([Exploring](#exploring)); alert limits, which are a later item; and unit conversion and standard units. Sites see the range and indicator with each released result once [released results in the site portal](#released-results-in-the-site-portal) is built.
- **Done means:** in the demo, the seeded study has a range for one numeric test and seeded results below, inside and above it. Each shows its indicator on the result list and detail. A replacement range flags an affected release. A new specification version with the three fields produces a file with them, while a file prepared from the earlier version keeps its columns. An account without a masking grant sees no indicator for a protected test.
- **Size:** medium.

### Condition on arrival and required storage condition

Receiving staff record whether each container arrived in the condition the protocol requires, so the laboratory can show what it accepted and why, and the site learns of a problem quickly.

- **Records:** each published requirement gains a required transport and storage condition: Ambient, Refrigerated, Frozen or Deep frozen. A study manager or supervisor (`study_manager`, `supervisor`) sets it in a draft protocol, and an amendment changes it for new visits only. At receipt, staff with `client_services` or `supervisor` record the temperature state on arrival (as required, outside the requirement, or not known), an optional temperature logger reference, and any specimen condition from a fixed list: haemolysed, lipaemic, icteric, clotted, leaked, insufficient volume, label damaged or other with a note.
- **Rules:** a hold as unsuitable needs at least one condition or a temperature state outside the requirement. A container can be accepted with a noted condition. The condition and temperature state appear in the discrepancy question the site sees and stay on the specimen's history. A correction to a recorded condition needs a reason and keeps the original. Notes use codes only, as other receipt text does.
- **Pages:** receiving, the specimen detail and the visit reconciliation page show the required and recorded conditions. In the site portal, the visit page shows the receipt time and recorded condition of each container the site sent.
- **Sponsor file:** an optional specimen condition field, added as the range fields are.
- **Basis:** [WHO Good Clinical Laboratory Practice (2009), §11.1.2](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=18) asks for identity, source, arrival date and condition on arrival to be recorded. [EMA reflection paper, §6.9](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=10) asks laboratories to confirm transport temperatures, check integrity on arrival and report receipt times to the sponsor or investigator. CDISC SDTMIG v3.3 LB has a specimen condition variable.
- **Depends on:** nothing unbuilt.
- **Leaves out:** reading temperature loggers or courier systems, and any decision that a specimen is suitable, which stays with the laboratory.
- **Done means:** in the demo, a seeded frozen container is received as outside its required condition and held. The site sees the condition in its query and on the visit page. Another is accepted with "haemolysed" recorded, and a file prepared from a specification with the condition field shows it.
- **Size:** medium.

### Storage locations for retained specimens

Staff need to find a retained container and show where it was kept and under which condition from receipt until it leaves the laboratory.

- **Records:** a supervisor (`supervisor`) maintains storage units: a code, a name, its condition from the requirement list and optional boxes with a grid of rows and columns. Staff with `client_services` or `supervisor` place an accepted container or aliquot in a unit or a box position, move it and take it out for analysis or return it. Each placement or move is a custody event with the structured location. The existing custody location text is filled from it, so earlier history reads as before.
- **Rules:** a position holds one container. Placing a container in a unit whose condition differs from its requirement needs a reason. A unit or box can be retired only when empty. A specimen's current location is visible to anyone who can read the specimen. In a box grid, positions holding containers of studies outside the reader's scope show as occupied without the barcode. Storage events stay recordable after a study is locked, because containers remain in the freezer after closeout.
- **Pages:** a **Storage** page lists units and boxes with the number of occupied positions. A box page shows its grid. Barcode search on the specimen list shows the current location. A study inventory lists retained containers with their locations, and its CSV download is recorded as an access.
- **Basis:** [WHO GCLP, §11.2.2–11.2.3](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=18) expects records that reconstruct custody and allow storage to be evaluated later. [EMA reflection paper, §6.9](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=10) asks for storage under the protocol's conditions.
- **Depends on:** [Condition on arrival and required storage condition](#condition-on-arrival-and-required-storage-condition) for the condition list.
- **Leaves out:** temperature monitoring and alarms, which need devices ([Exploring](#exploring)); label printing; capacity planning beyond counts.
- **Done means:** in the demo, one freezer with two boxes is seeded. A received container is placed, moved to the second box, and its history shows both events. A container placed in a refrigerator asks for a reason. An analyst outside the study sees the position as occupied.
- **Size:** medium.

### Repeat analysis with a reported value

Analysts sometimes measure a specimen again. The laboratory must keep every measurement, give the reason for the repeat and show why the reported value was chosen.

- **Records:** an analyst or supervisor (`analyst`, `supervisor`) requests a repeat on a test request with a reason: quality control failure, instrument fault, outside the measuring range, specimen problem, sponsor request (with its reference) or other with a note. The repeat measurement is a new observation on the same request, numbered in order. A correction remains a new revision of one observation, as today.
- **States:** a request with an open repeat waits for the repeat result. A reviewer (`reviewer`, `supervisor`) who entered none of the observations then chooses the reported observation and gives a justification, which is recorded with the release.
- **Rules:** every observation, including unreported ones, stays visible with its author, time and reason. An open repeat pauses new exports for that request, as a pending correction does. The repeat count and the reasons are listed for the request, and closeout treats an open repeat as unresolved. Masking covers every observation of a protected test.
- **Sponsor file:** the reported value only, with an optional repeat count field.
- **Basis:** [EMA reflection paper, §6.11](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=11) allows repeats only under a documented policy and requires the reason and the choice of reported data to be documented. [WHO GCLP, §12.4.2–12.4.3](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=20) asks for repeat analysis rules. [ICH M10 (2022), §3.3.4 and §4.3.4](https://database.ich.org/sites/default/files/M10_Guideline_Step4_2022_0524.pdf) lists the initial value, reason, repeat values, accepted value and justification for each reanalysed sample.
- **Depends on:** nothing unbuilt.
- **Leaves out:** automatic repeat rules, reflex tests that add tests the protocol does not list, and incurred sample reanalysis statistics.
- **Done means:** in the demo, a seeded request has two observations with a quality control reason. The reviewer's choice and justification show on the request, the unreported value stays visible, and the sponsor file carries only the reported value. The analyst who entered a value cannot choose.
- **Size:** medium.

### Signed release of results

When a reviewer releases a result, the release becomes an electronic signature that shows who signed, when and what it means, and stays linked to the exact revision.

- **Records:** with the laboratory setting on, a reviewer (`reviewer`, `supervisor`) types their password again to release. Each release writes a sign-off through the existing `core.signoffs` module with the meaning Approved. It records the signed facts (study, participant code, visit, test, value, unit, revision and decision), the signer's name, username and roles, and the time.
- **Pages:** the result detail and request history show the signature: printed name, date and time with time zone, meaning, and whether the signed facts still match the record. When a page releases several results together, one password entry signs each result separately. When [released results in the site portal](#released-results-in-the-site-portal) is built, the portal shows the same name, time and meaning with each signed result.
- **Rules:** a wrong password signs nothing and the failed attempt is recorded. A sign-off is never changed or removed. A correction is released and signed again. The administrator turns the setting on or off with a reason, and the change is recorded. It is off in a new deployment and on in the demo. The safeguards page continues to say that the application does not claim a validated electronic signature.
- **Basis:** [21 CFR 11.50, 11.70 and 11.200(a)](https://www.ecfr.gov/current/title-21/chapter-I/subchapter-A/part-11) (the signature shows the name, time and meaning, is linked to its record and needs the password again in a new session); [EMA guideline on computerised systems and electronic data in clinical trials (EMA/INS/GCP/112288/2023), §4.8](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/guideline-computerised-systems-and-electronic-data-clinical-trials_en.pdf#page=15) (authentication, an unbreakable link to the record and a timestamp); [FDA, Electronic Systems, Electronic Records, and Electronic Signatures in Clinical Investigations: Questions and Answers (October 2024)](https://www.fda.gov/media/166215/download).
- **Depends on:** nothing unbuilt.
- **Leaves out:** signatures on study locks and sponsor handoffs (a later item), certificate-based signatures for open systems, and the letter a laboratory sends a regulator about its signatures.
- **Done means:** in the demo, the reviewer releases a seeded result by typing the password and the detail page shows the signature. A wrong password releases nothing. A corrected and re-released result shows two signatures, each tied to its own revision.
- **Size:** medium.

### Released results in the site portal

Investigators need prompt access to the central laboratory's values for their own participants, and a protocol can withhold tests that could unblind them. The laboratory decides, test by test, what each study shows to sites, and only named site accounts see it.

- **Records:** a study manager or supervisor (`study_manager`, `supervisor`) turns on **Show to sites** for a published local test code in a study, with a reason. Every test starts off. The same roles name the portal accounts at each study site that may see results for the study (result recipients), with a reason and an optional last day. Each change is an audit event.
- **Rules:** a site sees the current released revision of a visible test, and nothing else. It never sees an entered, held, returned or unreleased revision. When signing is on, a revision appears only once signed. Results are shown only for participants at the account's granted sites, and only while the account is a named recipient with a current grant and an active study site link. A protected test cannot be shown to sites. Protecting a test that is shown turns display off and records why. Turning a test off hides it at once. A closed request shows "No result reported" without the laboratory's reason. The portal shows values as recorded and makes no clinical judgement.
- **Portal:** a **Results** page lists released results for the account's visits, with filters for participant code, visit and release date. The visit page shows the results beside its containers. Each result shows its value, unit, release time and revision number. It also shows the reference range and indicator once ranges are built, the signer's name, time and meaning when the release was signed, and an alert mark once alert values are built. Opening the Results page, a visit with results or a result is an access record in the client capacity.
- **Staff pages:** the study page lists visible tests and recipients with their history, and the result detail says whether sites can see the result.
- **Basis:** [ICH E6(R3), §2.12.3](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=23) (investigators get timely access to central laboratory data, and the protocol can limit access to protect blinding) and [§3.16.1(k)](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=39) (data that may unblind is not shared); [EMA reflection paper, §6.13](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=12) (data sent to the investigator as agreed with the sponsor) and [§6.20](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=17) (data that may unblind goes only to an agreed contact); [WHO GCLP, §13.1.5](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=21) (results provided to the sponsor and investigator).
- **Depends on:** nothing unbuilt. The range, indicator and signature appear here once [reference ranges](#reference-ranges-on-numeric-results) and [signed release](#signed-release-of-results) are built.
- **Leaves out:** notice of corrections (the next item), a downloadable report (a later item), and any review or comment by the investigator in the portal ([Exploring](#exploring)).
- **Done means:** in the demo, one test of the seeded study is shown to sites and the site account is named as a recipient. That account sees the released results for its site only. A held result and a test that is not shown do not appear, and a protected test cannot be turned on. Opening a result writes an access record. Removing the recipient hides the page.
- **Size:** medium.

### Corrected results for sites

A site that has seen a result must learn when the laboratory corrects it, without study data travelling by email.

- **Records:** each recipient's acknowledgement that they have seen a correction: account, time and revision. An acknowledgement is never changed.
- **Portal:** a released correction of a result shown to the site marks the result **Corrected** with its date. It shows the earlier released value and revision beside the new one. While a correction is pending, the current value carries "Correction in progress" without the new value. The portal home lists corrections the account has not yet acknowledged, and **Mark as seen** records the acknowledgement.
- **Staff pages:** the study page lists corrections shown to sites and which recipients have not acknowledged them, so the laboratory can follow up by telephone.
- **Rules:** an optional email notice, off by default, says only that the account has corrected results to review and links to sign-in. It carries no study code, participant code, test or value. A correction of a test that is no longer shown is not displayed.
- **Basis:** [WHO GCLP, §13.3.1](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=22) (corrections issued as amendments that say what changed); [ICH E6(R3), §4.2.4](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=45) (corrections attributed and justified); [EMA reflection paper, §6.13](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=12) (data used for decisions about a participant kept so the basis can be checked).
- **Depends on:** [Released results in the site portal](#released-results-in-the-site-portal).
- **Leaves out:** telephone follow-up records, which use the alert notification record once that is built.
- **Done means:** in the demo, a seeded result shown to the site is corrected and re-released. The site account sees both values and an unacknowledged correction on the portal home. Marking it seen clears it from the list and from the staff list.
- **Size:** small.

### Study metrics by site

Study managers report to the sponsor how samples and results are flowing and which sites need follow-up.

- **Records:** nothing new is stored. The figures are counted from existing visits, specimens, discrepancies, results and transfers each time the page opens.
- **Pages:** a **Metrics** tab on the study page for study managers and supervisors (`study_manager`, `supervisor`) with study scope. For a chosen period, by site and in total: visits due, with a dispatch, missed or cancelled; containers received, missing, unexpected and held; discrepancies opened by kind and their median days to resolution, and open ones by age; median hours from collection to receipt, receipt to release and release to handoff; results returned, held, repeated and corrected. Each count opens the matching filtered list. The table downloads as a CSV and the download is recorded.
- **Rules:** counts only. No result value or indicator appears, so masking needs no exception. A period with nothing to count shows no median, not zero.
- **Basis:** [ICH E6(R3), Annex 1 §3.9.5](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=28) (sponsor oversight of service providers) and [§3.10](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=28) (quality management); [EMA reflection paper, §6.9](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=10) (quality control of sample receipt); [WHO GCLP, §12.4.1](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=20) (analysis and reporting within the protocol's time frame).
- **Depends on:** nothing unbuilt. Repeat counts appear once [repeat analysis](#repeat-analysis-with-a-reported-value) is built.
- **Leaves out:** targets and thresholds, charts beyond tables, and comparisons across studies.
- **Done means:** in the demo, the seeded study's metrics show both sites with counts that match the specimen and discrepancy lists they open. The CSV matches the table. A reviewer cannot open the tab.
- **Size:** medium.

### Access review

The administrator checks at set intervals that each account still needs its roles, study assignments, capabilities and site grants, and keeps a record of the check.

- **Records:** a review records who did it, the date, the period covered, the outcome for each account (kept, or changed with a reference) and a note. A review is never edited. A later review starts with what the previous one found.
- **Pages:** an **Access review** page for administrators (`admin`) lists every staff account with its roles, capabilities and their end dates, active and ended study assignments, and last sign-in. Portal accounts appear with their organization, sites and grant end dates. Filters show accounts with no sign-in for a chosen number of days and grants ending soon. The list and each recorded review download as CSV, and downloads are recorded.
- **Rules:** recording a review changes no access. Changes are made where they are made today. The page shows no study data beyond study codes.
- **Basis:** [ICH E6(R3), Annex 1 §4.3.8](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=48) (access assigned by duties and blinding, revoked when no longer needed, and reviewed periodically); [EMA guideline on computerised systems, Annex 3 §A3.2](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/guideline-computerised-systems-and-electronic-data-clinical-trials_en.pdf#page=34) (an overview of current and past access, verified at intervals); [EMA reflection paper, §6.16](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=14).
- **Depends on:** nothing unbuilt.
- **Leaves out:** automatic removal of access and reminders by email.
- **Done means:** in the demo, the administrator sees every seeded account with its roles and studies, records a review with one account marked changed, and downloads both CSVs. A supervisor cannot open the page.
- **Size:** small.

### Collection materials and lots

Kits are built from tubes, containers and packaging that the laboratory buys in lots with expiry dates. A kit must not leave with an expired or withdrawn component.

- **Records:** a supervisor (`supervisor`) keeps a list of collection materials: code, description, unit, storage condition and whether the material expires. Staff with `client_services` or `supervisor` record each lot received: material, lot number, expiry date where the material expires, quantity, date received and a supplier reference. Adjustments to the quantity on hand (count correction, damage) need a reason.
- **States:** available, quarantined with a reason, withdrawn (for example after a recall) with a reason, expired (from the date) and used up. A supervisor moves a lot between available, quarantined and withdrawn.
- **Rules:** the lot number is unique for each material. A correction keeps the original values with a reason. These records belong to the laboratory, not to a study. Receiving staff, study managers and supervisors can read them.
- **Pages:** a **Kit materials** page lists materials with stock on hand. It has a list of lots expiring within a number of days the laboratory sets (60 to start with), and each lot has its history.
- **Basis:** [EMA reflection paper, §6.22](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=18) (kit components stored to keep them intact, with attention to expiry dates); [WHO GCLP, §11.3.3](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=18) (the materials, packaging and storage requirements for kits documented).
- **Depends on:** nothing unbuilt.
- **Leaves out:** purchasing and supplier records, and stock of anything that is not a kit component.
- **Done means:** in the demo, three materials are seeded. A lot expiring within 30 days appears on the expiring list, and a quarantined lot shows its reason. A count correction without a reason is refused.
- **Size:** small.

### Kit contents for a protocol visit

The kit a site uses for a visit holds what that visit's published specimen requirements ask for, and the sponsor agrees its contents.

- **Records:** a study manager or supervisor (`study_manager`, `supervisor`) defines a kit for a visit plan of a published protocol version. A kit line is generated for each expected container in the plan and cannot be removed. Each line names the collection material and quantity, and the definition adds other components such as a requisition sheet, absorbent material, a secondary container and a transport box. A definition has a code, a version, the sponsor's agreement reference and a reason.
- **States:** draft, approved and retired. An approved definition is never edited. A change creates a new version, and the earlier one stays valid for the visits it was approved for. A protocol amendment that changes a plan's containers needs a new kit version for the new protocol version.
- **Rules:** a kit cannot include a container the plan does not expect. The components of a kit for refrigerated or frozen specimens should cover transport under that condition, and the page reminds the manager of this; the software does not judge it. Changes are audit events. A locked study cannot gain or change kits.
- **Pages:** a **Kits** tab on the study page lists definitions by protocol version and visit, with each definition's lines and history. In the site portal, the visit page names the kit version to use.
- **Basis:** [EMA reflection paper, §6.22](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=18) (a documented agreement on what each kit holds); [WHO GCLP, §11.3.2–11.3.3](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=18) (kit logistics documented in a plan the sponsor approves); [WHO, Guidance on regulations for the transport of infectious substances 2023–2024, §6.2](https://www.who.int/publications/b/71576) (triple packaging for clinical specimens, which a kit's transport components provide).
- **Depends on:** [Collection materials and lots](#collection-materials-and-lots).
- **Leaves out:** kits for unscheduled visits and kits that serve several visits.
- **Done means:** in the demo, the seeded study has an approved kit for its baseline visit with a line for each expected container, a requisition sheet and a transport box. The amended protocol's kit is a new version, and the earlier kit stays listed for version 1 visits. The site sees the kit to use on a baseline visit.
- **Size:** small.

### Kit assembly with container codes and label sheets

Staff assemble kits in batches, give each container a code before it leaves the laboratory and check each batch before it is stocked.

- **Records:** staff with `client_services` or `supervisor` assemble a number of kits for an approved kit definition. They choose a lot for each component, and the page suggests the earliest expiry first. Each kit gets a kit code, and each container line gets a container code generated by the application and reserved so that no other kit or specimen can take it. The kit's expiry is the earliest expiry among its lots. Lot quantities fall in the same transaction.
- **States:** assembled, then checked or rejected by a second person with `client_services` or `supervisor` who did not assemble the batch. A rejection needs a reason. Checked kits are in stock. Codes of rejected kits are voided and never reused.
- **Label sheet:** a printable page for each batch. Each label carries a kit code or container code as text and as a Code 128 barcode drawn by the application, with the study code, visit name and specimen type. Labels carry no participant code, which the site adds at collection. A reprint needs a reason and is recorded.
- **Rules:** a lot that is expired, quarantined, withdrawn or short cannot be chosen. A withdrawn lot lists the kits that contain it. Assembly is refused for a locked study.
- **Basis:** [EMA reflection paper, §6.22](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=18) (quality control that each kit has the right components and readable labelling) and [§6.9](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=10) (labels that identify each sample unequivocally); [WHO GCLP, §11.3.1 and §11.3.4](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=18).
- **Depends on:** [Kit contents for a protocol visit](#kit-contents-for-a-protocol-visit).
- **Leaves out:** printing directly to label printers ([Exploring](#exploring)) and assembly by scanning component barcodes.
- **Done means:** in the demo, a batch of five baseline kits is assembled and checked by another account. The label sheet shows five kit codes and their container codes, and the lots on hand have fallen. A lot past its expiry cannot be chosen, and the assembler cannot check their own batch.
- **Size:** medium.

## Later

- **Instrument and EDC connections.** Agree an operational exchange with a laboratory and sponsor. Verify source, mappings, delivery, rejections and retries across their systems before using study files.

### Sending kits to sites

Staff send checked kits to a study site, and the site confirms in the portal what arrived.

- **Records:** staff with `client_services` or `supervisor` record a kit shipment to an active study site: the kits in stock, courier reference and dispatch time. The site's address on file is the destination. A site coordinator with a current grant for the site confirms receipt in the portal: date received, and each kit as received, missing or damaged with a note.
- **States:** kits move from in stock to sent, then to at site, missing or damaged. A shipment is sent, confirmed or confirmed with problems. Staff close a problem with a resolution, such as a replacement shipment.
- **Rules:** a kit can be on one open shipment. Kits for a locked study or an inactive site link cannot be sent. A shipment with no confirmation after a number of days the laboratory sets (14 to start with) appears in a staff queue. An optional email notice tells site accounts that a kit shipment is on its way. It carries only a sign-in link, no study details.
- **Pages:** a **Kit shipments** list for staff with filters by study, site and state, and the shipment detail with its kits. In the portal, an **Incoming kits** list and the confirmation form.
- **Basis:** [EMA reflection paper, §6.22](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=18) (shipment details and destinations agreed); [WHO GCLP, §11.3.3](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=18) (timing and means of distribution to the site, and the checks made).
- **Depends on:** [Kit assembly with container codes and label sheets](#kit-assembly-with-container-codes-and-label-sheets).
- **Leaves out:** courier bookings and tracking ([Exploring](#exploring)).
- **Done means:** in the demo, staff send three kits to a seeded site. The site account confirms two received and one damaged, and staff see the problem and resolve it.
- **Size:** medium.

### Received containers traced to their kit

When a container arrives, receiving shows which kit it came from and warns if the kit had expired, belonged to another visit or did not come from the laboratory.

- **Records:** a study setting, **This study uses laboratory kits**, turned on by a study manager or supervisor with a reason. When a site declares a dispatch, a barcode equal to a reserved container code links the specimen to its kit and kit line, and the kit becomes used.
- **Rules:** at receipt, staff with `client_services` or `supervisor` see the kit code, kit expiry and component lots. These cases are flagged: the kit expired before the collection date (or the dispatch date when collection time is unknown); the kit or kit line belongs to another visit plan or specimen type; the kit was never sent to that site; or the study uses kits and the barcode is not a kit code. Each flag opens a discrepancy that the site sees as a query. The container can be accepted only with a reason, as with a timing hold. A withdrawn lot lists the specimens collected with it.
- **Pages:** the specimen detail and visit reconciliation page show the kit, and the discrepancy list can be filtered by kit problems.
- **Basis:** [EMA reflection paper, §6.9](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=10) (each sample's movement tracked, with problems raised with the site) and [§6.22](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=18) (expiry dates); [WHO GCLP, §11.1.1–11.1.2](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=18).
- **Depends on:** [Sending kits to sites](#sending-kits-to-sites).
- **Leaves out:** any decision on whether the specimen is suitable, which stays with the laboratory.
- **Done means:** in the demo, a container from a seeded kit is received and shows its kit and lots. A container from an expired kit opens a query and needs a reason to accept. A barcode that is not a kit code is flagged in the kit study.
- **Size:** medium.

### Site kit stock and resupply requests

Sites need enough unexpired kits for their coming visits, and the laboratory needs to see which sites will run short.

- **Records:** a study manager or supervisor can set a minimum number of usable kits for each study site and kit definition. A site coordinator records kits discarded at the site (expired, damaged or other, with a reason) and requests kits: kit definition, quantity, needed-by date and a note. A request is requested, accepted, sent (linked to a kit shipment), declined with a reason, or cancelled by the site.
- **Pages:** a **Kit resupply** list for staff shows, by site and kit: usable kits, kits expiring within 30 days, used and discarded kits, and scheduled visits in the next 30 days that need the kit. It lists sites below their minimum or with fewer usable kits than coming visits, and open requests. In the portal, the coordinator sees the same counts for their sites and their own requests.
- **Rules:** counts come from kit and visit records and are not stored. A site sees only its own sites. A request from an account without a current grant is refused.
- **Basis:** [EMA reflection paper, §6.22](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=18) (provision for resupplying kits at short notice); [WHO GCLP, §11.3.2](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=18).
- **Depends on:** [Received containers traced to their kit](#received-containers-traced-to-their-kit) for used kits.
- **Leaves out:** automatic shipments and forecasting beyond scheduled visits.
- **Done means:** in the demo, a seeded site has two usable kits, a minimum of three and three visits due, and appears on the resupply list. Its coordinator requests five kits, staff accept the request and send them, and the counts update.
- **Size:** medium.

### Alert values and recorded site notification

Some results must reach the investigator quickly. The laboratory records that the site was told, by whom and how, without putting the value in an email.

- **Records:** a study manager or supervisor (`study_manager`, `supervisor`) records alert limits for a numeric test, versioned in the same way as its reference range. A submitted result beyond an alert limit enters an **Alert values to notify** queue for reviewers and supervisors (`reviewer`, `supervisor`) with study scope. The notification record holds the site, the contact chosen from the site's client contacts or typed as a role, the channel (telephone, fax, secure message or in person), the time, whether the value was read back, and a note.
- **States:** to notify, notified, or not notified with a reason (for example, a repeat is under way). A correction to a notification keeps the original.
- **Portal:** for a test shown to sites, a released result beyond an alert limit carries an **Alert value** mark. The visit page shows the time and channel of the laboratory's notification. A result that is not released does not appear, even after a telephone notification.
- **Rules:** notification records hold no result value. The value stays on the result. The portal mark never replaces the notification record. Study information stays out of email, so the queue is a dashboard queue and sends nothing. Closeout treats an alert with no notification record as unresolved. A protected test's alert is visible only to accounts with a grant.
- **Basis:** [EMA reflection paper, §6.7](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=9) (clinically significant deviations communicated to the sponsor and investigator as quickly as possible); [ICH E6(R3), Annex 1 §2.7.1(c)](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=17) and [§3.16.1(k)](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=39) (investigator care for clinically significant laboratory values and timely access to central laboratory data).
- **Depends on:** [Reference ranges on numeric results](#reference-ranges-on-numeric-results) and [released results in the site portal](#released-results-in-the-site-portal).
- **Leaves out:** automatic messages, and alerts in the portal before a result is released.
- **Done means:** in the demo, a seeded result beyond its alert limit appears in the queue. The reviewer records a telephone notification with read-back and the queue clears. After release, the site account sees the alert mark and the notification time. Closeout lists an alert with no record.
- **Size:** medium.

### Site result reports

Sites file a laboratory report with the participant's records. The laboratory keeps an exact copy of every report it issued.

- **Records:** a result recipient downloads a report for a visit, or a cumulative report for a participant code. A report holds the released results of tests shown to sites, with range, indicator, signature and alert mark where those exist, the laboratory's name and the time of issue. Each issued report is kept as a frozen file with a checksum, the revisions it contains, the account and the time.
- **Rules:** a report contains only what the account could see in the portal at that moment. When a result in an issued report is later corrected, the report is marked superseded in the portal and on the staff list, and the correction notice names it. Staff with study scope can open every issued report for the study. Each download is an access record.
- **Pages:** a printable page with a matching CSV. In the portal, a **Reports** list of the account's issued reports. In the staff workspace, a list for each study.
- **Basis:** [WHO GCLP, §13.1.5–13.1.6](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=21) (copies provided to the investigator and a copy of every issued result kept) and [§13.3.1](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=22) (corrections as amendments); [ICH E6(R3), Appendix C](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=62) (normal ranges and sample records among the essential records).
- **Depends on:** [Corrected results for sites](#corrected-results-for-sites).
- **Leaves out:** signing the report as a document, and sending it automatically.
- **Done means:** in the demo, the site account downloads a visit report that matches the portal. After a correction, the report shows as superseded and a new report includes the corrected value. Staff see both issued reports.
- **Size:** medium.

### Retention and disposition of retained specimens

The laboratory keeps specimens for as long as the sponsor's agreement requires, then destroys, returns or ships them on a recorded instruction. This includes a participant's withdrawal of consent for further use.

- **Records:** a study manager or supervisor (`study_manager`, `supervisor`) records the study's retention rule: until a date, until a sponsor instruction, or for a number of years after the study lock, with the agreement reference. A disposition instruction records its source and reference (sponsor instruction, consent withdrawal notified by the site, or the end of the retention period), its scope (the whole study, a site or one participant code, optionally limited to specimen types), and the action: destroy, return to the site or ship to a named destination.
- **States:** a recorded instruction is approved by a supervisor (`supervisor`) who did not record it, then carried out container by container. Each container's disposition records the date, the person, and for destruction a witness or a method. A disposed container leaves its storage position and keeps its history.
- **Portal:** a site coordinator with a current grant can notify the laboratory that a participant at their site withdrew consent for further use of samples, giving only the participant code and the date. Laboratory staff turn the notice into an instruction or record why not.
- **Rules:** instructions and dispositions remain recordable on a locked study. A container under an open instruction cannot be aliquoted or placed for analysis. Results already released are kept.
- **Basis:** [EMA reflection paper, §6.8](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=9) (the laboratory told in time what to do when consent is withdrawn); [WHO GCLP, §16.2–16.3](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=24) (specimens retained as required and only while still fit for evaluation).
- **Depends on:** [Storage locations for retained specimens](#storage-locations-for-retained-specimens).
- **Leaves out:** shipping retained specimens out (the next item), consent records themselves, which stay in the study's other systems, and automatic destruction on a date.
- **Done means:** in the demo, the site coordinator sends a withdrawal notice for one seeded participant code. A study manager records the instruction and a different supervisor approves it. Two containers are destroyed with a witness and leave their box. The study lists the retention rule.
- **Size:** medium. Build the instruction and its execution first, then the portal notice.

### Shipments of retained specimens

Retained specimens are often sent in batches to a sponsor's repository or another laboratory. The shipment needs a pick list, a manifest and a record of what the recipient confirmed.

- **Records:** staff with `client_services` or `supervisor` build an outbound shipment from containers under a ship or return instruction: destination, required condition, courier reference and dispatch time. The manifest is a CSV with one row per container (barcode, study, site, participant code, visit, time point, specimen type, condition and parent barcode for an aliquot). It is frozen with a checksum when the shipment is dispatched.
- **States:** being packed, dispatched, receipt confirmed or with discrepancies, and cancelled before dispatch. The recipient's confirmation is recorded by staff from the recipient's reply, with any missing or damaged containers listed.
- **Rules:** a container can be on one open shipment. Dispatch moves each container out of storage with a custody event. The manifest download is recorded. A container reported missing by the recipient opens a follow-up on the shipment.
- **Basis:** [EMA reflection paper, §6.9](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=10) (transport that preserves integrity, temperature in transit, tracking of each sample); [WHO GCLP, §11.2.1–11.2.2](https://assets.publishing.service.gov.uk/media/57a08b54e5274a31e0000ac6/gclp-web.pdf#page=18) (traceability and the custody record).
- **Depends on:** [Retention and disposition of retained specimens](#retention-and-disposition-of-retained-specimens).
- **Leaves out:** courier bookings and tracking, and receiving files from the recipient's system.
- **Done means:** in the demo, a seeded shipment is packed from a box, dispatched, and its manifest matches the containers. The recipient's confirmation records one missing container.
- **Size:** medium.

### Audit trail review for a study

Study managers and supervisors review changes to a study's critical data during the study, not only at lock, and keep a record of each review.

- **Records:** a review records the period, the filters used, who reviewed, the outcome (no findings, or findings with a follow-up reference) and a note. A review is never edited.
- **Pages:** a **Change history** tab on the study for `study_manager` and `supervisor` lists the change events of the study's records: protocols, visits, specimens, discrepancies, results, reviews, request decisions, masking decisions, transfers and closeout. Filters cover a date range, record kind, account and action, with shortcuts for corrections, returns, holds, reopenings and changes recorded outside the laboratory's working hours. Opening the tab and downloading its CSV are recorded as access.
- **Rules:** the page shows the before and after values that the reader may see elsewhere. Protected values need a masking grant. New change events carry their study so the list is fast. Events recorded before this item are found through their records.
- **Basis:** [ICH E6(R3), Annex 1 §4.2.3](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=45) (planned, risk-based review of data and audit trails) and [§4.2.2](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=44) (interpretable audit trails); [EMA guideline on computerised systems, §6.2.2](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/guideline-computerised-systems-and-electronic-data-clinical-trials_en.pdf#page=20).
- **Depends on:** nothing unbuilt.
- **Leaves out:** automatic detection of unusual patterns beyond the filters, and review of sign-in and access logs, which have their own pages.
- **Done means:** in the demo, the supervisor filters the seeded study to corrections, opens the corrected result from the list and records a review with no findings. An analyst cannot open the tab.
- **Size:** medium.

### Signatures on study lock and sponsor handoff

The study lock and the handoff of a sponsor file are the other decisions that a sponsor or inspector asks to see signed.

- **Records:** with the signing setting on, a study manager locking a study and a data manager or supervisor (`data_manager`, `supervisor`) recording a handoff type their password again. Each writes a sign-off through `core.signoffs`: Approved for a lock, with the checklist outcome and reason; Approved for a handoff, with the file checksum, batch and release count. An approved reopening is signed by the supervisor who records it.
- **Pages:** the closeout page and the transfer detail show the signatures with name, time, meaning and whether the signed facts still match.
- **Basis:** as for [signed release](#signed-release-of-results).
- **Depends on:** [Signed release of results](#signed-release-of-results).
- **Leaves out:** signatures by site staff.
- **Done means:** in the demo, a seeded study that passes the closeout checks is ready to lock. Locking it and recording a handoff each ask for the password and show the signature.
- **Size:** small.

### Read-only API with personal tokens

A laboratory's own systems need to read study status without anyone downloading CSVs by hand. The first part issues tokens and serves one resource.

- **Records:** an administrator (`admin`) issues a token to a named staff account with a label and an end date no more than a year away. The token is shown once and stored only as a hash. The administrator or the account can revoke it. The token list shows each token's last use.
- **Resource:** a read-only list of a study's visits and expected containers with participant code, visit, time point, container status, receipt time and current storage location. It is limited to the account's current roles and study scope, paged and in JSON, with a documented schema and a sample response in the repository.
- **Rules:** a token acts as its account and stops when the account, its roles or its study assignments end. It can only read. Each request is recorded as an access with the token's label, and request rates are limited. No result values are served in this part.
- **Basis:** [ICH E6(R3), Annex 1 §4.2.5](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=45) (transfers that keep integrity and confidentiality) and [§4.3.8](https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e6-r3-guideline-good-clinical-practice-gcp-step-5_en.pdf#page=48) (access attributable to an individual); [EMA guideline on computerised systems, §6.1.2](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/guideline-computerised-systems-and-electronic-data-clinical-trials_en.pdf#page=18).
- **Depends on:** nothing unbuilt. The storage location appears once [storage locations](#storage-locations-for-retained-specimens) is built.
- **Leaves out:** writing through the API, results (a second part once masking and signatures are settled for it), tokens for portal accounts and push notifications.
- **Done means:** in the demo, the administrator issues a token to the data manager account. A request with it returns the seeded study's containers and is shown on the access record. A revoked token is refused, and a study outside the account's scope is not found.
- **Size:** medium.

### Requirement traceability for validation

A laboratory validating its deployment needs the product's requirements, the tests that check each one, and the result of the last run for the release it installs.

- **Records:** a versioned list of the product's requirements in the repository, each with an identifier, a short statement and the workflow it belongs to. Automated tests name the requirements they check. A management command writes a report for a release: each requirement with its tests and their outcome from a given test run, and requirements without a test.
- **Rules:** the report states what was tested by the project. It does not say the deployment is validated. A requirement without a test is listed, not hidden. Release checks fail if a test names an unknown requirement.
- **Basis:** [EMA guideline on computerised systems, Annex 2 §A2.4](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/guideline-computerised-systems-and-electronic-data-clinical-trials_en.pdf#page=31) (traceability between requirements and tests); [EMA reflection paper, §6.16](https://www.ema.europa.eu/en/documents/regulatory-procedural-guideline/reflection-paper-laboratories-perform-analysis-or-evaluation-clinical-trial-samples_en.pdf#page=13) (validation before use, documented and approved by the laboratory).
- **Depends on:** nothing unbuilt.
- **Leaves out:** the laboratory's own validation plan, risk assessment, user acceptance tests and approval, and installation records for a particular deployment.
- **Done means:** a reviewer runs the command on the current release and gets a report covering the receiving, results and transfer workflows, with requirements that have no test listed.
- **Size:** medium. Start with the receiving, results and transfer requirements. Add the other areas in later parts.

## Exploring

- **Sponsor submission mapping evaluation.** Evaluate an optional export against a sponsor's versioned CDISC implementation guide and controlled terms. Agree on mapping and terminology rights, then verify expected outputs and intake with the sponsor. The current CSV is a laboratory transfer file.
- **Investigator review recorded in the portal.** Let an investigator record in the portal that they reviewed a result, and their assessment of it. ICH E6(R3) §2.12.2–2.12.3 makes that review the investigator's duty and its record part of the site's source records, which the investigator defines. No guidance found asks the laboratory's system to hold it, so this waits for a sponsor or site that needs it.
- **Read-only access for the sponsor.** Give sponsor staff a view of status and metrics for their studies. This waits for a decision on how sponsor accounts and blinding arrangements are handled.
- **Reference ranges by sex or age band.** Choose a range from a participant's range group. This waits for a decision on whether the application may hold sex or an age band for a coded participant.
- **Single sign-on.** Sign staff in through the laboratory's identity provider with OpenID Connect while keeping the second-factor and session rules. This needs an identity provider for verification.
- **Storage temperature monitoring.** Import readings and excursions from a monitoring system for each storage unit. This needs a monitoring system's export format.
- **Label printers and courier tracking.** Print kit, aliquot and box labels directly on a label printer, beyond the printable label sheets, and follow kit and specimen shipments through a courier's interface. This waits for the printer models and label formats laboratories use, and for a courier account.
- **Kit use checked by a partner site.** Try kit shipments, receipt confirmation and resupply with a real investigator site before relying on them in a study. This waits for a partner site.
