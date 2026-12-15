# OpenBGA Clinical Research LIMS roadmap

The first release follows a coded participant's visit from the study schedule to a sponsor file. The priorities below can change as study teams try the workflow.

## Built

- **Study setup.** Assign staff and investigator sites, publish a protocol schedule and amend it. Each scheduled visit keeps its original version, visit window and specimen requirements. Authorized laboratory staff can cancel a visit before specimen activity or mark it missed once its window opens.
- **Site portal.** A coordinator can see visits at authorized sites, declare what was sent and answer a laboratory query. A site grant can end on a specified day.
- **Receiving.** Check each expected container against the dispatch and what arrived. Flag collection times outside the window, record missing and unexpected items, assign discrepancies and keep a history of custody and child aliquots.
- **Multi-test containers.** Group requested tests on one expected container with a shared barcode and custody history. Review or close each test request separately. See [the multi-test workflow](workflows.md#group-tests-on-one-container).
- **Results.** Enter results individually or preview up to 100 first results for one study in a CSV. A different account reviews each release, including corrections. A QC hold or an open specimen discrepancy keeps a result out of the sponsor file.
- **Additional result formats.** Record exact decimals, short qualitative observations and codes from laboratory-defined lists. Each visit keeps its published result format. Sponsor CSVs preserve decimal precision and leading zeros in result codes.
- **Study-specific masking.** Protect results for selected local test codes and grant access to named staff. Staff who already have access to **Results** for the study can still see test status. See the [masking workflow](workflows.md#mask-selected-study-results).
- **Sponsor delivery.** Version the CSV headings and test code mapping. Prepare a file from released revisions and record the handoff and the sponsor's final batch response. Identify delivered results that differ from the current release. A supervisor can record a verified earlier handoff. A replacement file traces back to the earlier delivery.
- **Sponsor reconciliation.** Compare an incoming acknowledgement CSV with releases in the delivered batch. Follow up on missing, duplicate, unknown and rejected rows and record a review of the findings separately from the batch response.
- **Local file exchanges.** Check instrument results and retry rejected attempts. Package frozen sponsor files and compare EDC receipts. A local receiver exercises [the synthetic INS1 and EDC1 agreements](exchanges.md).
- **Offline sponsor mapping example.** Check one bundled synthetic batch against an invented guide and reproduce the report and optional JSON locally. See [the worked example](exchanges.md#run-the-offline-sponsor-mapping-example).
- **Study closeout.** Review unresolved visits, specimen discrepancies, results and sponsor transfers before locking a study. Record an approved reopening for corrections and check the study again before relocking. See the [closeout workflow](workflows.md#close-a-study).
- **Laboratory operations.** Manage accounts and client organizations, keep an attributed history and open page-specific help. Try the workflow with synthetic data in a daily-reset demo.
- **Multiple languages.** Choose English, Spanish, German or French at sign-in, in the staff workspace or in the site portal. See [interface languages](../README.md#interface-languages).

## Next

The project has yet to select its next priority.

## Later

- **Instrument and EDC connections.** Agree an operational exchange with a laboratory and sponsor. Verify source, mappings, delivery, rejections and retries across their systems before using study files.

## Exploring

- **Sponsor submission mapping evaluation.** Evaluate an optional export against a sponsor's versioned CDISC implementation guide and controlled terms. Agree on mapping and terminology rights, then verify expected outputs and intake with the sponsor. The current CSV is a laboratory transfer file.
