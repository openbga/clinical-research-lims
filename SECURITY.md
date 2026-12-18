# Security policy

## Reporting a vulnerability

Please report security problems privately. Do not open a public issue, pull request or
discussion for them.

Submit a [private vulnerability report](https://github.com/openbga/clinical-research-lims/security/advisories/new).
Include the affected component and commit, the role you used, what you observed and how a
maintainer can verify it. Include a suggested fix if you have one.

Use synthetic data only. Never include real laboratory, client, clinician, patient or other
personal data, or a real clinical research report, in a report, and do not test against a deployment you
do not operate.

Reports are handled on a best-effort basis by the maintainers. We will confirm receipt, keep
you informed while we investigate, and credit you in the advisory unless you prefer otherwise.
There is no bug bounty.

## Supported versions

Maintainers publish security fixes on `main`. Deployments should track that branch and apply
updates promptly.

## What is checked

GitHub secret scanning and push protection are enabled. The [secret scan](.github/workflows/secrets.yml)
checks incoming commits on pull requests and pushes to `develop` and `main`. It uses Gitleaks'
default rules and path exclusions, plus exact synthetic test values in [`.gitleaks.toml`](.gitleaks.toml).

[Release checks](CONTRIBUTING.md#github-checks) run on ready pull requests into `main`
and on manual candidates. They cover the locked Python environment, formatting, Django
configuration and migrations, changelog, application tests, browser journeys and a container trial.
A push to `develop` runs only that container trial, as the `deploy check`, with the demonstration reset.
Review dependency updates and evaluate the exact image and environment before deployment.
The project does not attest to a laboratory's configuration or validation.

## Scope

In scope: this repository's application code, configuration, container image definition and
deployment Blueprint.

Out of scope: vulnerabilities in a third-party dependency with no impact specific to this
project (report those upstream), findings that require an administrator or database owner to
attack their own deployment, and the configuration of deployments operated by others.

## Notes for operators

Each deployment is operated by the laboratory that runs it. The operator is responsible for
its secrets, HTTPS configuration, user accounts, multi-factor authentication policy, backups and
updates. Three documented design limits matter when assessing risk:

- Authenticator-app secrets and recovery codes are stored unencrypted in the database, so
  database dumps must be encrypted and access to them restricted.
- History tables reject updates and deletes through database triggers, but a database owner or
  superuser can disable them. In the packaged deployment the application's own database role
  owns its tables, so this includes anyone who holds the application's database credentials.
  This is not tamper evidence against database administrators.
- The application stores coded study records and sponsor files in PostgreSQL without
  application-level encryption. Encrypt storage and backups, restrict access and keep
  the re-identification key outside the application.

See [Operations](docs/operations.md) for backups and the database. The
[safeguards reference](docs/safeguards.md) lists, for each safeguard, what the application records
or enforces and what stays with the operator.
