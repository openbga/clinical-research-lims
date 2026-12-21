# OpenBGA Clinical Research LIMS operations

Use the [installation guide](../README.md) to set up the application. The procedures below
cover recovery, access controls and the optional public demonstration.

## What is protected

PostgreSQL holds all durable records, including account secrets and recovery codes,
client grants, coded study records, result masking decisions, specimen history, test
requests and their decisions, result revisions and frozen sponsor files. It also contains
the laboratory's logo, uploaded files and audit history.
The application does not encrypt these values at rest. Encrypt the storage and backups.
Restrict access and test restores in an isolated environment. The container filesystem
is disposable. Keep the re-identification key out of this database and its backups.

Back up the deployment configuration and signing key separately in a secret manager.
Reusing the deployment's signing key on recovery preserves signed sessions and the
seal used by a demonstration database.

The database enforces restrictions on updating and deleting history. A database owner or
superuser can change the schema or disable triggers. Restrict database administration and
keep separately protected backups.

## Decisions the operator must make

Set recovery time and recovery point objectives, backup retention, an encrypted off-provider
destination and a restore-test schedule. Check that the provider's plan meets those
objectives. Give each person a separate account so that audit events identify the people
involved. Write the laboratory's record retention statement (Setup > Record retention): the
application never deletes records by itself, and the statement schedules nothing.

## Take a backup

Use PostgreSQL 17 client tools. Configure connection details using PostgreSQL service
definitions and a protected password file. The examples use service names `research_lims_source`
and `research_lims_restore`. Give the second service its own empty database on an isolated
instance. Confirm the database and host before running a restore.

