# Safeguards and operating limits

Use this page to plan a laboratory's evaluation. The software cannot determine whether a
particular study, agreement or deployment is acceptable. The laboratory and sponsor define
requirements, validate the intended use and document their decisions.

## Study data

Use a participant code that the site can resolve outside this system. The application has
no participant name, date of birth or treatment allocation field. Codes, dates and laboratory
results can still identify people in combination. Treat the database, the exported files and
their backups as sensitive. A text box cannot tell whether somebody has typed a name.
Keep identifying information out of codes, notes, uploaded files and query responses.

| Boundary | What the application does | What the operator needs to decide |
| --- | --- | --- |
| Staff | A role permits an action. An active study assignment narrows the records. Administrators can work across studies. | Who may administer the deployment, assign staff and perform each job. Review access after personnel changes. |
| Site portal | Requires an active portal grant and an active study link for the site. A grant can expire. Sites can declare dispatches and answer queries. The portal shows planned test codes and physical records within the site's scope. Only named recipients can read [released results](workflows.md#share-released-results-with-sites) of selected tests. A closure shows no reason. Protected results and sponsor files stay in the laboratory workspace. | Whether a whole organization should have access or only named sites. Each site sees the participant codes for visits within its scope. |
| Result masking | A study can protect results for selected local test codes. A current named grant is required in addition to the usual role and study scope. | Choose the codes, authorized managers and recipients under the study's own policy. Keep treatment allocation, identity keys and trial unblinding outside the application. |
| Visit and receipt | A visit keeps its planned protocol version. The original manifest, physical receipt and custody are separate records. An open discrepancy on a container blocks all of its test requests. | Define the acceptable visit windows and the process for resolving an exception. No software decision establishes specimen suitability. |
| Storage | Staff with specimen access can see unit and box occupancy across the laboratory. The grid shows barcodes only for studies they can access. A unit records its assigned condition. The application does not measure temperature or raise alarms. | Decide how to monitor conditions, handle exceptions and protect downloaded inventories. Keep study details out of shared unit names and codes. |
| Results | A submitted revision has an author and follows the format in its published requirement. QC holds and returns require a reason. Release, closure without a result and reopening require an account that has never entered a revision for that request. A pending correction pauses new exports for the affected request. | Issue personal accounts, protect credentials and assign independent responsibilities. Define local codes and keep identifying details out of qualitative observations. |
| Instrument files | An INS1 receipt records the attempt's digest and line dispositions. A successful import records all observations together and uses the normal release rules. | Keep original uploads and source evidence in the agreed archive. Verify the sender and use the digest to locate the exact file. See the [file agreements](exchanges.md). |
| Sponsor transfer | A preparation records the file, checksum and exact released revisions. A change blocks a stale preparation. A supervisor can document a verified prior delivery with its actual time, reference and reason. Reissues retain earlier delivery references. | Agree the mapping, delivery channel, retention and reconciliation process. Check the file just before delivery and record the handoff immediately. |
| Sponsor acknowledgement | A comparison checks the delivered releases and preserves the checksum, findings and review history. Unknown releases are shown by CSV line number. The batch response remains a separate recorded decision. | Verify the acknowledgement's source through the agreed channel. Keep the original file in the agreed archive and check its checksum when following up on a finding. |
| Retained specimens | A notice records a withdrawal date for a coded participant. An instruction blocks further analysis immediately and requires a different supervisor’s approval before disposition. | Review notices promptly. A notice alone does not block use. Keep consent records elsewhere and reconcile later arrivals against the instruction. |
| Study closeout | A lock stops study changes while authorized users retain read access. Storage movements, site withdrawal notices, disposition and access restrictions remain available. Reopening an approved correction requires an assigned supervisor or an administrator, a reason and an approval reference. | Set the local closeout and correction approvals, decide who may record them and verify that access revocations still take effect on locked studies. |

## Result masking

Masking protects values, past revisions, review details and request decision reasons
from future application access without a current grant. It applies separately to each
test on a shared container. Staff who already have access to **Results** for the study
can still see test status. Protocol definitions, test existence, collection and custody
history, and operational counts remain visible within their usual access rules. Consider what staff could infer from those details when deciding
whether this control suits a study. Keep protected values and explanations out of general
notes, study or custody identifiers and messages.

Access to an [issued site report](workflows.md#issue-a-site-result-report) applies to the
whole file. In the portal, only the account that issued it can reopen it, and only while
the account retains access to every included test at that study site. Laboratory staff
need study access and a current masking grant if the report includes a test protected
after issue.

Masking cannot undo earlier disclosures. Review prior downloads, screenshots and sponsor
deliveries before protecting a test. Handle copies outside the application under the
laboratory's access and retention policy. Masking also cannot detect a copied value in
unrelated free text or restrict database and backup operators.

Protecting the first code also restricts all INS1 and sponsor transfer files for that study,
including historical files, receipts and comparisons. These workflows require a current
named grant and keep files whole. Ordinary first-result CSV import can still process rows
for tests the importer can access. See the [file agreements](exchanges.md#access-to-study-files).

## Account controls and history

The deployment owner manages accounts. Application roles do not by themselves grant access
to the administration console. Security settings describe the password policy, authenticator
requirements and session limits for the running configuration. Shared accounts belong only in
a demonstration with invented data. The platform's reserved patient-information capability
does not grant study access. The study workspace checks roles, study scope and, when
required, the current result access grant.

An administrator can issue a [personal API token](api.md) to a staff account with a study
role. A holder can read visit and container status without a browser sign-in or second factor.
Review tokens when roles or assignments change. Revoke unused or exposed tokens separately
from changing passwords and ending sessions. Keep the secret in the calling system’s credential
store and exclude authorization headers and response bodies from logs.

Study pages use the application's signed-in browser cache policy. Result previews use a
time-limited signed form. Signing detects a changed preview but does not encrypt the contents.
Use HTTPS. Downloaded files, screenshots and files saved by a user remain outside the browser
cache policy.

Changes and their associated audit events are committed together. Access records cover
sensitive detail pages and downloads that call the access recorder. Opening the portal results list or seeing corrections on the portal home page records access against the portal grant. Individual list rows and search terms are not recorded. History protection through PostgreSQL restricts ordinary
updates and deletes. A database owner with power over the schema can change those protections.
Independent review records a decision on a revision. When the laboratory requires
[signatures](workflows.md#sign-a-result-release), each release, study lock, reopening and sponsor
handoff records the approval after a fresh password check. A checksum supports comparison with the signed facts.
There is no assertion of a validated
electronic signature or a regulatory certification.

## Before a pilot

1. Define who can see coded records, the restrictions on sponsor exports and how the site will
   keep its identity key separate. Test the account and site matrix with synthetic data.
   If using result masking, check access before and after revocation and a fresh grant.
2. Check protocol amendments, duplicate barcodes, unresolved queries, rejected files and
   corrections against approved examples. Exercise a lock, an approved reopening and a
   fresh lock after correction. Confirm dates across time zones and verify that
   the receiving system preserves numeric precision and leading zeros in result codes.
3. Configure the host and backups for encrypted storage. Protect the application signing key,
   mail settings and database credentials. The database contains authentication material.
4. Set recovery targets and exercise a restore in an isolated environment. Document monitoring,
   retention and the treatment of any CSV copies held elsewhere.
5. Keep the demonstration database and its reset job separate from study deployments.
   Never enable the reset flag on a laboratory service.

See [Operations](operations.md) for the restore procedure and [Architecture](architecture.md)
for the boundaries on account and record history.
