# Contributing to OpenBGA Clinical Research LIMS

Use invented names and codes for all study examples and screenshots. Never commit personal
data, real reports or credentials. The [Code of Conduct](CODE_OF_CONDUCT.md) applies.
Report security concerns privately via the [security policy](SECURITY.md).

## Before you start

Check the [scope](docs/product.md), [architecture](docs/architecture.md) and [roadmap](docs/roadmap.md).
Branch from `develop` and open the pull request against `develop`. Discuss a change to the data model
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

### Interface translations

The checkout and Docker image include compiled translations. Install GNU gettext only when
updating or checking catalogs. English is the fallback. Translate interface text with Django
`gettext` or `gettext_lazy` in Python, and `{% load i18n %}`, `{% translate %}` and
`{% blocktranslate %}` in templates. Use named placeholders and plural forms for counts.
Leave stored values, identifiers, date and decimal input formats, and sponsor file contents
unchanged.

The shared catalog is `locale/<language>/LC_MESSAGES/django.po`. Each application can keep its
own under `<app>/locale/`. Django combines them, so use the same translation for a shared
message or `pgettext` with a context when meanings differ. For example, to extract the messages
in the clients application, run the first command, then review the Spanish, German and French
entries, including their headers, and rebuild them with the second command.

```sh
(cd clients && mkdir -p locale && uv run django-admin makemessages -l es -l de -l fr --ignore=tests --ignore=migrations)
uv run python tools/catalogs.py clients
uv run python tools/catalogs.py --check
```

Use `.` in place of `clients` to build only the shared catalog or omit it to build all catalogs.
Include the edited `.po` files and the resulting `.mo` files together. Run
`uv run pytest tests/test_translation_catalogs.py` to check that Django loads the compiled
translations correctly when it combines catalogs.

Translate operator help from `docs/pages/<app>/<page>.json` into `docs/pages-es/`, `docs/pages-de/`
and `docs/pages-fr/` at the same relative path. Omit `id`, `routes`, `match` and `sources` from
translations. The English file owns this metadata. Preserve the remaining keys, list lengths
and each `[[label]]` marker, using the exact translated label. Check with
`uv run pytest tests/test_page_docs.py`. A missing or incomplete translation falls back to the
English guide. When an interface label changes, update every guide that uses the label and
check the page and its help in each affected language.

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

For the staff **What's new** page, add or update the exact English title, summary and any
technical notes as `release note` context entries in `core/locale/<language>/LC_MESSAGES/django.po`
for `es`, `de` and `fr`. Add or update any new area label with the `release note label` context.
These entries come from `changelog.d/` at runtime, so keep them active when rerunning message
extraction. Rebuild them with `uv run python tools/catalogs.py core` and check the entry on
**What's new** in each language. The generated `CHANGELOG.md` stays in English.

## Verify your change

