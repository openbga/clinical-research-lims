# Contributing to OpenBGA Clinical Research LIMS

Use invented names and codes for all study examples and screenshots. Never commit personal
data, real reports or credentials. The [Code of Conduct](CODE_OF_CONDUCT.md) applies.
Report security concerns privately via the [security policy](SECURITY.md).

## Before you start

Check the [scope](docs/product.md), [architecture](docs/architecture.md) and [roadmap](docs/roadmap.md).
Branch from `main` and open the pull request against `main`. Discuss a change to the data model
or a new dependency with maintainers.

## Making a change

- Keep decisions in the domain service. Authorize the acting account, the role and the record's
  study or site on the server. Recheck concurrent changes and record an audit event in the same
  transaction. Keep published protocols and delivered files traceable.
- Use exact decimals for results. Show a changed value as a revision with a reason.
- Use coded participant identifiers only. Keep study data out of logs, email and browser
  drafts. See [Safeguards](docs/safeguards.md).
- Use invented terminology in examples. Do not bundle licensed manuals or controlled terms.
  Avoid study assumptions tied to a particular country.
- Follow the [UI standards](docs/ui-standards.md). Check each change on phone and desktop in
  both light and dark themes. Update affected help under `docs/pages/`.
- Add a release note for changes visible to users, deployers or integrators.

### Release notes

Add a file named `changelog.d/YYYY-MM-DD-short-description.md`. Its front matter has four
required fields as in the example below. Write the summary in the terms people see in the
application. For a migration, setting or upgrade, add a `## Technical notes` section.

```markdown
---
date: 2026-11-18
type: added
impact: medium
title: Filter clients by site
---
Staff can narrow the client list to organizations with an active site.
```

Use `added`, `changed`, `fixed`, `removed`, `deprecated` or `security` for the type.
Use `high` for new workflows, security fixes or required operator action, `medium` for a
noticeable improvement and `low` for small fixes. Run `uv run python manage.py changelog` and
include the generated file with your entry.

## Verify your change

Follow [Local development](README.md#local-development). With `DEBUG=true` and the local
`DATABASE_URL` exported, run:

```sh
uv run ruff check .
uv run ruff format --check .
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
uv run python manage.py changelog --check
uv run python manage.py collectstatic --noinput
uv run pytest
```

PostgreSQL must allow the configured user to create a separate test database. To run concurrent
test sessions, set `TEST_DATABASE_NAME` to a unique disposable database name beginning with
`test_`. Collect static assets again after changing templates' assets.

### Browser journeys

The headless browser suite starts its own server on an ephemeral port and uses a separate
PostgreSQL test database. With `TEST_DATABASE_NAME` set, the browser database adds the
suffix `_e2e`.

```sh
uv sync --frozen --group e2e
uv run --group e2e playwright install chromium
uv run --group e2e python manage.py collectstatic --noinput
uv run --group e2e pytest -c e2e/pytest.ini e2e
```

On Linux, add `--with-deps` to the browser installation command.

### Packaging and publication

Check the [Docker trial](README.md#try-it-with-docker) in a fresh disposable environment.
Verify migrations, both health probes and a synthetic sign-in, then compare the saved
and downloaded bytes of a prepared transfer.

Use `python3 tools/website/build.py` to build the presentation site locally. The Pages
workflow publishes only changes to the site, its assets, the roadmap or the workflow itself.
Run the single **Release checks** workflow manually on an integrated candidate. It covers
Django, PostgreSQL and the site build. Browser journeys and container checks run locally.

## Pull requests

Describe the change, why it matters and how you tested it. Call out changes to permissions,
stored history or migrations. Include before and after screenshots for interface changes.

## Licence of contributions

By submitting a contribution, you confirm you have the right to submit it under
[AGPL-3.0-only](LICENSE). Preserve [third-party notices](THIRD_PARTY_NOTICES.md).
