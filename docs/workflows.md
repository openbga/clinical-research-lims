# Try the study workflow

The [public demo](https://openbga-clinical-research-lims.onrender.com/) uses fictional records.
Choose a role at sign-in. Sign out from the account menu before switching roles.
Other visitors can change the same records. The daily reset at 08:00 UTC restores the
examples below. Use a [local copy](../README.md#try-it-with-docker) for a private exercise.

## A missing container

1. Sign in as **Laboratory supervisor**. The dashboard counts work in assigned studies.
   A transfer count is a number of studies. A result count is a number of specimens.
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
   If the site confirms it will never arrive, use **Resolve discrepancy**. Resolving without
   receipt leaves the container missing and permanently closes receipt for that line.
   Only an accepted, expected specimen without open discrepancies can move to result entry.

## One visit from site to sponsor

Use the follow-up visit for participant `O-001` on `ORBIT-02`. It is scheduled for the reset
day, with a window through the following day. Enter an invented collection time within that
window and no later than dispatch, or leave it blank if unknown. A time outside the window
opens a question. A received container on timing hold needs a documented decision to accept
or reject it before the laboratory can close the question.

| Sign in as | Action | Check |
| --- | --- | --- |
| Site coordinator | Open the follow-up in Study visits. Enter an invented dispatch reference and a new barcode for each expected line. Check the collection time if entered. | The manifest lists what the site declared. Dates use the laboratory time zone. |
| Accessioning and client services | Find the shipment in Specimens by its reference. Record receipt of the expected containers. Use an invented location and choose **Accept**. | Receipt is distinct from dispatch. Check Discrepancies if an accepted container is absent from the results worklist. |
| Analyst | Find one eligible barcode in Results. Enter a synthetic numeric value, such as `6.250`, and choose **Passed**. | The protocol supplies the unit. A passed entry awaits another person. A hold requires a reason. |
| Reviewer | Open the submitted revision. Check its visit and value. Select **Release** to include the example in the sponsor file. | A return stays out of sponsor files. Revisions preserve the original precision. |
| Data manager | In Sponsor transfers, open ORBIT-02. Review the mapping, prepare the next file and inspect the download. | The released example appears once. The container without a released result is absent. |

For this exercise keep the file local. Use synthetic references to simulate handoff
and a sponsor response. In an operational deployment the parties agree the delivery
channel separately. Preparing or downloading the CSV sends nothing.

## A correction after release

Open `AUR-004-A` in **Results** as a reviewer. Compare the released value with the proposed
correction and its reason. Until an independent reviewer releases the correction, neither the
pending value nor the superseded value is available for a new transfer.

In **Sponsor transfers**, open `AURORA-01` as a data manager. The example sponsor rejected an
earlier file. Inspect the history and the next preview. A reissue identifies the previous
transfer and revision. An accepted file stays available with its original bytes.

Record a real handoff immediately after sending the same downloaded file. If a release changes
while the file is still unsent, void the obsolete preparation and prepare again. An obsolete
preparation cannot be downloaded or handed off in the normal way.

If the file already reached the sponsor, give the evidence to the study's
laboratory supervisor. **Record prior delivery** requires confirmation of the exact file, the
actual delivery time, a reference and the reason for the late entry. The history retains both
the delivery and recording times. Never use this action to send a blocked file. Check
**Affected deliveries** for differences from the latest delivered file and coordinate any replacement with the sponsor.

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
3. Add visit plans with study day and calendar windows. Add a test code, specimen type and
   unit for each required container. Check the draft and publish it.
4. Register a participant with a code and reference date. Review the resulting visits.
   Keep the code key at the investigator site. Before any specimen activity, staff can cancel
   a visit with a reason. Marking it missed requires the visit window to have opened.
5. For a schedule change, create and publish an amendment. Sponsor mappings apply across
   versions. Use distinct local test codes when two versions need different sponsor codes.
   An earlier visit still names the version under which it was scheduled.

## Enter several results

Use **Results** to download the CSV template. Work with one assigned study and at most
100 new results per file. The UTF-8 file limit is 128 KiB. The header is
`barcode,test_code,unit,value,qc,reason`. Match each specimen's code and unit exactly.
Use `pass` or `hold`, with a reason for a hold. Review the preview and confirm within
15 minutes. A failed check prevents the whole batch from being recorded. A successful
import still needs independent review. Open an existing result directly to correct it.

See a page's **Help** panel for its fields and permitted actions. [Operations](operations.md)
covers laboratory setup, access records and recovery.
