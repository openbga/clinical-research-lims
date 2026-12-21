# OpenBGA Clinical Research LIMS

[Try the live demo](https://openbga-clinical-research-lims.onrender.com/) · [Product tour](https://openbga.github.io/clinical-research-lims/) · [Roadmap](https://openbga.github.io/clinical-research-lims/roadmap/) · [Install](#try-it-with-docker)

OpenBGA Clinical Research LIMS is open-source laboratory information management software
for central laboratories, research hospitals and contract research organizations running
multi-site studies. It connects the protocol schedule to the containers a site sends, the
results a second person releases and the file a sponsor receives.

A laboratory can use it to answer a specific question. For a coded visit, which expected
specimen never arrived, who followed up with the site, and did any result from it reach
a sponsor file?

![A synthetic shipment being checked against its visit plan](website/assets/shots/reconciliation-1440.webp)

## What you can do

| Task | What the application records |
| --- | --- |
| Set up a study | Staff assignments and site codes, published protocol versions, visit windows and one or more requested tests per expected container. An amendment leaves scheduled visits linked to their original version. |
| Coordinate with investigator sites | Coded participant visits, dispatch manifests with optional collection time, missing items and site replies to queries. Named recipients can [read released results](docs/workflows.md#share-released-results-with-sites) for selected tests at their sites. |
| Reconcile receipt | Expected, declared and received containers side by side, barcode history, holds, discrepancy owners, custody and child aliquots. |
| Review results | Exact decimals, short qualitative observations and codes from the published protocol. Preview a CSV of up to 100 first results for one study. QC holds prevent release. An independent account reviews each release. Eligible requests can be closed with a reason. |
| Mask selected results | An authorized manager chooses local test codes for a study and grants access to named staff. Staff who already have access to **Results** for the study can still see test status. See [Result masking](docs/workflows.md#mask-selected-study-results). |
| Deliver to a sponsor | Versioned CSV headings and test codes, frozen batches, file checksums and handoff references. Compare an incoming acknowledgement with the delivered rows and follow up on findings. Record the batch response separately. Reissues link to the previous file. |
| Try a file exchange | Import first observations with an instrument receipt, download a frozen EDC package and compare the reply. Try both [synthetic file agreements](docs/exchanges.md) locally. |
| Close a study | Outstanding work across visits, discrepancies, results and sponsor transfers. Attributed decisions preserve the reason for locking and the approval reference for reopening. |

Use participant codes only. Keep names, re-identification keys and treatment allocations outside
this system. The [scope](docs/product.md) explains the limits, including direct electronic data
capture (EDC) connections. Staff can [define kits for visits](docs/workflows.md#define-a-visit-kit).
They can also [assemble and check batches](docs/workflows.md#assemble-and-check-kits) and
[send kits to sites](docs/workflows.md#send-kits-to-study-sites). Sites confirm receipt
in the portal. Evaluate the
[safeguards](docs/safeguards.md) and validate the intended use before relying on it for a study.

## Interface languages

Use the language menu at sign-in or in the top bar of the staff workspace or site portal.
Choose **English**, **Español**, **Deutsch** or **Français**. A cookie remembers your choice
in that browser for up to a year, including across sign-ins. With no saved choice, the
application uses a supported language from the browser's preferences or defaults to English.
Any message or page guide without a translation appears in English. If you have unsaved
entries, the form stays open and the next page uses the new language.

Use `YYYY-MM-DD` for dates and a decimal point for values such as `6.250` in every language.
Times use the laboratory's time zone. Study codes, barcodes and other stored values keep
their original text. Sponsor CSV headings and codes follow the study's mapping, and a
prepared file downloads with identical bytes in every language.

## Hosted demo

Choose a **Demo account** on the [sign-in page](https://openbga-clinical-research-lims.onrender.com/)
and select **Sign in**. The public database is shared. Use invented records only.
The reset runs every day at 08:00 UTC and removes changes, including signed-in sessions.

Start as **Laboratory supervisor**. Open **AURORA-01** and compare its published schedules.
In **Specimens**, find `AUR-006-A` and open the reconciliation for `MAN-AUR-006`. Compare what
the site declared with what the laboratory received. Then open **Sponsor transfers** to see
why a delivered file needs a replacement. The [walkthrough](docs/workflows.md) has examples
for the other roles.

The project website on GitHub Pages uses the OpenBGA Plausible analytics script. The LIMS
application and its demo do not embed the website tracker.

## Try it with Docker

With Docker Compose installed, run these commands in Bash or Zsh. The application and
PostgreSQL listen on your machine's loopback interface. This configuration is for evaluation.

```sh
git clone --branch main https://github.com/openbga/clinical-research-lims.git
cd clinical-research-lims
docker compose --profile app up --build --wait
# Type a password of at least 15 characters, not a common or predictable one, and press Enter.
read -rs DEMO_PASSWORD
export DEMO_PASSWORD
docker compose --profile app exec -e DEMO_PASSWORD web python manage.py seed_demo
unset DEMO_PASSWORD
```

Open <http://127.0.0.1:8000> and use the password you chose. The seed preserves existing records
and passwords on repeat runs. A local seed uses that password for the administrator too unless
you provide a separate `DEMO_ADMIN_PASSWORD`. Public announcements require distinct passwords.

| Account | Where to start |
| --- | --- |
| `demo_supervisor` | Dashboard, all assigned-study queues and client directory |
| `demo_study_manager` | Study setup, protocol versions, participant registration and visits |
| `demo_client` | Visits, dispatch and released MX1 results at Example Dermatology Associates |
| `demo_client_site` | Portal access limited to one site of Example Community Hospital |
| `demo_client_services` | Receipt, discrepancies, custody and site contacts |
| `demo_analyst` | Result entry, CSV import and returned results |
| `demo_reviewer` | Review a result or an amendment entered by another account |
| `demo_data_manager` | Sponsor CSV layouts, handoffs, acknowledgement comparisons and batch responses |
| `demo_billing` | Read the directory and laboratory profile |
| `demo_admin` | Laboratory setup and security settings. Excluded from the public account list. |

Stop the trial with `docker compose --profile app down`. Its database stays in a named volume.

## Local development

Install Python 3.14, uv and PostgreSQL 17, or run PostgreSQL with the included Compose file.
For development, work from the `develop` branch of your clone:

```sh
uv sync --frozen
docker compose up --wait db
export DEBUG=true
export DATABASE_URL=postgresql://research_lims:research_lims@127.0.0.1:55435/research_lims
uv run python manage.py migrate
uv run python manage.py collectstatic --noinput
uv run python manage.py runserver 127.0.0.1:8000
```

To load the same synthetic records, export a private `DEMO_PASSWORD` in a second terminal with
the same development settings, then run `uv run python manage.py seed_demo`. For a blank
laboratory, follow the setup below instead. Test commands are in the
[contributor guide](CONTRIBUTING.md#verify-your-change).

## Set up your laboratory

On a fresh PostgreSQL database, export the deployment settings from your secret manager or
process environment. Set `DEBUG=false`, a random `SECRET_KEY`, `DATABASE_URL`, `TIME_ZONE`
and your HTTPS host and origin. See [.env.example](.env.example) for setting names. Django
reads environment variables directly. Run these commands with the application's Python:

```sh
python manage.py migrate --noinput
python manage.py collectstatic --noinput
python manage.py setup_lab --lab-name "Your Lab Name" \
  --admin-username owner --admin-email owner@yourlab.example
```

The command prompts privately for the first administrator's password, which needs at least 15
characters and must not be a common or predictable password. For unattended setup, supply
`SETUP_ADMIN_PASSWORD` in the environment. Sign in at `/accounts/login/` and open
**Accounts & roles** to create staff accounts. The deployment owner can open **Users** and select **Add**. Assign a
laboratory role to each staff member. Leave Client organization, Staff status and Superuser
status unset for ordinary staff. The Administrator role by itself does not open this console.
Use **View site** to return to the application. Set the second-factor policy in **Security
settings**.

Under **Setup**, review the laboratory profile and security settings. Create client
organizations and sites as an administrator, supervisor or accessioning staff member.
A study manager can start a study, add its site codes and assign
staff to the study. A role alone does not assign a study to that person. Give each portal
account the narrowest appropriate organization or site grant. Open **Help** on a page to see
its fields and actions.

## Deploy to Render

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/openbga/clinical-research-lims/tree/main)

The [Blueprint](render.yaml) creates a paid Docker web service and PostgreSQL 17 database.
Review the estimate in your own Render account before creating them. It generates the secret
key, connects the database, collects static assets during the build and runs migrations before
deploying. Automatic deploys are off. In the web service shell, run the `setup_lab` command
above to create the first administrator.

Render's assigned HTTPS hostname is configured automatically. For a custom domain, set
`ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`. Configure SMTP to enable password-reset and sign-in
email. To retry notices and remove kept typing on time, run
`python manage.py run_scheduled_jobs` every few minutes, for example from a Render cron job
([Scheduled jobs](docs/operations.md#scheduled-jobs)). The process and database health endpoints
are `/health/` and `/ready/`. Back up PostgreSQL and test a restore before storing study records. For the separate, destructive demo reset job, see [Public demonstration](docs/operations.md#public-demonstration).

Before using these features, follow the upgrade and recovery procedures for
[result masking](docs/operations.md#deploying-result-masking) and
[multi-test containers](docs/operations.md#deploying-multi-test-containers).

## Documentation

| Guide | Contents |
| --- | --- |
| [Product scope](docs/product.md) | Intended users, supported records, design sources and limits |
| [Workflows](docs/workflows.md) | Demo exercises for study, laboratory and site staff |
| [Read-only API](docs/api.md) | Personal tokens, study visits and expected containers, with an example JSON response |
| [File exchanges](docs/exchanges.md) | Synthetic instrument and EDC exercises and an offline sponsor mapping example for maintainers |
| [Roadmap](docs/roadmap.md) | Available features and proposed work |
| [Operations](docs/operations.md) | Hosting, backup, restore, mail and the daily demo reset |
| [Safeguards](docs/safeguards.md) | Record access, accountability, deployment responsibilities and limitations |
| [Architecture](docs/architecture.md) | App boundaries, transactions and data integrity |
| [UI standards](docs/ui-standards.md) | Interface conventions and phone support |

## Contributing

Start with the [contributor guide](CONTRIBUTING.md) and [Code of Conduct](CODE_OF_CONDUCT.md).
Report security concerns privately using the [security policy](SECURITY.md).

## Project and support

This project is part of [OpenBGA](https://github.com/openbga), maintained by
[BGASoft](https://bgasoft.com/). Community issues and pull requests are welcome.
Maintainers respond on a best-effort basis. Contact BGASoft for
[implementation or support](https://bgasoft.com/services/open-source-support/).

## Licence

Copyright (C) 2026 BGASoft Inc. and OpenBGA contributors.

OpenBGA Clinical Research LIMS is free to use, with no licence fee and no per-user pricing. Its source is
published under the GNU Affero General Public License version 3 only (AGPL-3.0-only), so anyone
may use, study, change and share it under that licence. BGASoft offers optional paid
[hosting](https://bgasoft.com/openbga/) and
[support and implementation](https://bgasoft.com/services/open-source-support/).

If you deploy a modified version, set `SOURCE_CODE_URL` to the corresponding source so users
can reach it from the application's footer. The trademark notice and bundled component licences accompany the
software. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [Third-party notices](THIRD_PARTY_NOTICES.md).