For workflow-only changes, run `actionlint` and the affected workflow tests locally.
For application changes, follow [Local development](README.md#local-development).
With `DEBUG=true` and your local `DATABASE_URL` exported, select the relevant checks below.

```sh
uv run ruff check .
uv run ruff format --check .
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
uv run python manage.py changelog --check
uv run python manage.py collectstatic --noinput
uv run pytest tests/test_dockerignore.py  # Example for a Docker context change.
```

Run the affected tests and browser journeys locally. Include a regression test for each
behaviour change. Broaden coverage for shared contracts, permissions and migrations.
Record the tested commit, commands and results on the PR. Use `uv run pytest` when a
change needs the complete application suite.

PostgreSQL must allow the configured user to create a separate test database. To run concurrent
test sessions, set `TEST_DATABASE_NAME` to a unique disposable database name beginning with
`test_`. Collect static assets again after changing templates' assets.

### Requirement report

The [catalog](core/requirements.py) lists selected requirements across laboratory, site and
API workflows. Give each requirement a stable ID, a workflow and one testable statement.
Keep each workflow together so it appears under one heading in the report.
Mark the tests that assert it with `@pytest.mark.requirement("REC-002", "REC-003")`, using
the relevant IDs. Both suites reject unknown IDs during collection, before filtering.
Keep test names and parameter IDs synthetic because they appear in the report.

The release checks include the application suite report in the job summary. To reproduce it,
start from a clean checkout of the release with the local PostgreSQL setup above. Choose
a new JSON filename for each run.

```sh
uv run python manage.py collectstatic --noinput
uv run pytest -q --requirement-run=test-results/requirements.json
uv run python manage.py requirement_report test-results/requirements.json > test-results/report.md
```

For a focused run, add `-m requirement` to pytest. Keep the default test paths to collect
all links. The summary counts each requirement once within its workflow.

| Column | Linked tests in this run |
| --- | --- |
| All passed | Every collected case passed. |
| Failure or error | At least one case failed or raised an error, regardless of other outcomes. |
| Incomplete | No case failed or raised an error, but at least one was skipped, marked xfailed or xpassed, or collected without running. |
| No tests collected | No collected test named the requirement. A path filter can hide links outside its scope. |

To use the report in a script, run
`uv run python manage.py requirement_report --check test-results/requirements.json`.
It prints the same report and exits successfully only if pytest returned zero and every
requirement falls under **All passed**. If this check fails, standard error lists the
affected requirement IDs under the same headings as the summary. It reports a nonzero
pytest exit code separately, even if only an unlinked test failed.

To check which commit the run came from, pass the full commit SHA you expect.
For example, to require both passing tests and a clean run at the current commit, use

```sh
uv run python manage.py requirement_report --check --expect-revision "$(git rev-parse HEAD)" test-results/requirements.json
```

`--expect-revision` compares the revision recorded at the start of pytest with the supplied
SHA. A different commit or a **local changes** label makes the command print the report
and exit with an error. The comparison relies on the saved metadata. You can omit
`--check` to check the revision alone. Without any checks, any valid run file succeeds.

A path filter can leave out one test even when another test passes for the same
requirement. To catch this, save a reference collection with the default test paths
and compare the run against it. Choose a new filename for each pytest command.

```sh
uv run pytest -q --collect-only --requirement-run=test-results/collection.json
uv run pytest -q -m requirement --requirement-run=test-results/linked.json
uv run python manage.py requirement_report --check --expect-revision "$(git rev-parse HEAD)" \
  --expect-links test-results/collection.json test-results/linked.json
```

`--expect-links` compares each requirement ID and pytest case name, including parameter
IDs. If the links differ, the command prints the report, lists missing and unexpected
links on standard error and exits with an error. The reference supplies only the
expected links. Its tests can all be **not run**. With `--expect-revision`, both files
must record the requested commit without local changes. The comparison cannot detect
a case omitted from both files.

The details below the table show each case. **not run** means pytest collected a
linked test but did not execute it. A failed test run still produces evidence. Check the
exit code, revision and UTC start time before using the report. A local changes label
means the checkout differed from the commit. The report describes project tests only.
Each laboratory determines how to validate its deployment.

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

When iterating, replace the final `e2e` argument with the affected journey files.
On Linux, add `--with-deps` to the browser installation command.

### GitHub checks

Pull requests into `develop` run security checks only. Review the diff, local results and
[security checks](SECURITY.md#what-is-checked) for the current revision before merging.
A push to `develop` also runs the `deploy check` from the [release checks](.github/workflows/checks.yml):
it builds the container image, migrates a fresh database, checks for missing migrations, runs
the demonstration reset and checks `/health/` and `/ready/` (about three minutes).
The project's public demonstration follows `develop` on both Render services (web and reset
job) and deploys each commit once its GitHub checks pass: on `develop`, the secret scan and the
deploy check. A failed check keeps the demonstration on its last good commit. This is
set on the Render services; the checked-in Blueprints stay on `main` for laboratories. Keep
both services on the same branch and trigger ([Public demonstration](docs/operations.md#public-demonstration)).

Open a release PR from `develop` to `main`. Once the PR is ready, GitHub checks the
merge result, including the PostgreSQL suite, browser journeys and the deploy check. Confirm `full-result` succeeded for the current candidate before release. If a
separate release check is needed, run [the workflow](.github/workflows/checks.yml)
manually and enter the full reviewed commit SHA. It fails if the ref has moved.

### Packaging and publication

Check the [Docker trial](README.md#try-it-with-docker) in a fresh disposable environment.
Verify migrations, both health probes and a synthetic sign-in, then compare the saved
and downloaded bytes of a prepared transfer.

Use `python3 tools/website/build.py` to build the presentation site locally. The Pages
workflow publishes only changes to the site, its assets, the roadmap or the workflow itself.

## Pull requests

Describe the change, why it matters and how you tested it. Call out changes to permissions,
stored history or migrations. Include before and after screenshots for interface changes.

## Licence of contributions

By submitting a contribution, you confirm you have the right to submit it under
[AGPL-3.0-only](LICENSE). Preserve [third-party notices](THIRD_PARTY_NOTICES.md).
