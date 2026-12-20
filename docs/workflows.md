# Try the study workflow

The [public demo](https://openbga-clinical-research-lims.onrender.com/) uses fictional records.
Choose a role at sign-in. Sign out from the account menu before switching roles.
Other visitors can change the same records. The daily reset at 08:00 UTC restores the
examples below. Use a [local copy](../README.md#try-it-with-docker) for a private exercise.

## Check kit materials

1. As **Laboratory supervisor**, open **Kit materials**. The stock belongs to the laboratory
   across all studies. The expiry list includes lot `KT-101`, due in 24 days at reset.
2. Open material `KM-02`. Its 40 containers are on hand, with none available. Open lot
   `KT-202` to see why it is in quarantine. Only supervisors can change lot status.
3. Choose **Adjust stock** and enter a new total of 37. Try saving without a reason.
   Enter an invented reason and save again. **History** keeps the original count, the
   new count, who made the change and why. The lot remains in quarantine.
4. As **Accessioning and client services**, open `KM-03` and choose **Receive lot**.
   Record a new lot number, receipt date, supplier reference and quantity. This material
   has no expiry date. Study managers can read the inventory and history.

**Available** excludes quarantined, withdrawn and expired lots. A lot expires at the start
of its expiry date in the laboratory’s time zone. The expiry list includes all lots with
stock from tomorrow through the displayed date, including those in quarantine or withdrawn.
The deployment setting `KIT_EXPIRY_DAYS` defaults to 60 days. Set it to zero to leave the
list empty. Keep study and personal details out of inventory records.

## Define a visit kit

1. As **Study manager** or **Laboratory supervisor**, open **Studies**, then
   `AURORA-01` and **Kits**. Compare the two approved baseline kits. Version 1 of
   `AUR-BASE` belongs to protocol 1.0 and version 2 belongs to protocol 2.0. Each
   includes two expected containers, a requisition sheet and a transport box.
2. Choose **New kit** for **Follow-up** in protocol 1.0. Enter an invented kit code,
   sponsor agreement reference and reason. Choose a material and quantity for each
   container. Tests that share a container have one line, identified by its first test.
3. Choose **Save draft**, then **Add component** for each additional item. Check the
   contents against the agreement, including any transport conditions. The laboratory
   decides whether the kit is suitable. Choose **Approve kit** and give a reason.
4. As **Site coordinator** for the whole organization, open **Study visits** and
   the baseline visit for `A-001`. The visit shows `AUR-BASE` version 1 because it
   still follows protocol 1.0. The site cannot see the agreement or kit history.

To correct a kit, create another draft with the same code. Each study numbers versions
separately for each code. Retire the previous approval for that plan before approving
its replacement. Retirement is final and leaves other plans unchanged. Defining and
approving kits has no effect on stock. Locked studies keep their kits read-only.

## Assemble and check kits

1. As **Accessioning and client services**, open **Kit materials** and **Kit batches**.
   Open the batch of five kits in stock. These baseline kits have passed a second person’s check.
   Open lot `KT-101` to see the deductions for two kits at the site and five in stock, two tubes per kit.
2. Return to **Kit batches** and choose **Assemble kits** for `AUR-BASE` version 2.
   Enter five kits. Check the suggested lots, starting with the earliest expiry.
   Both tubes use the same lot, so it must have enough stock for ten tubes.
3. Choose **Assemble kits**, then **Issue labels**. Check the five kit labels and
   ten container labels. The site adds the participant code at collection.
   Closing the print dialog returns you to the batch. A new sheet needs a reason,
   even if you cancelled printing. History tracks sheets issued by the application.
   The browser and printer control physical copies.
4. As **Laboratory supervisor**, open the new batch. Compare the components,
   lots and legibility of the labels. Choose **Check batch** to put the kits in
   stock or **Reject batch** with a reason to void their codes permanently.
   Neither decision changes the quantities already deducted.

A withdrawn lot lists the kits that used it within your study access. The original
batch keeps its expiry even if a lot is corrected. New sheets and reprints omit all
labels for used or discarded kits, including their remaining container codes.

## Send kits to study sites

1. As **Accessioning and client services**, open **Kit shipments** and choose **Send kits**.
   Select `AURORA-01` site `S01` and choose **Continue**. Verify the site address, then
   select three of the five checked kit codes. Enter `BOX-417` as the courier reference,
   check the dispatch time and choose **Send kits**. The shipment keeps that address.
2. As `demo_client`, open **Incoming kits**. Open the new shipment and match the reference
   and kit codes. Choose **Confirm receipt**, check **Date received**, and mark two kits
   **Received** and one **Damaged**. Enter “Cracked lid” for the damaged kit and confirm.
   The two intact kits now show **At site**.
3. As **Laboratory supervisor**, open **Kit shipments**. Filter by **Unresolved problems**,
   open the shipment and choose **Resolve problem** beside the damaged kit. Record the
   action taken, for example “Replacement sent in BOX-418”. The shipment leaves this
   queue and stays **Confirmed with problems**. The resolution is visible only to staff.

Use **Confirmation overdue** for shipments still awaiting a reply after the
[laboratory’s interval](operations.md#kit-shipment-follow-up). The laboratory can enable
a generic email with a sign-in link. Booking transport and tracking the courier remain
outside the application. Check outstanding shipments before locking the study. A locked
study allows reading only.

## Check site stock and request kits

Start with a fresh demo so the five checked kits are still available.

1. As `demo_client`, open **Kit resupply**. Choose **Shortages** and **Apply**.
   Open `AUR-BASE` version 2 at `AURORA-01` site `S01`. The site has two usable kits
   against a minimum of three and three scheduled visits in the next 30 days.
2. Choose **Request kits**, enter five and the date needed, and submit. The site
   account can cancel its own request until dispatch. Other accounts at the site
   see the same stock but only their own requests.
3. As **Accessioning and client services**, filter **Kit resupply** to **Open requests**.
   Open the same version and choose **Accept request**. Acceptance leaves stock
   available for other shipments. To decline instead, give a reason the site can see.
4. On the accepted row choose **Send kits**, select the five checked codes, enter
   `BOX-420` and check the dispatch time and address. Save the shipment.
5. Return as `demo_client`. Follow the shipment link from the request and
   confirm all five as **Received**. The site now has seven usable kits.
   Choose **Record discard** on the stock page to record a discarded kit by its
   kit code, category and reason. Its container codes can no longer be used.

Study managers and supervisors can **Set minimum** for each site and approved kit
version with a reason. A shortage means usable stock falls below that minimum or
the number of scheduled visits from today through the following 29 days without
a manifest or specimen. Check **Expiring in 30 days** separately. A kit may expire
before the visit. Kits leave usable stock on their expiry date, when a component
lot is quarantined, withdrawn or relabelled, on discard or on the first specimen link.

## Trace a container to its kit

1. As **Laboratory supervisor**, open **Specimens** and find `C000000000701`.
   Follow the kit code to the checked batch. Open withdrawn lot `KT-100` to see the
   containers linked to it in your studies.
2. Open **Discrepancies**, then **More filters**. Choose **Kit problems** under **Kind**.
   For participant `A-008`, compare the expired kit on `C000000000801` with the unrecognized
   barcode `AUR-008-LOCAL`. Participant `A-007` used the same batch before expiry.
3. As `demo_client`, open the visit for participant `A-008`. Answer each question
   separately. The laboratory still needs to decide whether to accept the containers.
4. Return as **Laboratory supervisor**. Open the expired kit discrepancy, choose
   **Resolve discrepancy**, enter the **Kit decision** and explain it in **Resolution**.
   Accepting clears only this problem. Every kit and timing hold must clear before
   result entry. Rejecting the container is final.

At dispatch, enter the barcode printed on the container. A checked kit for the
study becomes used when its first container is linked. A reserved code from another study
or an unchecked or rejected batch stays unavailable. At receipt, each mismatch with the
visit plan or container, missing shipment to that site by dispatch, or expiry before the
collection date opens a site question. If collection time is unknown, the laboratory uses
the dispatch date.

On the study page, a study manager or supervisor can choose **Use laboratory kits** and
record a reason. This one-time setting also flags unrecognized barcodes at receipt.
`AURORA-01` already uses it.

## A missing container

1. Sign in as **Laboratory supervisor**. The dashboard counts work in assigned studies.
   A transfer count is a number of studies. A result count is a number of test requests.
2. In **Specimens**, find `AUR-006-A` and open `MAN-AUR-006`. Compare the visit
   plan with the declaration and the physical receipts. The unexpected container does
   not fill the missing requirement. The query on `AUR-006-B` already has a site reply.
3. Open the missing-container discrepancy for `AUR-006-A`. It is assigned to the supervisor.
   Reassign it to **Accessioning and client services** and choose an assignment reason.
4. Sign in as **Site coordinator** for the whole organization. Open **Study visits**.
   Find participant `A-003` and open **Follow-up · Afternoon**. Reply to the missing
   container query using invented data. The original manifest stays as declared.
5. Return as a supervisor or accessioning staff and read the reply. If the container arrived
   late, choose **Record receipt** while the question is open and explain the late arrival.
   The late receipt also opens a kit question because this barcode has no kit link.
   If the site confirms it will never arrive, use **Resolve discrepancy**. Resolving without
   receipt leaves the container missing and permanently closes receipt for that line.
   Only an accepted, expected specimen without open discrepancies can move to result entry.

## Condition on arrival

As a laboratory supervisor, open `AUR-006-B` in **Specimens**. The protocol requires
**Frozen**. The receiving team recorded **Outside the requirement** and **Label damaged**
and held the container. As site coordinator, check the receipt time and current condition
on the visit and read the laboratory question. The logger reference and laboratory notes
stay private. A correction keeps the earlier observation and its author in **History**.
It does not change the suitability decision.

Compare `AUR-001-A`, accepted with **Haemolysed** recorded. As a data manager, open
`AURORA-01` in **Sponsor transfers** and check the preview. The second specification
includes the optional `SPECIMEN_CONDITION` heading. The file carries `haemolysed` for this
container.

## Find a retained specimen

1. As **Laboratory supervisor**, search **Specimens** for `AUR-001-B`. Check **Last recorded
   location** and open the barcode. **Custody** shows the move from `BOX-1` to `BOX-2`
   in freezer `FZ-01`.
2. In **Custody**, open **Storage** and choose `BOX-2`. Check row 1, column 1. A box can hold specimens
   from several studies. Positions outside your study access show **Occupied** without
   a barcode.
3. Open the barcode and choose **Store or move** in **Specimen record**. Try the
   refrigerator `RF-01`. The protocol requires **Frozen**, so saving there requires a
   reason. Choose **Cancel** to leave the container in the freezer.
4. Choose **Take out for analysis** and enter the time and a coded destination.
   The position is now free. Use **Store or move** again to return the container.
   Each movement adds a separate custody entry. An aliquot has its own location.
5. In **Custody**, open **Study inventory** and check the returned barcode. The CSV covers all
   containers currently in storage for that study. The application records each download.

## Record specimen disposition

Use a fresh demo for this example. In **Studies**, open **ORBIT-02**. The retention
rule is **Until a sponsor instruction** under agreement `RET-02`. Study managers and
supervisors can record a date, a wait for instructions or a number of years after
study lock. Corrections require a reason and an open study. Dates never trigger
automatic destruction.

1. As the site coordinator (`demo_client`), open the baseline visit for `O-001`.
   Choose **Report consent withdrawal**, enter the same participant code and
   today's date and submit. Keep the consent record at the site.
2. As **Study manager**, open **Retention and disposition** from the study.
   Check the withdrawal notice and use **Record instruction** in its row. Enter
   `WD-26`, leave specimen types blank and select **Destroy**. If no instruction
   is appropriate, use **Close without instruction** and explain why.
3. As a different **Laboratory supervisor**, open `WD-26`. Check the scope,
   action and both barcodes in `BOX-3`, then **Approve instruction**. Approval
   covers the whole list. Check all pages before approving.
4. As the supervisor or receiving staff, use **Record disposition** on each
   container. In this example, enter the witness code `W-09` and confirm the
   action. Check that both positions are free and each barcode still shows its
   custody history. The released results remain on file.

A notice alone leaves the containers available. Review it promptly. Saving an
instruction fixes its scope to matching accepted containers and aliquots at that
time, including those outside storage. Later arrivals need a separate instruction.
A manager or supervisor can also record a separate instruction for a study, site
or participant. Each can cover selected specimen types. Return goes to the original
site and shipment requires a named destination. Use a [retained shipment](#ship-retained-specimens) for a batch with a manifest.

An instruction blocks aliquoting, transfers of custody, removal for analysis,
first result entry and new repeat requests immediately. Staff can still move the
containers within storage until disposition. Corrections and independent review
of existing observations remain available on open studies. A previously requested
repeat requires confirmation that the measurement preceded the instruction. Without
such a measurement the repeat stays pending and blocks closeout. Instructions and
completed actions are permanent. Check the scope before saving.

## Ship retained specimens

Receiving staff and supervisors can use **Pack shipment** on an approved shipping
or return instruction, including after study lock. Enter one pending barcode per
line and choose the required condition for the journey. Ship to the destination
on the instruction. For returns, enter the study site code and pack only containers
from that site. A container can be on only one open shipment.

1. In a fresh demo as `demo_client_services`, open **Studies**, **AURORA-01**,
   **Retention and disposition**. Under **Retained shipments**, open the shipment
   for `SHIP-01`. Check all three barcodes against the pick list for `BOX-4`.
   While packing, **Cancel shipment** releases the barcodes with a reason.
   If a container has moved, cancel and pack a new shipment.
2. After handoff, choose **Dispatch shipment**, enter courier reference `EX-17`
   and the dispatch time, and confirm. This records final custody for each
   container, frees the box positions and saves the manifest and its SHA-256 checksum.
3. Choose **Download manifest**. Check all three rows and the parent barcode
   for aliquot `AUR-001-A-01`. The site column holds the study site code and the
   condition is the shipment requirement. Each download is recorded. Protect the
   CSV as study data and share it through the agreed channel.
4. From the recipient’s reply, choose **Record receipt**, enter reference `REPLY-17`
   and list `AUR-002-A` as missing. List any damaged containers separately.
   Confirm that the recipient received all others intact.
5. **Follow-up required** stays visible until you choose **Resolve follow-up**
   and explain the outcome for all discrepancies. The original reply and manifest
   stay unchanged. Arrange transport and confirm delivery outside the application.

## One visit from site to sponsor

Use the follow-up visit for participant `O-001` on `ORBIT-02`. It is scheduled for the reset
day, with a window through the following day. Enter an invented collection time within that
window and no later than dispatch, or leave it blank if unknown. A time outside the window
opens a question. A received container on timing hold needs a documented decision to accept
or reject it before the laboratory can close the question.

| Sign in as | Action | Check |
| --- | --- | --- |
| Site coordinator | Open the follow-up in Study visits. Enter an invented dispatch reference and a new barcode for each expected line. Check the collection time if entered. | The manifest lists what the site declared. Dates use the laboratory time zone. |
| Accessioning and client services | Find the shipment in Specimens by its reference. Record receipt of the expected containers. Enter a location, select **Temperature on arrival** and choose **Accept**. | Receipt is distinct from dispatch. Check Discrepancies if an accepted container is absent from the results worklist. |
| Analyst | Find one eligible barcode in Results. Enter a synthetic numeric value, such as `6.250`, and choose **Passed**. | The protocol supplies the unit. A passed entry awaits another person. A hold requires a reason. |
| Reviewer | Open the submitted revision. Check its visit and value. Select **Release** and enter your password again to sign the example for transfer. | A return stays out of sponsor files. Revisions preserve the original precision. |
| Data manager | In Sponsor transfers, open ORBIT-02. Review the mapping, prepare the next file and inspect the download. | The released example appears once. The container without a released result is absent. |

For this exercise keep the file local. Use synthetic references to simulate handoff
and a sponsor response. In an operational deployment the parties agree the delivery
channel separately. Preparing or downloading the CSV sends nothing.

## Sign a result release

An administrator can turn on **Result signatures** in **Security settings** for all studies.
Give a reason for each change. A new installation starts with signing off. The demo starts
with signing on.

As the demo reviewer, open **Results** and choose `AUR-004-A`. In **Review result**, check
the participant code, visit, test, revision and reported value. For a repeat, check which
observation you selected. Choose **Release**, enter your password again and select
**Record decision**. A wrong password records a failed attempt and leaves the result
awaiting review. A return for correction needs a reason and no signature.

Check **Signature** on the result and the two approvals in **History**. Each signature
identifies the signer and time, with the time zone. **Approved** applies to the reported
value of that revision. **Signature mismatch** means the stored signature or its facts
could not be verified against the record. Earlier signatures remain visible if an
administrator turns signing off. Releases made while signing is off stay unsigned.

## Sign a study decision or handoff

The same **Result signatures** setting covers all studies. Enter your own password
again for each approval, even if you just signed another decision.

- As the demo study manager, open **Study closeout** for `ZENITH-03`. Enrollment
  ended without participants. Check that all counts are clear, choose **Lock study**
  and give a reason. To reopen it for a correction, use the assigned supervisor
  account and give the approval reference and reason. Each decision signs the
  checklist as it stood then, the reason and any approval reference.
- As the demo data manager, prepare the replacement file for `AURORA-01`. After
  the simulated delivery, choose **Record handoff**. Check the batch, release
  count and CSV SHA-256 against your evidence. Enter the delivery reference and
  sign. A supervisor recording a prior delivery also signs its actual time and
  the explanation. The sponsor response and voiding an unsent file stay separate.

Check **History** on the closeout page or transfer. **Approved** shows the name
at signing and the time of approval. **Signed facts match** compares the signature
with the recorded decision. Investigate **Signature mismatch** before relying on
the approval. A later change to the setting leaves earlier decisions as recorded.

## A correction after release

Open `AUR-004-A` in **Results** as a reviewer. Compare the released value with the proposed
correction and its reason. Transfers of that test pause until an independent reviewer releases
the correction. Other eligible tests can still be sent, including tests on the same container.

In **Sponsor transfers**, open `AURORA-01` as a data manager. The example sponsor rejected an
earlier file. Inspect the history and the next preview. A reissue sends the same release
again after the sponsor rejects its batch. A correction sends a later release for a test
request with a recorded handoff. Use the prior transfer and release shown on either row
to match it to that request’s earlier handoff. An accepted file stays available with its
original bytes.

Record a real handoff immediately after sending the same downloaded file. If you save an
amendment for a test in an unsent file, void the obsolete preparation before preparing a new
file. An obsolete preparation cannot be downloaded or handed off in the normal way.

If the file already reached the sponsor, give the evidence to the study's
laboratory supervisor. **Record prior delivery** requires confirmation of the exact file, the
actual delivery time, a reference and the reason for the late entry. The history retains both
the delivery and recording times. Never use this action to send a blocked file. Under
**Affected deliveries**, choose **Show affected transfers** to review every flagged file.
Compare the last handoff for each affected test request with its current release, if one
is eligible. A later handoff for the same request clears a release change flag. If a file included
specimen conditions, check for corrected codes too. That flag clears when the latest handoff
matches the current codes.
Coordinate any replacement with the sponsor.

## Set up a new study

A staff member with the deployment owner's account permissions creates users in **Accounts &
roles**. A role describes a job. The study assignment determines which studies that job covers.
An administrator has access across studies. Superuser status alone does not confer an application role.

1. A supervisor, administrator or accessioning staff member creates an organization and
   site in **Client organizations**. The deployment owner can choose **Add portal account**.
   Staff who manage clients then choose **Set access** for the whole organization or selected
   sites, with an optional last day. Laboratory staff can schedule visits before a portal
   account exists. Viewing or answering for a visit in the portal requires a current grant.
2. As **Study manager**, create a study with its sponsor and first protocol label. Assign
   staff, link the site and enter its sponsor site code.
3. Add visit plans with study day and calendar windows. On each plan, choose **Add requirement**
   for each expected container. Enter its specimen type, required transport and storage condition and test code, then set the
   **Result format**. Use the [grouping actions](#group-tests-on-one-container) if tests
   share a container. Check the draft's expected containers, tests, code lists and units,
   then choose **Publish protocol**.
4. Register a participant with a code and reference date. Review the resulting visits.
   Keep the code key at the investigator site. Before any specimen activity, staff can cancel
   a visit with a reason. Marking it missed requires the visit window to have opened.
5. For a schedule change, create and publish an amendment. Sponsor mappings apply across
   versions. Use distinct local test codes when two versions need different sponsor codes.
   An earlier visit still names the version under which it was scheduled.

## Group tests on one container

In a protocol draft, use **Add requirement** to create a separate expected container
and its first test. To share it, open **Actions** on the first test and select **Add test**.
The new test inherits the specimen type and required condition and has its own test code and result format.
The **Container** column identifies the group by its first test code. Edit the specimen
type and required condition on that first test.

Use **Move test** to choose **Separate container** or another container of the same
specimen type and required condition in the same planned visit. Requirements with the same specimen type
stay on separate containers until you group them. Move or remove any additional tests
before moving or removing the first test. Give a reason for each saved change. New
requirement edits record the planned visit name and time point at the time of the edit,
so you can identify the change in history after renaming the plan. Published groups stay
with their scheduled visits. Use a protocol amendment to change expectations for newly
scheduled visits.

At dispatch and receipt, record one physical line for the container. It carries one
barcode when supplied and one custody history. Site users with a current grant see the
local test codes and physical information for their in-scope visits. [Sharing results](#share-released-results-with-sites)
is a separate decision for each test code. A hold or open discrepancy on the container
blocks all its tests. A resolved absence or rejection is handled through specimen
reconciliation and settles the physical item for all its tests.

In **Results**, select the barcode and test code for the request you are working on.
Each test has its own entry, revisions and review. Anyone who entered a revision for
that request is ineligible to review it, even as a supervisor or administrator. Entry
for another test on the same barcode leaves review eligibility for this test intact.

An authorized reviewer, supervisor or administrator who has never entered a revision
for an eligible request can choose **Close without result** before entry, on a QC hold
or after a return. A pending pass requires review first. Any previous release rules
out closure. Closing requires a **Reason** and prevents entry and import for that
request. **Reopen request** with a reason restores the earlier state and preserves both
decisions. To correct a closure reason, reopen the request and close it again with the
corrected reason. In a locked study, an authorized supervisor or administrator must
first [reopen the study](#close-a-study).

## Repeat a test

Open `AUR-002-A` in **Results** in the demonstration. The reviewer chose observation 1
(`4.16 AU`). The second reading (`4.20 AU`), the QC reason and the reviewer's explanation
remain in the history. The next sponsor file for `AURORA-01` shows `4.16` and a repeat count of 1.

1. As an analyst or supervisor, open a test with a measurement and choose **Request repeat**.
   Give the sponsor reference for a sponsor request or a note for **Other**. This pauses
   new transfers of the test and blocks study closeout.
2. Find the request under **Awaiting repeat**. Choose **Record repeat**, enter the new value,
   QC decision and reason, and save. Each repeat gets a new observation number. A correction
   keeps the observation number. Revisions count all entries for the request.
3. As a reviewer or supervisor who entered none of the measurements, choose **Review result**.
   For release, choose the **Reported observation** and explain why in **Reason**. Only the
   latest revision of each observation is eligible, and it must have passed QC without a
   return. To return the latest entry for correction, leave the choice blank and give a reason.

An amendment after release revises the selected observation. A new release has its own ID,
even when the reviewer selects the original observation again. The sponsor gets only the
selected value with its original precision and any agreed range fields.

## Record site notification for an alert value

1. On the study, open **Alert limits** as a study manager or supervisor. Choose a published
   numeric test and unit, then record the laboratory or sponsor limits and start date.
   These are independent of the reference range. A correction keeps the original limits.
2. At submission, each numeric revision uses its collection date, or the laboratory receipt
   date if there is no collection date. Values strictly below the lower or above the upper
   limit enter **Alert values to notify**. This includes holds, repeat observations and file
   imports. Later changes to limits or results leave earlier alert decisions intact.
3. As a reviewer or supervisor, open the dashboard queue. In the synthetic demo, select
   **AUR-004-A** in **AURORA-01**. Check the revision, quality status and site. Follow your
   laboratory’s procedure for deciding whom to notify and how. The application sends nothing.
4. Choose **Record notification**. For a telephone call, choose **Notified**, select a contact
   or enter a role, then record **Telephone**, the time and whether the recipient read back
   the value. Keep results and identifying details out of notes. If the site was not notified,
   choose **Not notified** and give the reason. Either outcome clears that revision from the
   pending queue. Find it under **All statuses** to correct the record with a reason.
5. Release is a separate decision. After release, [authorized site recipients](#share-released-results-with-sites)
   see an **Alert value** mark on the reported measurement and the time and channel of the
   latest notification on the visit. The portal never shows the staff note or contact.
   A repeat chosen for reporting carries its own alert status.

Each alert needs a decision before study lock. The usual masking grant is required to open
protected alerts. If only restricted work remains at closeout, ask an authorized reviewer
to check the queue.

## Share released results with sites

1. As a study manager or laboratory supervisor, open the study and choose **Site results**.
   Check the study code, visible tests and named recipients. Every test starts hidden.
2. Choose **Show to sites** beside a published test code. Give a reason and confirm.
   The setting covers all protocol versions, including earlier visits and differences
   in letter case. Protecting a test automatically hides it from every site.
3. Choose **Add recipient** beside the account and study site. Check the site carefully.
   Give a reason and optionally set the last day of access. A recipient can see every
   visible test at that study site, including tests added later. A current portal grant
   and active study site link are also required. If either lapses and is restored, a
   still-current recipient decision applies again.
4. In the demo, sign in as `demo_client` and open **Results**. Filter by participant,
   visit or release date. For `A-001`, open the follow-up `MX1` result. Revision 2
   reports the selected observation, `4.16 AU`. Follow the visit link to see the
   result alongside the containers. The list, visit and result openings record access.

The portal keeps the latest released value visible during a correction. An unsigned
release stays hidden while signatures are required, even if it predates that setting.
Turning the setting off allows eligible unsigned releases to appear again. A closed
request shows **No result reported** without the reason. The portal makes no clinical
assessment.

Check **Site portal** on the staff result to see which revision recipients can read.
Use **Hide from sites** or **Remove recipient** to restrict access immediately, even
after closeout. These actions preserve history and cannot recall copies already made.

## Issue a site result report

1. In the demo, sign in as `demo_client`. Open **Results**, select the follow-up `MX1`
   result for `A-001` and follow the visit link.
2. Choose **Visit report** for this visit or **Cumulative report** for all visits for this
   participant in the study. Each report includes only released results visible to your
   account at the time of issue. Check the participant code and the issue time before
   printing the page or downloading the matching CSV.
3. Open **Reports** to find a copy you issued. Each download records access. To see
   reports across the study, sign in as `demo_study_manager` and open **Reports** on
   `AURORA-01`.

When the laboratory releases a correction, check the corrected result for the affected
report numbers. **Superseded** reports keep the original values. Issue a new report to
include the correction. After study lock you can still open existing reports.

## Review corrected results at a site

1. In the demo, sign in as `demo_client`. On the portal home page, find **Corrections to
   review**. Open the `MX1` result for participant `A-002` at baseline. Compare revision 2
   (`2.36 AU`) with the previous release (`2.63 AU`). **Corrected** stays on the result
   after you acknowledge it. **Correction in progress** means the laboratory has started
   further work. You can still see the last release.
2. Select **Mark as seen**. The laboratory keeps your account, the release and the time.
   Opening a page alone never clears a correction. If several corrections arrived, check
   each earlier pair of values separately. Each recipient answers for their own account.
3. As `demo_study_manager`, open **Site results** in `AURORA-01`. **Corrections to review**
   lists current recipients who still need to respond, for telephone follow-up. After
   the only recipient marks the correction as seen, the panel disappears.

The lists cover all releases shared under the current site and test settings, including
earlier visits. Both releases must meet the signature rule to appear together. Protecting
or hiding a test removes it from both lists. A locked study allows reading only.
[Optional email reminders](operations.md#email) carry a sign-in link and no study details.

## Mask selected study results

Masking starts when a manager protects a local test code. To try it, use an open synthetic
study with two published codes and separate personal accounts for entry, independent review
and sponsor transfer work. Give each account its usual role and study access. Shared
demonstration accounts announced for public sign-in cannot manage masking or receive result
access grants.

1. In the account console, the deployment owner gives **Can manage study result masking**
   to a designated study manager or laboratory supervisor using a personal account. The
   manager needs current study scope. The capability and the Administrator role give no
   automatic access to protected results.
2. Open the study and choose **Result masking**. Under **Eligible accounts**, choose
   **Grant access** beside each account that needs to work with protected results or study
   files. Give a reason and confirm your identity when prompted. A named grant covers
   every protected test in that study, including historical results and codes protected
   later. A manager who needs access must get approval from another authorized manager.
3. Under **Published tests**, find the local code, such as `MX1`, and choose **Protect test**
   beside it. Review the code and warning, give a reason and confirm your identity
   when prompted. Submit **Protect test**. Protection is permanent and covers historical
   results and the same code in past and future protocol versions, regardless of letter
   case. Review genuinely different codes when planning an amendment.
4. Use an account that already has access to **Results** for the study and has no named
   grant. It can still see the test and its status. **Masked** identifies protected work.
   Values, review details, result history and closure or reopening reasons require
   a grant. Another unprotected test on the same barcode follows the usual access rules.
   Compare with an account that has a grant and the relevant action role.

Use **Revoke access** when a person no longer needs protected results. Give a reason and
confirm your identity when prompted. Suspension from the study, account deactivation or
loss of any qualifying role held at approval also ends the grant. Review access and
issue a fresh grant if the person becomes eligible again.
A study lock preserves effective grants and allows revocation. Protecting another code or
issuing a grant requires an open study. Check the [safeguards](safeguards.md#result-masking),
including existing exports and what remains visible without a grant, before applying protection.

## Enter results in the published format

The result form follows the requirement on the specimen's visit, even after a later
protocol amendment. Use an invented study in a local copy to try all three formats.

| Result format | On a draft requirement | At result entry |
| --- | --- | --- |
| Numeric | Enter the reporting **Unit**. Leave **Allowed codes** empty. | Enter a decimal such as `6.250`. The recorded precision includes trailing zeros. |
| Qualitative | Leave **Unit** and **Allowed codes** empty. | Enter an observation in one line of up to 100 characters, such as `Band A`. Omit identifying details and treatment assignments. Avoid control characters and leading `=`, `+`, `-` or `@`. |
| Coded | Leave **Unit** empty. List 1 to 100 **Allowed codes** in display order, one per line, with up to 40 characters each. Use distinct codes such as `007` and `A-2`. Letter case alone cannot distinguish two allowed codes. | Choose the exact code from the published list. Keep its letter case and leading zeros in CSVs. |

From **Results**, select **Import results** and **Download CSV template**. Use one
assigned study and 1 to 100 first results in one UTF-8 CSV up to 128 KiB. Keep the headers
and their order exactly as shown. Match each barcode and published test code exactly.
A barcode can appear once per published test. Repeating the same barcode and test code
fails the file check. Use the published unit for numeric results and an empty unit for
the other formats. Use `pass` or `hold` in `qc` and give a reason for each hold. This
example assumes three requests on one eligible container awaiting first entry.

```csv
barcode,test_code,unit,value,qc,reason
EX-101,MX1,AU,6.250,pass,
EX-101,MX2,,"Band A, faint",hold,Check source reading
EX-101,MX3,,007,pass,
```

Select the study and file, then choose **Preview results**. Check the format and value
on each row and choose **Confirm import** within 15 minutes. A failed check prevents the
whole batch from being recorded. A different account reviews passed results before release.
Open an existing result directly to correct it with a reason.

An ordinary CSV can contain first results for unprotected tests even if the study
protects other codes. The whole file is refused if a row targets a test masked to you
or gives an unknown test code for a barcode with a test masked to you. If your preview
becomes stale after a request or access change, check the file again. See [Access to study files](exchanges.md#access-to-study-files).

The sponsor CSV carries the released value in `RESULT` and the unit, when applicable, in
`UNIT` under the default headings. If a spreadsheet would turn `007` into `7`, import the
result code column as text. Agree on repeated barcodes, mapped test codes and separate
absence reporting with the sponsor.
See [Sponsor rows for shared barcodes](exchanges.md#sponsor-rows-for-shared-barcodes).

## Try an instrument and EDC file exchange

In a local synthetic study, use **Instrument files** in **Results** to check an INS1 file,
correct a rejected attempt and confirm the first observations. After independent release,
prepare the sponsor batch and download its EDC package. Record handoff, compare the local
receiver's reply and review any findings before closeout. The sponsor's final response is
a separate step. See the [file agreements and retry examples](exchanges.md).

## Compare a sponsor acknowledgement

As a **Data manager** or **Laboratory supervisor**, open the delivered batch in
**Sponsor transfers** and select **Compare acknowledgement**. Use the exact transfer
identifier shown on the form, without the file extension, and the release IDs under
**Frozen results**. In the downloaded sponsor CSV the release ID column is `RELEASE` by
default. The acknowledgement header stays fixed even if the sponsor CSV headings were renamed.

Use a UTF-8 `.csv` file with 1 to 500 data lines and up to 128 KiB. Supply one line per
frozen release, using `accepted` or `rejected` in lowercase. Leave out participant codes,
barcodes and result values. Each comparison checks the whole batch. A partial file flags
the remaining releases as missing even if another comparison includes them.

For a local exercise, the invented transfer `TR-000042` has frozen releases `821`, `822`,
`823` and `824`. Substitute the identifiers from your synthetic delivery to try the comparison.

```csv
transfer,release,status
TR-000042,821,accepted
TR-000042,822,rejected
TR-000042,823,accepted
TR-000042,823,rejected
TR-000042,899,accepted
```

This example leaves one accepted reply and four findings. Use the **Acknowledgements to
review** filter in **Sponsor transfers** to return to comparisons with open findings.

| Finding | What to check with the sponsor |
| --- | --- |
| Rejected, release `822` | Confirm the reason and agree whether a corrected result or a replacement file is needed. |
| Conflicting duplicate, release `823` | Use the two line references to ask for one decision for the release. |
| Missing, release `824` | Ask for the missing reply. |
| Unknown release, line 6 | Check that line against the original file and confirm the transfer. |

Keep the original acknowledgement under the transfer agreement. The application stores
its SHA-256 checksum, findings and review history. Compare the checksum before using a
line reference in the archived original. Uploading the same bytes again opens the saved
comparison. When you compare a corrected file, any earlier comparison with findings stays
in the review queue until you record its review.

Once the sponsor and laboratory have resolved the findings, choose **Review acknowledgement**
and give a **Review reason**. Omit names, file names, release IDs, participant details
and results. While the batch is **Awaiting response**, use **Record response** to record the
sponsor's final decision and response reference. Give a reason for a batch rejection. A
comparison checks release IDs and reply statuses. The parties confirm file contents
and delivery separately.

## Review study changes

1. As **Laboratory supervisor**, open **Studies**, **AURORA-01** and **Change history**.
   Select **Corrections** under **Shortcut** and choose **Apply**.
2. Find the correction from `2.63 AU` to `2.36 AU`. Select **Result submitted** to check
   the revisions and the reason. Return to the list and check the other matches.
3. To check times outside a daily shift, enter its local hours, for example `08:00-16:00`,
   in **Outside working hours** and apply. This example includes changes before 08:00
   or at and after 16:00, every day. Clear the field and apply to see all times again.
4. **Download CSV** covers every matching page. **Record review** saves the period,
   filters, count, reviewer and outcome. Choose **No findings** with a note, or choose
   **Findings** and also enter a follow-up reference. Check **Past reviews**.

Each reviewer sees only changes their current roles, study assignment and masking
permissions allow. A review covers that selection. The review itself is shared with
all assigned study managers, supervisors and administrators, so keep results and
identifying details out of the note and reference. If the matching changes differ
when you submit, review the current list again. A locked study still allows reading
and downloads. Opening the tab and downloading a file each leave an access record.

## Close a study

Open the study in **Studies** and select **Study closeout**. Study managers and laboratory
supervisors can check and lock studies where they have an active assignment. Administrators
can check, lock and reopen any study. The checklist shows counts. Follow its links if your role
permits access to the worklist, or ask the team named under **Follow-up**.

| Check | What needs to happen before closeout |
| --- | --- |
| Visits to reconcile | Account for every scheduled visit. Check visits with no dispatch, expected lines missing from a manifest, containers awaiting receipt and unresolved holds, including holds on unexpected arrivals. Record a missed or cancelled visit where appropriate. |
| Open discrepancies | Record a laboratory decision for each open question, including those the site has answered. |
| Results | Settle each eligible test request. Resolve holds and returns, obtain independent release of the current revision including corrections, or record **Close without result** when eligible. The checklist counts requests closed without a result separately. |
| Alert values | [Record site notification](#record-site-notification-for-an-alert-value) for each alert revision or explain why the site was not notified. |
| Sponsor transfers | For each prepared file, record its handoff or void it if unsent. Record the final sponsor response for every delivered file and review outstanding acknowledgement findings separately. Each current release must appear in an accepted batch. Acceptance of an earlier revision leaves the correction outstanding. |

Visits already marked missed or cancelled need no dispatch. Resolved omissions, confirmed missing
containers and rejected specimens need no result. An unused protocol draft stays on file and closeout
can proceed with it. Closure without a result stays in the request history and requires
no sponsor row or acceptance. A study with no releases needs no sponsor file once all
specimen and result work is settled. An accepted reissue can satisfy the acceptance check for current releases in
an earlier rejected batch. Outstanding acknowledgement findings still need review.

When the study is **Ready to lock**, check the releases and any draft against your study agreement.
Select **Lock study**, enter a **Reason** and confirm. If the study changes before confirmation,
select **Review current checklist** and check it again before starting a new decision. Once
locked, authorized laboratory and site users can still read the records their access covers.
Receiving staff can still record [storage movements](#find-a-retained-specimen) for
accepted containers and aliquots. Sites can still send withdrawal notices and the laboratory can
[review notices and record disposition](#record-specimen-disposition). Authorized staff can still download archived sponsor files.
Study managers and supervisors can suspend staff assignments and site links within their
study scope, and administrators can do so across studies. Adding or restoring an assignment or link requires an open study.

The checklist includes protected results and sponsor batches even when a manager cannot
open their details. Ask staff with the appropriate role and named grant to resolve that work.
Authorized masking managers can revoke result access during a lock.

For an approved correction, an assigned supervisor or administrator selects **Reopen study**
and enters the **Reason** and **Approval reference**. The team's usual permissions apply. For a
result correction, record the new revision, obtain independent review and record the sponsor's
acceptance of the replacement. Review the checklist and record a fresh lock with a reason.
**History** retains each decision with its author, time and reason, and the approval reference
for each reopening. Keep identifying details, result values and treatment assignments out
of closeout reasons and references.

See a page's **Help** panel for its fields and permitted actions. [Operations](operations.md)
covers laboratory setup, access records and recovery.
