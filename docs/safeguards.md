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
| Site portal | Requires an active portal grant and an active study link for the site. A grant can expire. Sites can declare dispatches and answer queries. No results or sponsor downloads are exposed through the portal. | Whether a whole organization should have access or only named sites. Each site sees the participant codes for visits within its scope. |
| Blinding | No treatment allocation or unblinding workflow is provided. | Keep allocations and the key outside the system. Do not assume individual test or value masking within a staff role. |
| Visit and receipt | A visit keeps its planned protocol version. The original manifest, physical receipt and custody are separate records. Open discrepancies prevent a specimen moving to results. | Define the acceptable visit windows and the process for resolving an exception. No software decision establishes specimen suitability. |
| Results | A submitted revision has an author and follows the format in its published requirement. QC holds and returns require a reason. Release requires a different account. A pending correction pauses new exports for that specimen. | Issue personal accounts, protect credentials and assign independent responsibilities. Define local codes and keep identifying details out of qualitative observations. |
| Instrument files | An INS1 receipt records the attempt's digest and line dispositions. A successful import records all observations together and uses the normal release rules. | Keep original uploads and source evidence in the agreed archive. Verify the sender and use the digest to locate the exact file. See the [file agreements](exchanges.md). |
| Sponsor transfer | A preparation records the file, checksum and exact released revisions. A change blocks a stale preparation. A supervisor can document a verified prior delivery with its actual time, reference and reason. Reissues retain earlier delivery references. | Agree the mapping, delivery channel, retention and reconciliation process. Check the file just before delivery and record the handoff immediately. |
| Sponsor acknowledgement | A comparison checks the delivered releases and preserves the checksum, findings and review history. Unknown releases are shown by CSV line number. The batch response remains a separate recorded decision. | Verify the acknowledgement's source through the agreed channel. Keep the original file in the agreed archive and check its checksum when following up on a finding. |
| Study closeout | A lock stops study changes while authorized users retain read access. Managers can still suspend study assignments and site links. Reopening an approved correction requires an assigned supervisor or an administrator, a reason and an approval reference. | Set the local closeout and correction approvals, decide who may record them and verify that access revocations still take effect on locked studies. |

## Account controls and history

The deployment owner manages accounts. Application roles do not by themselves grant access
to the administration console. Security settings describe the password policy, authenticator
requirements and session limits for the running configuration. Shared accounts belong only in
a demonstration with invented data. The platform's reserved patient-information capability
does not grant study access. The study workspace uses role and study assignment checks.

Study pages use the application's signed-in browser cache policy. Result previews use a
time-limited signed form. Signing detects a changed preview but does not encrypt the contents.
Use HTTPS. Downloaded files, screenshots and files saved by a user remain outside the browser
cache policy.

Changes and their associated audit events are committed together. Access records cover
sensitive detail pages and downloads that call the access recorder. List rows and searches
are not individual access events. History protection through PostgreSQL restricts ordinary
updates and deletes. A database owner with power over the schema can change those protections.
Independent review here records a decision on a revision. There is no assertion of a validated
electronic signature or a regulatory certification.

## Before a pilot

1. Define who can see coded records, the restrictions on sponsor exports and how the site will
   keep its identity key separate. Test the account and site matrix with synthetic data.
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
