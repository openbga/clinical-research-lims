# OpenBGA Clinical Research LIMS

Start with [Contributing](CONTRIBUTING.md), the [product scope](docs/product.md),
the [architecture](docs/architecture.md), the [safeguards](docs/safeguards.md) and the source and
tests for the change. One deployment serves one laboratory and its client organizations.

## Rules

1. Document the behaviour a laboratory can rely on. Use synthetic examples: invented
   laboratories, client organizations, investigator sites, participant codes and results. No real records and no
   real clinical research report, not even a published sample. The deploying laboratory sets its own
   policies. The software never claims to make a laboratory accredited, certified, compliant or
   validated, and it is not presented as a medical device. Retain the project name, licence and
   notices.
2. Use the existing Django and PostgreSQL conventions. Keep policy in the domain code and
   interface behaviour in views, forms and templates.
3. Keep history attributable and append-only. Corrections record a reason. Use Decimal and
   PostgreSQL numeric for quantities that require exact values.
4. Authorize each server-side read and mutation, including role, capability, organization
   and site scope. Recheck concurrent changes and commit mutations with their audit events.
5. Work only with coded study identifiers. Keep the re-identification key outside this application.
   Never collect direct identifiers, treatment assignments or identifying details in comments.
   Keep study information out of email, logs and browser drafts. Use explicit role and study
   assignments, and the current site grant for portal operations. [Safeguards](docs/safeguards.md)
   describes the boundaries of this release.
6. Do not ship licensed terminology, assay manuals, clinical data standards or forms that
   require a licence. Use invented codes in examples and tests.
7. Build for laboratories anywhere. Do not hard-code a US-only
   identifier, payer, code set, date or name format. Addresses are free text with a state,
   province or region.
8. Follow the [interface standards](docs/ui-standards.md) for accessible pages at phone and
   desktop widths. Preserve input and keyboard focus, and handle validation and empty states.
9. Everything committed is public. Keep secrets, operational logs, uploads, dumps, real
   laboratory records, and customer and vendor names out of Git. Competitor and market notes
   stay outside the repository.
10. Coordinate changes to shared files, migrations and lockfiles. Preserve other contributors'
    work and keep pull requests focused.
11. Use the repository's [contributor guides](.agents/skills/) when changing pages, their
    operator help, the changelog or release checks, and the [rules](.agents/rules/) for backend
    and front-end code.
12. Update the affected operator help under docs/pages/ when a field, action, permission or
    workflow changes. Record observable changes in changelog.d/ and regenerate CHANGELOG.md.

## Commands

Python 3.14 through uv, Django 5.2 and PostgreSQL 17. Export `DEBUG=true` and a local
`DATABASE_URL` first (see [Local development](README.md#local-development)).

| Task | Command |
| --- | --- |
| Install | `uv sync --frozen` |
| Run PostgreSQL | `docker compose up --wait db` |
| Migrate, collect static files, run | `uv run python manage.py migrate`, `collectstatic --noinput`, `runserver 127.0.0.1:8000` |
| Load the synthetic demo | `uv run python manage.py seed_demo` (with a private `DEMO_PASSWORD`) |
| Release notes | `uv run python manage.py changelog`, and `changelog --check` |

## Checks

Run these before a pull request. CONTRIBUTING.md has the full list, the browser journeys and local packaging checks.

```sh
uv run ruff check .
uv run ruff format --check .
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
uv run python manage.py changelog --check
uv run python manage.py collectstatic --noinput
uv run pytest tests/test_dockerignore.py  # Add affected test files to this command.
```

Use PostgreSQL for authorization, concurrency and history tests. Collect static assets before
template and browser tests. Run the affected tests and browser journeys locally. Record the
tested revision, commands and results on the PR. Review can proceed while CI runs. Reuse
passing results when inputs are unchanged. Keep work in draft until ready for broader testing.

Before merging, check the latest ready revision. Require `quick` and all selected jobs, including
`full-result` when full verification was selected. Coordinate one full run for the integrated
release candidate across projects. Do not dispatch full suites for routine feature branches.
Follow [Contributing](CONTRIBUTING.md#github-checks) before release.

## Delivery

`main` is the only long-lived branch and Render runs the approved release from it. Branch from `main`, keep a change
focused and open a pull request against `main`. There is no `develop` or release branch. A change
that users, deployers or integrators can observe adds a `changelog.d/` entry.

## Extending the product

The [roadmap](docs/roadmap.md) separates released features from future work. Keep setup in
`studies`, custody and exceptions in `specimens`, independent decisions in `results` and
sponsor deliveries in `transfers`. Site staff reach the same services through `portalresearch`.
No collection kit inventory, assembly or distribution in this release.

| Need | Where |
| --- | --- |
| A role or an explicit capability | `accounts/roles.py` (`ROLES`, `ROLE_LABELS`, `CAPABILITIES`), with a migration for a new capability's permission |
| Who may change a feature's records | `<app>/permissions.py`, checked again in the service |
| A file on a record | `attachments/owners.py` |
| A periodic job or an email notice topic | `jobs/registry.py` |
| A sidebar item, section or portal item | `core/templatetags/navigation.py` |
| A sensitive read | `core.access.note`, once access is decided and the read is made |
| An assigned study or site | `studies.permissions.staff_studies` and `studies.permissions.portal_visits` |
| Page help | `docs/pages/<app>/<page>.json`, written from the page's source |
| A change history entry | `core.audit.record_event` in the transaction of the change |

Read `.agents/rules/backend.md` and `.agents/rules/frontend.md` before adding code, and
[Architecture](docs/architecture.md) for how the pieces fit.