Before the dump, point the application at the source database. Suspend writes and
schema changes while recording the [source counts](#verify-the-restore), saving the
inventories and taking the dump so they all describe the same records. Save each
inventory in a new file with the protected backup records.

```sh
python manage.py file_inventory > source-files.json
python manage.py trigger_inventory > source-triggers.jsonl
python manage.py specimen_inventory > source-specimens.json
python manage.py result_inventory > source-results.json
python manage.py transfer_inventory --include-events --include-row-links --include-specifications > source-transfers.json
```

Run these commands only as an authorized database operator. Check that each command
succeeded before taking the dump. Allow time to read every stored file.

- `file_inventory` checks all attachments and laboratory logos, including withdrawn
  files and earlier logos. PostgreSQL checks the byte count and SHA-256 checksum of
  each file. The command writes a count and a combined SHA-256 digest of record IDs
  and file checksums for each group. It omits file names and contents.
- `trigger_inventory` records the database triggers described below.
- `specimen_inventory` reads all manifests, specimens, arrival observations, custody events,
  discrepancies, storage units, boxes and current placements across all studies. It also
  covers retention rules, site withdrawal notices and their resolutions, disposition
  instructions, the containers each instruction covers, approvals and completed actions.
  Retained shipments include the pick lists, cancellations, dispatches with frozen manifests,
  recipient replies and follow-up decisions.
  It writes only a count and a combined SHA-256 digest for each table. Use the same
  application revision before and after the restore. Earlier inventories omit the new tables.
- `result_inventory` reads every result revision, repeat request, review decision and signature
  across all studies, including signatures on study decisions and sponsor handoffs. It writes only a
  count and a combined SHA-256 digest for each table. Use the same command version before
  and after a restore. Earlier versions omit signatures.
- `transfer_inventory` checks frozen sponsor files across all studies, including
  voided transfers. It writes the file count and a SHA-256 digest covering each
  transfer ID and file checksum. With `--include-events`, it also writes a count
  and a separate digest for all handoffs, voids and sponsor replies. With
  `--include-row-links`, it adds a row count and a digest of the links between
  transfer rows, results and earlier deliveries. With `--include-specifications`,
  it counts all specification versions and produces separate digests for the
  specifications and the preparation records. The inventory omits individual
  IDs, mappings, CSV contents, references and reasons.

```sh
pg_dump --dbname=service=research_lims_source --format=directory --jobs=4 --no-owner --file=clinical-research-lims.dump
```

Encrypt and copy the backup to its destination. Record the time, application revision and
database version.

## Restore into an isolated database

```sh
pg_restore --exit-on-error --no-owner --no-privileges --jobs=4 \
  --dbname=service=research_lims_restore clinical-research-lims.dump
```

Use a role with permission to create the objects in the empty database. Grant the application
role its usual privileges before testing. A provider's point-in-time recovery can also
supply an isolated restored database.

## Verify the restore

1. Start the same application revision with its database connection pointed at the restore.
   Keep outbound mail disabled. Run `python manage.py migrate --check`.
2. Compare these counts with the source summary taken while writes were suspended. An
   installation that captures additional business records can include their tables too.

   ```sql
   select 'accounts', count(*) from accounts_user
   union all select 'organizations', count(*) from clients_client
   union all select 'sites', count(*) from clients_clientsite
   union all select 'contacts', count(*) from clients_clientcontact
   union all select 'studies', count(*) from studies_study
   union all select 'closeout decisions', count(*) from studies_studycloseout
   union all select 'protocols', count(*) from studies_protocol
   union all select 'visits', count(*) from studies_visit
   union all select 'manifests', count(*) from specimens_shipment
   union all select 'specimens', count(*) from specimens_specimen
   union all select 'discrepancies', count(*) from specimens_discrepancy
   union all select 'test requests', count(*) from results_testrequest
   union all select 'request decisions', count(*) from results_requestdisposition
   union all select 'results', count(*) from results_result
   union all select 'decisions', count(*) from results_resultreview
   union all select 'transfers', count(*) from transfers_transfer
   union all select 'transfer rows', count(*) from transfers_transferrow
   union all select 'attachments', count(*) from attachments_attachment
   union all select 'audit events', count(*) from core_auditevent
   union all select 'access records', count(*) from core_accessrecord
   union all select 'sign-in history', count(*) from accounts_signinevent;
   ```
3. Compare attachments and laboratory logos with the inventory from the same backup.

   ```sh
   python manage.py file_inventory --check source-files.json
   ```

   The command repeats the size and checksum checks. Comparison with the source
   also detects missing or extra files and replacements with updated checksums.
   Investigate any nonzero exit status before using the restore. A match covers
   file contents and record IDs only. Check ownership and withdrawal history separately.
4. With the application still pointed at the isolated restore, compare its triggers
   with the inventory from the same backup.

   ```sh
   python manage.py trigger_inventory --check source-triggers.jsonl
   ```

   A difference or an unreadable inventory gives a nonzero exit status. To locate
   differences, run `python manage.py trigger_inventory > restored-triggers.jsonl`
   and `diff -u source-triggers.jsonl restored-triggers.jsonl`. Investigate each
   difference before using the restore.

   Each line identifies one non-internal trigger by schema, table and name. It gives
   the PostgreSQL firing mode (`O` for normal, `D` for disabled, `R` for replica only,
   `A` for always) and SHA-256 hashes of the trigger and its function definition.
   Temporary tables are excluded. Use matching PostgreSQL versions because PostgreSQL
   renders the definitions. A match only establishes agreement with the source.
   Check the source configuration and test the restored application separately.
5. Compare the sponsor transfer inventory with the source.

   ```sh
   python manage.py transfer_inventory --include-events --include-row-links --include-specifications --check source-transfers.json
   ```

   On both databases the command uses the original headings and rows to reproduce
   each CSV in memory and check its saved checksum. The comparison also catches
   missing or extra transfers and files that changed along with their checksums.
   The event digest covers each event ID, transfer ID, actor ID, action, recording
   time, prior delivery time, reference and reason.

   The row digest covers each row ID, transfer ID, position in the file, result ID
   and previous row ID, if any. A correction can lose its link to an earlier
   delivery while the frozen CSV stays identical. The row comparison detects that
   change. It does not verify the contents of the linked result or establish
   whether the sponsor received the file.

   A sponsor test code can change in a restored specification without changing
   the cells already saved in a file. The specification digest covers every version,
   even those with no files. It includes the specification and study IDs, version
   number, ordered columns, test code mapping, reason, creator ID and creation time.
   The preparation digest ties each transfer ID to its specification ID, preparer
   ID and preparation time. A match shows agreement with the source. Confirm the
   mapping with the sponsor separately.

   Use the same options on both databases. For an older inventory, omit any option
   you did not use before backup. Without options, only the files are checked.
   Investigate any nonzero exit status before using the restore.
6. Compare the result history with the inventory from the same backup.

   ```sh
   python manage.py result_inventory --check source-results.json
   ```

   A result recorded as 3.40 could appear as 3.4 after a change to its recorded
   precision. The result count and a frozen sponsor file could still match.
   This comparison checks both the stored number and its precision, along with
   the specimen link, revision, test, unit, QC status, reasons, decisions,
   record IDs, author and reviewer IDs and timestamps. It includes earlier
   revisions, returns, holds and results awaiting review. A match establishes
   agreement with the source. Check the linked specimens and accounts separately.
   Investigate any nonzero exit status before using the restore.
7. Compare specimen history with the inventory from the same backup.

   ```sh
   python manage.py specimen_inventory --check source-specimens.json
   ```

   An aliquot could point to a different parent after a restore even when
   every table has the expected row count. This comparison covers all stored
   fields in each inventoried table, including parent and visit IDs, dispatch and
   receipt details, custody locations and times, site replies, withdrawal dates,
   instruction references and destruction evidence. A match shows agreement with
   the source. Check linked participants, visits, protocol requirements and
   accounts separately. Investigate any nonzero exit status
   before using the restore.
8. Verify the restore serves `/ready/`. Sign in and open a known study. Check the
   visit's original version and the custody events on a specimen. If the source
   contains grouped tests, check their separate result and request decision histories.
   Compare a saved sponsor file's SHA-256 with its pre-backup digest. If the source
   includes a locked study, confirm that the restored copy shows the lock and its
   decision history. If a restored study protects results, verify its decision history
   and test protected result and file access with separate accounts with and without
   a current grant. Record the result of the drill.

## Recover production

For a bad application release, check whether the previous revision works with the current
schema before redeploying it. Restoring an older database discards newer writes.

For data loss, stop writes and retain the damaged database. Restore to a separate database,
verify it and reconcile records created since the backup with the laboratory. Switch the
application to the verified database. Keep the old copy for the laboratory's recovery and
retention requirements.

## Deploying study closeout

Apply migrations and finish upgrading every application instance before locking any study.
Wait for requests and study writes on older workers to finish. Then open a fresh **Study closeout**
checklist and review it before confirming the lock.

If a rollback would bring back a version that ignores study locks, pause study writes before
starting the rollback. Keep writes paused until every instance enforces locks again.
See the [study closeout workflow](workflows.md#close-a-study).

## Deploying kit tracing

Pause specimen dispatch, receipt, discrepancy decisions, kit shipments and label printing
while applying studies migration 0012 and specimens migration 0007. Resume after all older
requests and workers have finished. Earlier versions cannot enforce kit holds or recognize
used kits. Existing studies start with the kit requirement off. The laboratory can turn it
on once per study. The setting takes effect at receipt, including items already in transit.

After the first link or activation, keep the migrated schema and pause affected work if
you roll back. Reconcile kit usage, receipts and open queries before resuming with a
version that supports tracing.

## Deploying storage locations

Apply the specimens migration and wait for every older worker and request to finish before
recording the first placement. Older workers can record a custody transfer without freeing
the storage position. If you roll back to older code, pause custody changes until every
worker supports storage again. Keep the migrated schema and compare specimen inventories
with the same application version on both sides of a restore.

## Deploying retention and disposition

Apply specimens migration 0008 and portalresearch migration 0001. Let older requests
and workers finish before recording instructions or notices. Older versions can start
analysis or move a container without checking its disposition history. If you roll back,
keep the migrated schema and pause specimen changes, result entry and imports until
every worker supports disposition again.

Apply specimens migration 0009 before packing retained shipments. Replace older
workers first. They can record individual disposition for a container that a
shipment reserves. Pause disposition if rolling back to an earlier version, keep
the shipment tables and generate a fresh specimen inventory after upgrading.

## Deploying alert limits

Apply studies migration 0013 and results migration 0011. Finish replacing older workers
and let their requests finish before [setting alert limits](workflows.md#record-site-notification-for-an-alert-value).
Older workers can save results without checking the limits and lock studies with unresolved
alerts. Reopen pending result forms and preview CSV and instrument files again.
Earlier revisions keep their original history and do not generate alerts.

Keep the migrated schema after recording limits. If recovery requires older code, pause
result entry, imports and closeout until every worker supports alerts again.

## Deploying repeat analysis

Apply the results migration and retire all older workers before requesting a repeat
or adding a repeat count to a sponsor specification. Reopen pending result forms.
Existing measurements belong to observation 1 and keep their original revisions.
Once a repeat exists, keep the migrated schema. During recovery, keep result and
transfer work offline until every worker understands the reviewer's selection.
Older versions can report the last entry instead of the chosen observation.

## Deploying result masking

1. Back up the deployment. Apply the accounts and studies migrations. Replace every
   application instance with the version that enforces masking, including workers. Wait
   for older processes and their requests to finish before enabling masking management.
   The upgrade leaves existing studies without protected tests.
2. Review the laboratory's access policy and earlier disclosures. Designate a study manager
   or laboratory supervisor with current study scope. Give the masking capability through
   the deployment owner's account console. Designate a second authorized manager if
   continuity or a separate approver is needed. Plan named access for entry, independent
   review and sponsor work before protecting the first code.
3. Test the [masking workflow](workflows.md#mask-selected-study-results) with synthetic
   records and separate accounts. On the first protected study, verify that an account
   with access to **Results** for the study can still check test status without a grant.
   Verify that protected results, INS1 history and sponsor archives require a grant.
   For authorized staff, check a known archive against its original digest.

For each sponsor preview left open across the upgrade, go to **Sponsor transfers**,
select the study and check the latest rows before choosing **Prepare transfer**.
The new confirmation checks the study's masking settings and current grant, so fresh previews
are required even for studies without protected tests. For a transfer already prepared,
use the saved batch or archive with its frozen rows and file bytes. The usual access and
file checks apply.

For the upgrade that introduces masking alone, check an open result CSV or INS1 preview
again if the study now protects a test. On an unprotected study, a preview can still be
confirmed within its usual expiry if the rows remain eligible. If you are also deploying
multi-test containers, check every pending import preview again. Follow the
[multi-test upgrade procedure](#deploying-multi-test-containers).

Once any test is protected, older application versions can expose protected results and
whole files. If recovery involves an older version, take all application traffic offline,
including reads and downloads. Keep it offline until every running instance enforces
masking against the retained decisions. Preserve the migrations and decision history.

### Continuity on locked studies

If an approver leaves, grants they approved stay in effect for recipients who remain
eligible. If a locked study has no active masking manager, the deployment owner can use
the account console to give **Can manage study result masking** to an active personal
account with the **Administrator** role. The role provides study scope without a study
assignment. The designated administrator can revoke access during the lock. Reading
protected results still requires a separate named grant. Fresh grants require an open study.

## Deploying multi-test containers

1. Back up the database and rehearse the migration on an isolated copy. Measure how long
   the result revision index build holds its lock and plan a maintenance window.
2. Migrate with `python manage.py migrate`. Studies migration `0008_requirement_container`
   adds support for protocol container groups. Results migration `0005_test_requests` adds request and decision
   records and creates requests for newly recorded expected containers. Results migration
   `0006_backfill_requests` fills one request per earlier expected container and checks
   the historical matches. If it stops on a mismatch, investigate the visit plan,
   specimen type, test code, unit or result format before retrying. Preserve the
   original history. Migration `0007_request_revisions` builds a uniqueness constraint
   for revisions by container and test before retiring the old per-container constraint.
3. Finish replacing older application processes, including readers, writers and workers,
   before saving any groups or closing requests. Earlier application versions only
   understand single-test containers. Review the sponsor's study scope and handling of
   repeated barcodes, per-test correction references and separate absence reporting.
   See [Sponsor rows for shared barcodes](exchanges.md#sponsor-rows-for-shared-barcodes).
4. Check every pending ordinary result CSV and INS1 preview again, including previews on
   unprotected single-test studies. The upgrade expires them all. Open a fresh
   **Study closeout** checklist before confirming a lock. Existing specimen and result
   IDs, decision histories, saved INS1 receipts and frozen sponsor archives are
   preserved. Keep the original uploaded files in the agreed protected archive.

Reverse the migrations only offline before using grouping or recording request decisions,
while the stored history still fits the single-test model. The reverse migration refuses
grouped schedules, request decision history or incompatible revisions. Once the feature
is in use, retain the migrations and records and recover on a version that understands
them. Continue to enforce [study locking](#deploying-study-closeout) and
[result masking](#deploying-result-masking) during recovery.

## Security settings

Setup > Security settings shows administrators the values this deployment runs with, among them
the session limits, the failed sign-in limit, `SECURE_HSTS_SECONDS`, `CONTENT_SECURITY_POLICY` and
whether email sign-in codes are available. Administrators set the session limits, the second-factor
rule, confirmation before revealing patient information and result signatures on that page.
Change deployment settings on the host. The Patient information group is reserved for
direct identifiers. Study access uses assignments and site grants. The page compares
the configuration files as they were when the application started, so restart the application
after changing them, and do not replace them while it starts or runs. Bytecode compiled in
unchecked-hash mode is not compared with its source, so do not ship the configuration that way.
The [safeguards reference](safeguards.md) separates what the application does from what stays
with the laboratory and its host.

### Requiring signatures on result releases

Apply the migrations and finish upgrading every application process before enabling
**Result signatures**. If it is already on, the upgrade extends it to study locks,
reopenings and sponsor handoffs, including prior deliveries. Tell staff before
upgrading. Pause affected decisions during a rolling upgrade or rollback until
every process enforces the same rule.

A new laboratory starts with signatures off. The synthetic demo starts with them on.
Select **Edit** in **Result signatures**, choose whether to require a signature, enter a
reason and confirm your identity if prompted. The change appears in **History** and
applies to new decisions in all studies. Each release (including corrections),
lock, reopening and handoff requires a fresh password entry. Earlier decisions
keep their original signature status.

## Marking a password as compromised

A superuser marks a password as compromised in the admin console. The mark ends the account's
sessions and the password no longer signs the account in on its own; the person must choose a new
password. Server processes of an earlier release neither enforce nor lift a mark: while a
deployment is still replacing processes, or after rolling back, mark passwords only once every
process runs the current release, check open marks after a rollback, and for an urgent case clear
Active on the account until the deployment has finished. Removing a password hasher from
`PASSWORD_HASHERS` that a mark's stored hash uses stops that password being refused as a new one;
Security settings then reports the setting as changed.

Review [API tokens](api.md) as a separate step. Neither a compromised password mark,
a password reset nor signing out ends a token. In an account incident, deactivate the
account to suspend its access, then revoke affected tokens before restoring access.
Check for tokens issued by the affected account as well. After restoring a backup,
review revocations made since the backup before reopening the API.

## Sign-in history

Each account's sign-ins, sign-outs and refused or failed attempts are kept in the table
`accounts_signinevent`. Database triggers write each session's sign-in and sign-out and refuse to
change or delete an entry. Refusals by the failed sign-in limit add at most one entry a minute for
each account, step and address, so a flood of refused attempts does not add a row each. A wrong
password or code that is checked adds one entry to the history of the account it is recorded for
(at sign-in, a wrong password whose name matches no account, or several, adds none; on
re-authentication it belongs to the signed-in person). At sign-in the failed sign-in limit bounds
the passwords and the second factor's codes checked, and each emailed sign-in allows a few wrong
codes in all, resends included; the account menu's Change password has a limit of its own (five a
minute for each account), and the admin console's own Change password has none. Entries are kept,
with no retention period and no setting to remove them; accounts are deactivated, not deleted, and
an account deleted by other means leaves its history in place, under its id. Do not delete
accounts: if one were deleted and the account id sequence then reset (Django's `loaddata` does),
a new account could be given the deleted one's id and would list its entries. The browser and
address recorded are those the request reported; the address follows
`ALLAUTH_TRUSTED_PROXY_COUNT` or `ALLAUTH_TRUSTED_CLIENT_IP_HEADER` (see below), so behind a proxy
without either, every entry shows the proxy's address. Each person reads their own entries of the
last 90 days, at most 100, on Sign-in history.

## Access records

The table `core_accessrecord` holds one row for each sensitive read that feature pages note
(`core.access`): the account, the capacity (laboratory staff or client portal), what kind of read
(a record opened, its change history, who opened it, or a file downloaded), the record's model
label and id, the request ID and the time, never what was shown. Opening a study record, site manifest or result detail and
downloading a sponsor file are examples. A trigger refuses to change or delete a row. Records are kept with no retention period and no setting to remove them. Every file
download (`attachments:download`) writes one; this release has no page that lists the rows. If a
record cannot be written (the database refuses the insert), the page is not sent and the request
fails with a server error, logged by `research_lims.request` with its request ID. Change events
(`core_auditevent.request_ref`) keep the same request ID.

This release sends no Django error report: `config/logging.py` replaces Django's handlers,
including the one that mails `ADMINS`, and with `DEBUG` off the error page shows nothing of the
request. A deployment that adds a mail handler or another reporter of Django's error report gets
the request's posted values, the names of uploaded files and the variables of the code that
failed, which can include personal data of staff and clients as well as sensitive study data. A password asked for again and a
sign-in's credentials are hidden from such a report in this application's own code, but Django's
sign-in passes the password to its authentication backend as an argument its report filter does
not hide.

## Sign-in limits behind a proxy

Failed sign-ins, password resets and sign-in code requests are rate limited. By default the
address is the connecting peer. If a proxy serves everyone, requests can share one
per-address limit. Set `ALLAUTH_TRUSTED_PROXY_COUNT` to the number of trusted proxies
appending to `X-Forwarded-For`, or set `ALLAUTH_TRUSTED_CLIENT_IP_HEADER` to a header
your platform overwrites with the visitor's address. Verify the selected value from a known
client. Make sure visitors cannot supply that value themselves. The counters are kept in the
database table `research_lims_cache`, which a migration creates, so every worker and instance shares
them. Their keys are HMACs made with `SECRET_KEY`: the table holds no name or address, and
rotating the key starts every count afresh. Every write or deletion removes the entries that have
expired, and none is removed to make room; an expired entry stays until the cache is next
written, which a sign-in attempt does and opening a page does not. A completed sign-in with a
second factor, and a password reset, clear the failures counted for their network address, and
the reset those counted for the account's email addresses. Replacing `CACHES` with a per-process
cache would give each worker its own counters again, and the Security settings page would say the
configuration changed. The same setting chooses the address recorded for each session at sign-in
and shown on Where you are signed in, and for each entry of the sign-in history; without it, every
session shows the proxy's address.

## Browser security headers

The default Content Security Policy restricts resources to the application's origin.
The Permissions Policy disables camera, microphone, geolocation, payment and USB access.
`CONTENT_SECURITY_POLICY` replaces the entire policy. Review any replacement before deployment.

## Request size

The application rejects declared bodies larger than `MAX_REQUEST_BODY_BYTES` (12 MiB
by default). Configure a body-size limit at the reverse proxy to cover requests without
a declared length. Stored files are also checked for type, count and size in the application.

## HTTPS policy

With `DEBUG=false`, HTTP redirects to HTTPS and cookies are secure. The default
`SECURE_HSTS_SECONDS` is one hour. Increase it once every applicable host works over HTTPS.
Enable `SECURE_HSTS_INCLUDE_SUBDOMAINS` only if all subdomains support HTTPS.

## Kit shipment follow-up

Set `KIT_CONFIRMATION_DAYS` to a positive whole number of days. By default, the
**Confirmation overdue** filter on **Kit shipments** lists unconfirmed shipments once
14 days have passed since dispatch. This queue works without email or scheduled jobs.

## Email

Production mail is disabled until configured, and the configuration is provider-neutral: set
the SMTP values in [.env.example](../.env.example) and verify delivery with a test account.
Store credentials in the host's secret settings. Set `PUBLIC_URL` to the external HTTPS origin
so sign-in links reach the correct deployment. "Email me a sign-in code" and password reset by
email are offered only once a real `EMAIL_BACKEND` is set.

The LIMS sends no study data by email. To email named site recipients when the laboratory
releases a correction, set `SITE_CORRECTION_EMAILS=true` on the web service and the scheduled
jobs. The default is off. The message says only that there are corrected results to review and
links to sign-in. Each attempt checks that the account can still see the correction and has
yet to mark it as seen. Turning this setting off stops pending reminders at their next attempt.
Recipients can review corrections in the portal with or without email.

To notify site accounts when staff send kits, set `KIT_SHIPMENT_EMAILS=true` on the web
service and scheduled jobs. The default is off. Accounts with current access to the site
receive a message that a kit shipment is on its way and a sign-in link. Each attempt checks
the setting, the account's current access and whether the site has already confirmed receipt.
The message excludes shipment references, addresses and study details.

Account security notices cover changes to sign-in factors (an authenticator added
or removed, new recovery codes, a password marked as compromised). Each names the laboratory, the
username, what changed and when, never a code or secret.

The outbox records each notice with the change and sends it after the change commits.
An SMTP failure leaves the change in place. The scheduled jobs retry the notice.
The `research_lims.notifications` logger records each failed attempt
with the notice id, the recipient's account id and the error's class, never an address or the
server's message. Administrators see failed notices and those waiting to be retried on the
Scheduled jobs page. With `EMAIL_BACKEND` set to the dummy backend, notices are recorded as not
sent and are never sent later, even after mail is configured. `EMAIL_TIMEOUT` (10 seconds by
default) bounds how long a send waits for the mail server. The attempt right after a change stops
at the first notice the server does not take, and once one timeout has been spent, so a slow
server delays a save by about one timeout, and the rest wait for the scheduled jobs. A run of
`send_notices` stops after three failed sends in a row and leaves the rest for the next run.

## Scheduled jobs

Run `python manage.py run_scheduled_jobs` every five minutes from the host's scheduler, with the
same image, settings and database as the web service. One run sends waiting email notices and
retries those that could not be sent (`send_notices`), and removes typing kept across a sign-out
once 24 hours have passed since that sign-out (`remove_kept_typing`). Without it, notices are
still sent once right after each change, and kept typing is no longer given back after its 24
hours but stays in the database until a run removes it. Feature work adds its periodic jobs to
`jobs/registry.py`.

- Overlap is safe: a run that starts while another holds the lock prints that nothing was done and
  exits normally.
- A failed job exits with an error status, so the scheduler can alert. The `research_lims.jobs`
  logger records each job's counts and any error's class and frames.
- The Scheduled jobs page (Setup) shows each job's last run and warns when no run started in the
  last 30 minutes. It has no settings.
- Use `--job <name>` to run one job by hand, for example `--job send_notices`.

On Render, a cron job with the web service's image works: schedule `*/5 * * * *`, command
`python manage.py run_scheduled_jobs`, and the web service's `DATABASE_URL`, `SECRET_KEY`,
`TIME_ZONE` and mail settings. It is a separate paid service that `render.yaml` does not create.
Deploy it from the same release as the web service.

## Logs

`research_lims.request` records the generated request ID, HTTP method, matched route, status
and duration. Use the `X-Request-ID` response header to correlate an error. Change events
(`core_auditevent.request_ref`) and access records (`core_accessrecord.request_ref`) keep the same
ID, so a log line can be matched with what that request changed or read.
`research_lims.signin` records sign-ins, failures, explicit sign-outs and sessions ended by the
session limits (`signout.inactivity`, `signout.maximum`), a deactivation (`signout.deactivated`),
a new password (`signout.new_password`), the person from another of their sessions
(`signout.signed_out_elsewhere`), a superuser (`signout.administrator`) and a password marked as
compromised (`signout.password_compromised`). Treat usernames as personal data. Set access and
retention limits for platform and proxy logs too. Keep credentials, bodies, URLs carrying tokens
and coded study data out of operational logs. The request log and the
sign-in log hold no path, query string, body or form value.

## Release checks

Validate the image that will actually run, including its dependencies and configuration.
An image built later from the same Dockerfile can include newer operating-system packages.
Verify a successful `full-result` for the current [release candidate](../.github/workflows/checks.yml)
on the PR into `main` before publishing. Follow the
[contributor guide](../CONTRIBUTING.md#packaging-and-publication) for the local trial.

## Public demonstration

Use a dedicated deployment with synthetic data: the seed creates "Example Clinical Research Laboratory",
two studies with coded participants, one ready for closeout without enrollment,
staff accounts and two portal accounts. Never put a real
patient record or a real clinical research report on a demonstration. To display shared sign-in credentials,
run `seed_demo --announce-accounts` with a public `DEMO_PASSWORD` and a different,
private `DEMO_ADMIN_PASSWORD`. The seed checks that announced accounts have the expected
permissions, organization and site access. It publishes credentials only when it can verify
that the demonstration was initialized from an empty database.

For a scheduled reset, set `ALLOW_DEMO_RESET=true` **only on the demonstration reset job**.
The reset (`reset_demo --noinput --announce-accounts`) erases application records, including
sessions, sign-in history, audit history and access records, and reseeds in one transaction. It
requires an empty or sealed demonstration database and matching migrations. A laboratory
initialized with `setup_lab` is ineligible. `DEMO_RESET_NOTE` is the last sentence of the sign-in
page announcement.

`render.demo.yaml` defines an optional paid cron job (`openbga-clinical-research-lims-demo-reset`) for
an existing demonstration web service and database. The job shares their source revision,
database connection and signing key. Set both demo passwords when configuring it. Its default
schedule is 08:00 UTC daily. Change the schedule and the public reset notice together. The regular
`render.yaml` deploy button creates no reset job.

The project's public demonstration follows `develop` on both Render services. Each commit is
deployed automatically once its GitHub checks pass (on `develop`, the secret scan and the
`deploy check`, which builds the image, migrates a fresh database, runs the reset command and
checks health and readiness; a failure keeps the demonstration on its last good commit). This is set
on the Render services, not in the checked-in Blueprints, which stay on `main` with automatic
deploys off for laboratories. The web service applies migrations before it serves the new
commit, and the reset job refuses a schema from another commit, so keep both services on the
same branch and deploy trigger. New seed data appears on the next successful reset; run the
reset job once to see it sooner.

With automatic deploys off, deploy the same approved commit to the web service and the reset
job. Deploy the web service first so it applies migrations. Confirm the database is ready
before running the reset job.
