# OpenBGA Clinical Research LIMS roadmap

The first release follows a coded participant's visit from the study schedule to a sponsor file. The priorities below can change as study teams try the workflow.

## Built

- **Study setup.** Assign staff and investigator sites, publish a protocol schedule and amend it. Each scheduled visit keeps its original version, visit window and specimen requirements. Authorized laboratory staff can cancel a visit before specimen activity or mark it missed once its window opens.
- **Site portal.** A coordinator can see visits at authorized sites, declare what was sent and answer a laboratory query. A site grant can end on a specified day.
- **Receiving.** Check each expected container against the dispatch and what arrived. Flag collection times outside the window, record missing and unexpected items, assign discrepancies and keep a history of custody and child aliquots.
- **Results.** Enter numeric results in the protocol unit or import up to 100 first results for one study from a CSV preview. Reviewers can release a revision or send it back with a reason. A QC hold or an open specimen discrepancy keeps the result out of the sponsor file. A second person must review a correction.
- **Sponsor delivery.** Version the CSV headings and test code mapping. Prepare a file from released revisions, record a handoff, then record the sponsor's reply. Identify delivered results that differ from the current release. A supervisor can reconcile a verified earlier handoff. A replacement file traces back to the earlier delivery.
- **Laboratory operations.** Manage accounts and client organizations, keep an attributed history and open page-specific help. Try the workflow with synthetic data in a daily-reset demo.

## Next

- **Additional result formats.** Support qualitative observations and laboratory-defined code lists alongside numeric measurements.
- **Sponsor reconciliation.** Compare an incoming acknowledgement file with a delivered batch and route unmatched rows to the data manager.
- **Study closeout.** Give the study manager a checklist for unresolved visits, outstanding queries and final sponsor replies before locking a study.

## Later

- **Multiple languages.** Translate the staff workspace and site portal while keeping study codes and sponsor column names stable.
- **Instrument and EDC connections.** Work with a laboratory and a sponsor to define an exchange, handle rejected records and verify retries end to end.
- **Study-specific masking.** Define separately authorized views for a study that requires different access to particular tests or values. Today access is controlled by role, study assignment and site scope. Keep treatment allocations outside the system.

## Exploring

- **Multi-test containers.** Support more than one requested test per container and let the study team reconcile each request separately.
- **Submission mappings.** Evaluate an optional export against a sponsor's CDISC implementation guide and controlled terms. The current CSV is a laboratory transfer file.
