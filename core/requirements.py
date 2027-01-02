"""Product requirements, versioned with the tests that cite their stable IDs."""

REQUIREMENTS = {
    "ACC-001": (
        "Accounts and access",
        "An email sign-in code cannot replace an enrolled second factor.",
    ),
    "ACC-002": (
        "Accounts and access",
        "A direct grant ends after its last day in laboratory time.",
    ),
    "ACC-003": (
        "Accounts and access",
        "Only administrators can view, download or record access reviews.",
    ),
    "ACC-004": ("Accounts and access", "A change in roles invalidates a pending access review."),
    "ACC-005": (
        "Accounts and access",
        "Ending a study assignment invalidates a pending access review.",
    ),
    "ACC-006": (
        "Accounts and access",
        "A new end date for a direct capability or portal grant invalidates a pending review.",
    ),
    "ACC-007": (
        "Accounts and access",
        "Replacing or deactivating a granted site invalidates a pending access review.",
    ),
    "ACC-008": (
        "Accounts and access",
        "A sign-in during an access review is recorded without invalidating the review.",
    ),
    "ACC-009": (
        "Accounts and access",
        "Recording an access review leaves grants unchanged and preserves the reviewed access.",
    ),
    "ACC-010": (
        "Accounts and access",
        "An audit failure rolls back the access review.",
    ),
    "ACC-011": (
        "Accounts and access",
        "Concurrent submissions of the first access review save one review and one audit event.",
    ),
    "ACC-012": (
        "Accounts and access",
        "Only an active superuser with staff status can use the Deactivate page.",
    ),
    "ACC-013": (
        "Accounts and access",
        "The Deactivate page requires a reason and confirmation of the superuser’s identity.",
    ),
    "ACC-014": (
        "Accounts and access",
        "A change to the access shown on the Deactivate page invalidates the pending decision.",
    ),
    "ACC-015": (
        "Accounts and access",
        "Saving the Deactivate page ends the account’s sessions and records the superuser, "
        "reason and access shown.",
    ),
    "ACC-016": ("Accounts and access", "Deactivation records cannot be changed or deleted."),
    "ACC-017": (
        "Accounts and access",
        "When two active staff superusers try to deactivate each other at the same time, "
        "only one succeeds and one audit event records the change.",
    ),
    "ACC-018": (
        "Accounts and access",
        "If the deactivation audit fails, the account and its sessions stay active "
        "and the superuser can retry the same request.",
    ),
    "ACC-019": (
        "Accounts and access",
        "Only an active superuser with staff status can end sessions from account administration.",
    ),
    "ACC-020": (
        "Accounts and access",
        "Ending sessions from account administration requires a reason.",
    ),
    "ACC-021": (
        "Accounts and access",
        "End sessions includes new sign-ins up to the save and records the superuser, "
        "reason and session IDs in one audit event.",
    ),
    "ACC-022": (
        "Accounts and access",
        "Sessions already past a limit keep that cause in sign-in history and are excluded "
        "from the administrator’s count.",
    ),
    "ACC-023": (
        "Accounts and access",
        "On the superuser’s own account, End sessions keeps the current session open.",
    ),
    "ACC-024": (
        "Accounts and access",
        "End sessions records no audit event when the account has no open sessions.",
    ),
    "ACC-025": (
        "Accounts and access",
        "If the audit fails, End sessions leaves sessions and sign-in history unchanged. "
        "A retry records one sign-out per ended session.",
    ),
    "ACC-026": (
        "Accounts and access",
        "Only an active superuser with staff status can mark a password as compromised.",
    ),
    "ACC-027": (
        "Accounts and access",
        "Marking a password as compromised in account administration requires a reason "
        "and confirmation of the superuser’s identity.",
    ),
    "ACC-028": (
        "Accounts and access",
        "A superuser cannot mark their own password, a shared demo password, an unusable "
        "password or one already marked as compromised.",
    ),
    "ACC-029": (
        "Accounts and access",
        "Changing the password after the superuser opens the page invalidates the pending mark.",
    ),
    "ACC-030": (
        "Accounts and access",
        "Marking a password as compromised ends the account’s active sessions and records "
        "the superuser, reason, mark and session IDs in one audit event.",
    ),
    "ACC-031": (
        "Accounts and access",
        "A password marked as compromised is insufficient on its own to sign in.",
    ),
    "ACC-032": (
        "Accounts and access",
        "The email omits the superuser’s reason. It explains how to change the compromised "
        "password if the mark is still open, or confirms the change if it has already happened.",
    ),
    "ACC-033": (
        "Accounts and access",
        "If recording the security notice fails, the mark, session endings, sign-out history "
        "and audit event roll back. A retry records one mark and one notice.",
    ),
    "ACC-034": (
        "Accounts and access",
        "A superuser can set a last day only for a capability granted directly to the account.",
    ),
    "ACC-035": (
        "Accounts and access",
        "A new last day must be between today and 100 years from today. "
        "An unchanged last day can stay in the past.",
    ),
    "ACC-036": (
        "Accounts and access",
        "Expiry of a direct grant leaves other capabilities and access through roles intact.",
    ),
    "ACC-037": (
        "Accounts and access",
        "After a laboratory time zone change, saving the last day as shown preserves "
        "the original expiry time. A new day uses the new zone.",
    ),
    "ACC-038": (
        "Accounts and access",
        "The account page rejects an edit if a direct grant’s end at save time differs "
        "from its value when the page opened.",
    ),
    "ACC-039": (
        "Accounts and access",
        "Account history records the previous and new expiry times when a superuser "
        "sets, changes or clears a last day.",
    ),
    "ACC-040": (
        "Accounts and access",
        "Removing a direct grant removes its end. A new grant does not inherit that end.",
    ),
    "ACC-041": (
        "Accounts and access",
        "If the audit fails when replacing a direct grant, the original grant and its end "
        "remain in force. Retrying the same edit records one change.",
    ),
    "ACC-042": (
        "Accounts and access",
        "Only administrators, supervisors and client services staff can set portal access.",
    ),
    "ACC-043": (
        "Accounts and access",
        "The linked contact and every site on a portal grant must belong to the account’s "
        "organization.",
    ),
    "ACC-044": (
        "Accounts and access",
        "Changing portal access requires a reason and records who made the change and why.",
    ),
    "ACC-045": (
        "Accounts and access",
        "Changing only the last day of portal access invalidates a pending change to its sites.",
    ),
    "ACC-046": (
        "Accounts and access",
        "At expiry, the portal account can no longer see sites and can see only contacts "
        "who serve the whole organization.",
    ),
    "ACC-047": (
        "Accounts and access",
        "If the audit fails, the original portal sites and expiry stay in force. "
        "Retrying the same edit records one change.",
    ),
    "ACC-048": (
        "Accounts and access",
        "Only an active superuser with staff status can remove an authenticator "
        "in account administration.",
    ),
    "ACC-049": (
        "Accounts and access",
        "Authenticator pages in account administration hide app secrets and recovery codes.",
    ),
    "ACC-050": (
        "Accounts and access",
        "Account administration blocks adding, editing and bulk removal of authenticators.",
    ),
    "ACC-051": (
        "Accounts and access",
        "Removing an authenticator in account administration requires confirmation "
        "of the superuser’s identity.",
    ),
    "ACC-052": (
        "Accounts and access",
        "The superuser removes only the selected factor. The audit identifies the superuser, "
        "account and factor without recording secrets or codes.",
    ),
    "ACC-053": (
        "Accounts and access",
        "The email to the account holder identifies which factor an administrator removed "
        "without revealing secrets or recovery codes.",
    ),
    "ACC-054": (
        "Accounts and access",
        "If the removal audit fails, the authenticator stays on the account.",
    ),
    "ACC-055": (
        "Accounts and access",
        "If recording the notice fails, the removal and audit event roll back. "
        "Retrying removes the factor with one audit event and one notice.",
    ),
    "ACC-056": (
        "Accounts and access",
        "Once the confirmation period expires, the account holder must confirm their "
        "identity again before replacing recovery codes.",
    ),
    "ACC-057": (
        "Accounts and access",
        "Removing the authenticator app before the save prevents recovery code replacement, "
        "even if the form already passed validation.",
    ),
    "ACC-058": (
        "Accounts and access",
        "The audit of a recovery code replacement identifies the account holder and the "
        "old and new sets without recording secrets or codes.",
    ),
    "ACC-059": (
        "Accounts and access",
        "Replacing recovery codes records one notice for the account holder. The email "
        "says the old codes no longer work and reveals no secrets or codes.",
    ),
    "ACC-060": (
        "Accounts and access",
        "If recording the notice fails, the original recovery codes remain in place. "
        "A retry replaces them with one audit event and one notice.",
    ),
    "ACC-061": (
        "Accounts and access",
        "Once the confirmation period expires, the account holder must confirm their "
        "identity again before removing their authenticator app.",
    ),
    "ACC-062": (
        "Accounts and access",
        "If another request replaces the app after the removal form passes validation, "
        "the removal leaves the new app and its codes intact and records no change.",
    ),
    "ACC-063": (
        "Accounts and access",
        "Removing your own authenticator app also removes its recovery codes. The audit "
        "identifies the account holder and both factors without recording secrets or codes.",
    ),
    "ACC-064": (
        "Accounts and access",
        "Removing your own app and recovery codes records one notice. The email names "
        "both factors without revealing secrets or codes.",
    ),
    "ACC-065": (
        "Accounts and access",
        "If recording the removal notice fails, the app and codes remain in place and "
        "no success message appears. A retry removes both with one audit event and one notice.",
    ),
    "ACC-066": (
        "Accounts and access",
        "Only active staff with the Administrator role can change the second sign-in factor rule.",
    ),
    "ACC-067": (
        "Accounts and access",
        "An administrator without a recent identity confirmation must confirm their identity "
        "before changing the second sign-in factor rule.",
    ),
    "ACC-068": (
        "Accounts and access",
        "Changing the second sign-in factor rule requires a reason.",
    ),
    "ACC-069": (
        "Accounts and access",
        "A stale form keeps the administrator’s input without overwriting the newer "
        "second sign-in factor rule.",
    ),
    "ACC-070": (
        "Accounts and access",
        "Each change to the second sign-in factor rule records the administrator, reason "
        "and previous and new settings. Saving unchanged settings adds no revision or event.",
    ),
    "ACC-071": (
        "Accounts and access",
        "If the audit fails, the previous second sign-in factor rule and its history stay "
        "intact. Retrying saves one revision and one audit event.",
    ),
    "ACC-072": (
        "Accounts and access",
        "Sign-in history links a password sign-in and sign-out to the same session "
        "and records when each happened.",
    ),
    "ACC-073": (
        "Accounts and access",
        "A wrong password adds a failed sign-in to history only when the username or "
        "email address identifies exactly one account.",
    ),
    "ACC-074": (
        "Accounts and access",
        "The database refuses updates and deletions of sign-in history entries.",
    ),
    "ACC-075": (
        "Accounts and access",
        "The Sign-in history page requires a sign-in and shows only that account’s entries, "
        "even for a superuser.",
    ),
    "ACC-076": (
        "Accounts and access",
        "The Sign-in history page shows only entries from the last 90 days. "
        "Older entries remain in the database.",
    ),
    "ACC-077": (
        "Accounts and access",
        "The Sign-in history page lists up to 100 entries, newest first.",
    ),
    "ACC-078": (
        "Accounts and access",
        "On a shared demonstration account, Sign-in history shows the browser and address "
        "only for the current session.",
    ),
    "ACC-079": (
        "Accounts and access",
        "Where you are signed in lists only the signed-in account’s open, unexpired sessions.",
    ),
    "ACC-080": (
        "Accounts and access",
        "Signing out one other session ends only the selected session. Its browser returns "
        "to sign-in at the next request.",
    ),
    "ACC-081": (
        "Accounts and access",
        "Signing out of all other sessions includes new sign-ins since the page opened "
        "and keeps the current session open.",
    ),
    "ACC-082": (
        "Accounts and access",
        "Trying to sign out another account’s session gives the same response as an ended "
        "session and records no sign-out.",
    ),
    "ACC-083": (
        "Accounts and access",
        "On a shared demonstration account, visitors cannot see other sessions’ details "
        "or sign them out.",
    ),
    "ACC-084": (
        "Accounts and access",
        "The audit event for signing out another session identifies the account holder "
        "and session without the browser or address.",
    ),
    "ACC-085": (
        "Accounts and access",
        "If the audit fails when signing out one or all other sessions, sessions and "
        "sign-in history stay unchanged. Retrying records one sign-out per ended session "
        "and one audit event.",
    ),
    "ACC-086": (
        "Accounts and access",
        "Only an active account with the administrator role can change session limits.",
    ),
    "ACC-087": (
        "Accounts and access",
        "Changing session limits in Security settings requires confirmation of the "
        "administrator’s identity.",
    ),
    "ACC-088": (
        "Accounts and access",
        "Changing session limits requires a reason.",
    ),
    "ACC-089": (
        "Accounts and access",
        "Administrators can set the inactivity limit from 5 to 60 minutes and the "
        "maximum session length from 1 to 24 hours.",
    ),
    "ACC-090": (
        "Accounts and access",
        "A stale form keeps the administrator’s input without overwriting newer session limits.",
    ),
    "ACC-091": (
        "Accounts and access",
        "Each change to session limits records the administrator, reason, audience and "
        "previous and new limits. Saving unchanged limits adds no revision or audit event.",
    ),
    "ACC-092": (
        "Accounts and access",
        "If the audit fails, the previous session limits and their history stay intact. "
        "Retrying the same edit adds one revision and one audit event.",
    ),
    "ACC-093": (
        "Accounts and access",
        "Open sessions follow the limits for staff or the client portal from the next "
        "request after a change.",
    ),
    "ACC-094": (
        "Accounts and access",
        "Once the confirmation period expires, the account holder must confirm their "
        "identity again before adding an authenticator app.",
    ),
    "ACC-095": (
        "Accounts and access",
        "An invalid app code prevents activation and leaves no new factors, audit event or notice.",
    ),
    "ACC-096": (
        "Accounts and access",
        "If another request has already added an app, activation keeps that app "
        "and records no further change.",
    ),
    "ACC-097": (
        "Accounts and access",
        "When activation issues recovery codes, the audit identifies the account holder "
        "and both new factors without recording their secrets or recovery codes.",
    ),
    "ACC-098": (
        "Accounts and access",
        "Adding an app and issuing recovery codes together records one notice for the "
        "account holder. The email describes both changes without revealing secrets or codes.",
    ),
    "ACC-099": (
        "Accounts and access",
        "Adding an app preserves existing recovery codes. The audit and notice "
        "identify only the app as new.",
    ),
    "ACC-100": (
        "Accounts and access",
        "If the activation audit fails, the account gains no app or recovery codes "
        "and no notice is recorded.",
    ),
    "ACC-101": (
        "Accounts and access",
        "If recording the activation notice fails, both new factors and the audit event "
        "roll back. A retry adds both factors with one audit event and one notice.",
    ),
    "API-001": ("Read-only API", "Visit reads use the token holder’s current study access."),
    "API-002": ("Read-only API", "The visits endpoint refuses writes with a valid token."),
    "API-003": ("Read-only API", "Visit responses include container status and exclude results."),
    "API-004": ("Read-only API", "Revocation during a rate check prevents the read."),
    "API-005": (
        "Read-only API",
        "Only administrators can issue tokens to active staff with a study role.",
    ),
    "API-006": (
        "Read-only API",
        "The token secret appears only in the successful issue response.",
    ),
    "API-007": (
        "Read-only API",
        "Only the owner and administrators can list or revoke a token.",
    ),
    "API-008": (
        "Read-only API",
        "Concurrent requests for the same account and label issue one token and one audit event.",
    ),
    "API-009": (
        "Read-only API",
        "Issue and revocation events identify the actor and token without the secret or digest.",
    ),
    "API-010": (
        "Read-only API",
        "An audit failure rolls back token issuance or revocation.",
    ),
    "API-011": (
        "Read-only API",
        "Changing the laboratory time zone leaves a token’s expiry instant unchanged.",
    ),
    "API-012": (
        "Read-only API",
        "Revoking the old token blocks its reads while the replacement still works.",
    ),
    "STU-001": ("Study setup", "Publication requires a complete, current schedule."),
    "STU-002": ("Study setup", "Published visit plans and test requirements cannot be rewritten."),
    "STU-003": ("Study setup", "Existing visits keep their protocol version after amendment."),
    "STU-004": ("Study setup", "Registration requires study access and an active linked site."),
    "STU-005": ("Study setup", "A visit cannot be both dispatched and cancelled."),
    "STU-006": (
        "Study setup",
        "Changing visit status requires study access and a study manager, supervisor "
        "or accessioning role.",
    ),
    "STU-007": (
        "Study setup",
        "A visit can be cancelled before its window opens but marked missed only from opening day.",
    ),
    "STU-008": (
        "Study setup",
        "Each visit status change records the actor, reason and previous and new status.",
    ),
    "STU-009": (
        "Study setup",
        "Restoring a visit requires an open study and an active site link.",
    ),
    "STU-010": (
        "Study setup",
        "Sites see missed and cancelled visits without staff reasons and cannot dispatch them.",
    ),
    "STU-011": (
        "Study setup",
        "Competing status changes for one visit revision save one decision and one audit event.",
    ),
    "STU-012": (
        "Study setup",
        "An audit failure rolls back the visit status and both visit and study revisions.",
    ),
    "STU-013": (
        "Study setup",
        "Visit windows use the reference date as day 1 and the preceding date as day −1.",
    ),
    "STU-014": (
        "Study setup",
        "If a later visit window is out of range, registration saves no participant, "
        "visits or audit events.",
    ),
    "STU-015": (
        "Study setup",
        "Registration and scheduling audit events identify the actor and records "
        "without copying participant codes or visit dates.",
    ),
    "STU-016": (
        "Study setup",
        "After an amendment, a participant cannot be booked twice for the same visit "
        "name and time point, regardless of case.",
    ),
    "STU-017": (
        "Study setup",
        "Starting an amendment requires study access and a study manager or supervisor role.",
    ),
    "STU-018": (
        "Study setup",
        "An amendment must start from the current published protocol and use a new version label.",
    ),
    "STU-019": (
        "Study setup",
        "Amendments copy each visit’s container groups, result formats, units and allowed codes.",
    ),
    "STU-020": (
        "Study setup",
        "Competing amendments to one protocol create one draft and one audit event "
        "identifying the source version.",
    ),
    "STU-021": (
        "Study setup",
        "If copying the schedule fails, the draft, audit event and study revision change "
        "roll back together.",
    ),
    "STU-022": (
        "Study setup",
        "Only active laboratory staff with a study role and without administrator access "
        "can be added to a study team.",
    ),
    "STU-023": (
        "Study setup",
        "Suspending an assignment requires another study manager or supervisor with study access.",
    ),
    "STU-024": (
        "Study setup",
        "Suspending or restoring an assignment requires a reason and the current revision.",
    ),
    "STU-025": (
        "Study setup",
        "A locked study allows staff assignments to be suspended but blocks additions "
        "and restorations.",
    ),
    "STU-026": (
        "Study setup",
        "Competing suspensions of one assignment revision save one change and one audit event.",
    ),
    "STU-027": (
        "Study setup",
        "An audit failure rolls back the assignment change and study revision, "
        "allowing a retry with the original revision.",
    ),
    "STU-028": (
        "Study setup",
        "Suspending or restoring a site link requires study access and a study manager "
        "or supervisor role.",
    ),
    "STU-029": (
        "Study setup",
        "Suspending or restoring a site link requires a reason and the current revision.",
    ),
    "STU-030": (
        "Study setup",
        "Restoring a site link requires an active site at an active organization.",
    ),
    "STU-031": (
        "Study setup",
        "Suspending a site link hides only that study’s visits at that site from the portal.",
    ),
    "STU-032": (
        "Study setup",
        "A locked study allows site links to be suspended but blocks additions and restorations.",
    ),
    "STU-033": (
        "Study setup",
        "Competing suspensions of one site link revision save one change and one audit event.",
    ),
    "STU-034": (
        "Study setup",
        "If the restoration audit fails, the site link stays suspended until a retry "
        "with the same revision succeeds.",
    ),
    "STU-035": (
        "Study setup",
        "Publishing a protocol requires study access and a study manager or supervisor role.",
    ),
    "STU-036": (
        "Study setup",
        "Publication requires a reason and records the publisher, time and change in revision.",
    ),
    "STU-037": (
        "Study setup",
        "Competing requests to publish one draft save one publication and one audit event.",
    ),
    "STU-038": (
        "Study setup",
        "If the publication audit fails, the previous protocol stays current and the same "
        "draft revision can be retried.",
    ),
    "KIT-001": (
        "Collection kits",
        "Lot corrections keep the original values and require a reason.",
    ),
    "KIT-002": (
        "Collection kits",
        "A kit has one line per published container, even for shared tests.",
    ),
    "KIT-003": ("Collection kits", "A different account must check an assembled batch."),
    "KIT-004": (
        "Collection kits",
        "An audit failure rolls back assembly, stock deductions and reserved codes.",
    ),
    "KIT-005": ("Collection kits", "Unchecked and rejected kits cannot ship."),
    "KIT-006": (
        "Collection kits",
        "Kit receipt requires current site access and an active study link.",
    ),
    "KIT-007": ("Collection kits", "Resupply must match the requested kit version."),
    "KIT-008": (
        "Collection kits",
        "Reserved kit codes cannot be used in another study or for aliquots.",
    ),
    "KIT-009": (
        "Collection kits",
        "Requesting kits or cancelling a request requires current access to the study site.",
    ),
    "KIT-010": (
        "Collection kits",
        "Only the requesting site account can see or cancel its request in the portal.",
    ),
    "KIT-011": (
        "Collection kits",
        "Retiring a kit version blocks new requests and acceptance of pending requests.",
    ),
    "KIT-012": (
        "Collection kits",
        "Accepting or declining a kit request requires a receiving role and study access.",
    ),
    "KIT-013": (
        "Collection kits",
        "Declining a kit request requires a reason visible to the requester.",
    ),
    "KIT-014": (
        "Collection kits",
        "An accepted request must ship in full with the requested number of distinct kits.",
    ),
    "KIT-015": (
        "Collection kits",
        "Dispatch cannot precede the minute the kit request was accepted.",
    ),
    "KIT-016": (
        "Collection kits",
        "A change to the site address blocks dispatch from an older resupply form.",
    ),
    "KIT-017": (
        "Collection kits",
        "Acceptance leaves kits available for other shipments until dispatch.",
    ),
    "KIT-018": (
        "Collection kits",
        "A study lock blocks cancellation, decline and dispatch of accepted kit requests.",
    ),
    "KIT-019": (
        "Collection kits",
        "Retrying a resupply dispatch after an audit failure creates exactly one shipment.",
    ),
    "KIT-020": (
        "Collection kits",
        "Concurrent cancellation and dispatch save one outcome and one request audit event.",
    ),
    "KIT-021": (
        "Collection kits",
        "A kit receipt date must fall between the dispatch date and today, inclusive.",
    ),
    "KIT-022": (
        "Collection kits",
        "Each kit needs an outcome and each missing or damaged kit needs a note.",
    ),
    "KIT-023": (
        "Collection kits",
        "Staff can resolve a missing or damaged kit only once and must give a reason.",
    ),
    "KIT-024": (
        "Collection kits",
        "Resolving a kit problem requires a receiving role and current study access.",
    ),
    "KIT-025": (
        "Collection kits",
        "A study lock blocks kit receipt and problem resolution.",
    ),
    "KIT-026": (
        "Collection kits",
        "Sites can read their original kit notes but cannot see staff resolution reasons.",
    ),
    "KIT-027": (
        "Collection kits",
        "Only unconfirmed kit shipments past the configured interval appear as overdue.",
    ),
    "KIT-028": (
        "Collection kits",
        "Concurrent confirmations save one site account’s complete receipt and one audit event.",
    ),
    "KIT-029": (
        "Collection kits",
        "Retrying a kit receipt after an audit failure saves each outcome and the audit once.",
    ),
    "KIT-030": (
        "Collection kits",
        "Retrying a resolution after an audit failure preserves the original kit outcome.",
    ),
    "KIT-031": (
        "Collection kits",
        "Recording a discard requires current access to the study site.",
    ),
    "KIT-032": ("Collection kits", "A study lock blocks kit discards."),
    "KIT-033": (
        "Collection kits",
        "A site can discard an unused kit only once and only after confirming it as received.",
    ),
    "KIT-034": ("Collection kits", "A discard requires a valid category and a reason."),
    "KIT-035": (
        "Collection kits",
        "Discarded kits leave usable stock and are excluded from new label sheets.",
    ),
    "KIT-036": (
        "Collection kits",
        "A discard and the first use of the same kit cannot both succeed.",
    ),
    "KIT-037": (
        "Collection kits",
        "Retrying after an audit failure saves one discard and one matching audit event.",
    ),
    "KIT-038": (
        "Collection kits",
        "Reviewing a kit batch requires a receiving role and current study access.",
    ),
    "KIT-039": (
        "Collection kits",
        "A study lock blocks both approval and rejection of a kit batch.",
    ),
    "KIT-040": (
        "Collection kits",
        "A new lot number or expiry blocks approval and leaves the batch record intact.",
    ),
    "KIT-041": ("Collection kits", "A withdrawn lot blocks kit batch approval."),
    "KIT-042": (
        "Collection kits",
        "Batch rejection requires a reason and leaves codes reserved and stock deducted.",
    ),
    "KIT-043": (
        "Collection kits",
        "Competing batch reviews save one decision and one matching audit event.",
    ),
    "KIT-044": (
        "Collection kits",
        "Retrying a batch review after an audit failure saves one decision and one audit event.",
    ),
    "KIT-045": (
        "Collection kits",
        "The first lot receipt fixes the material’s unit and expiry rule.",
    ),
    "KIT-046": (
        "Collection kits",
        "Stock adjustments require a current receiving role.",
    ),
    "KIT-047": (
        "Collection kits",
        "Available stock excludes quarantined, withdrawn and expired lots.",
    ),
    "KIT-048": (
        "Collection kits",
        "Adjusting a quarantined lot’s stock preserves its status and quarantine reason.",
    ),
    "KIT-049": (
        "Collection kits",
        "A stock adjustment requires a reason and cannot leave a negative quantity.",
    ),
    "KIT-050": (
        "Collection kits",
        "A stale stock form keeps the entered count without overwriting the saved count.",
    ),
    "KIT-051": (
        "Collection kits",
        "Competing counts for the same lot revision save one count and one audit event.",
    ),
    "KIT-052": (
        "Collection kits",
        "Retrying a stock adjustment after an audit failure saves one count and one audit event.",
    ),
    "KIT-053": (
        "Collection kits",
        "Issuing kit labels requires a receiving role and current study access.",
    ),
    "KIT-054": (
        "Collection kits",
        "A study lock blocks kit label issuance.",
    ),
    "KIT-055": (
        "Collection kits",
        "Staff cannot issue or reprint labels for a rejected batch.",
    ),
    "KIT-056": (
        "Collection kits",
        "Each label reprint requires a reason recorded with the operator.",
    ),
    "KIT-057": (
        "Collection kits",
        "Only one concurrent request can issue a batch’s first label sheet without a reason.",
    ),
    "KIT-058": (
        "Collection kits",
        "Retrying a label issue or reprint after an audit failure records it exactly once.",
    ),
    "KIT-059": (
        "Collection kits",
        "Reprints omit used and discarded kits and preserve the original sheet’s kit list.",
    ),
    "KIT-060": (
        "Collection kits",
        "Kit approval and retirement require a study manager or supervisor with study access.",
    ),
    "KIT-061": (
        "Collection kits",
        "A study lock blocks changes to kit definitions.",
    ),
    "KIT-062": (
        "Collection kits",
        "Adding a component invalidates an earlier approval form.",
    ),
    "KIT-063": (
        "Collection kits",
        "Kit approvals and retirements require a reason recorded with the decision maker.",
    ),
    "KIT-064": (
        "Collection kits",
        "A retired kit version cannot be approved again.",
    ),
    "KIT-065": (
        "Collection kits",
        "Competing approvals for one visit plan save one approved kit and one audit event.",
    ),
    "KIT-066": (
        "Collection kits",
        "Retrying kit approval or retirement after an audit failure records the decision once.",
    ),
    "KIT-067": (
        "Collection kits",
        "After an amendment, sites see the approved kit version for each visit’s original plan.",
    ),
    "KIT-068": (
        "Collection kits",
        "Site dispatch records an immutable link to each declared kit container and audits it.",
    ),
    "KIT-069": (
        "Collection kits",
        "Competing visit declarations can use the same kit container only once.",
    ),
    "KIT-070": (
        "Collection kits",
        "Kit expiry checks use the collection date if known, otherwise the dispatch date.",
    ),
    "KIT-071": (
        "Collection kits",
        "A container mismatch and a kit not sent to the site raise separate questions.",
    ),
    "KIT-072": (
        "Collection kits",
        "Accepting one kit or timing issue leaves other holds in place.",
    ),
    "KIT-073": (
        "Collection kits",
        "Rejecting a container over a kit problem is final.",
    ),
    "KIT-074": (
        "Collection kits",
        "A kit hold decision requires a receiving role and current study access.",
    ),
    "KIT-075": (
        "Collection kits",
        "A site reply invalidates a pending decision on that kit problem.",
    ),
    "KIT-076": (
        "Collection kits",
        "Competing decisions on a kit hold record only the winning decision and its audit.",
    ),
    "KIT-077": (
        "Collection kits",
        "Retrying a kit decision after an audit failure resolves the hold exactly once.",
    ),
    "POR-001": ("Site portal", "The portal home hides other organizations and their contacts."),
    "POR-002": ("Site portal", "Visits and replies require current site access and a study link."),
    "POR-003": ("Site portal", "Dispatch rejects duplicate barcodes regardless of case."),
    "POR-004": ("Site portal", "A site reply preserves the declared omissions on the manifest."),
    "POR-005": (
        "Site portal",
        "The audit event identifies the site account and the question without copying the reply.",
    ),
    "POR-006": ("Site portal", "A site reply leaves the timing hold in place for staff review."),
    "POR-007": (
        "Site portal",
        "A site reply about a missing container invalidates a pending late receipt.",
    ),
    "POR-008": (
        "Site portal",
        "A recorded site reply, its author and its timestamp cannot be rewritten.",
    ),
    "POR-009": (
        "Site portal",
        "Competing site replies to one question save one reply and one matching audit event.",
    ),
    "POR-010": (
        "Site portal",
        "An audit failure rolls back the site reply so a retry records it exactly once.",
    ),
    "POR-011": (
        "Site portal",
        "The manifest shows declared barcodes and excludes unexpected arrivals and aliquots.",
    ),
    "REC-001": ("Receiving", "Receipt requires an authorized role and current study access."),
    "REC-002": ("Receiving", "The received barcode must match the declared container."),
    "REC-003": ("Receiving", "Receipt cannot precede dispatch or be in the future."),
    "REC-004": ("Receiving", "Late receipt requires a reason and resolves the missing item."),
    "REC-005": ("Receiving", "A custody transfer must change the container’s location."),
    "REC-006": ("Receiving", "Arrival corrections require a reason and preserve earlier records."),
    "REC-007": (
        "Receiving",
        "Correcting an arrival requires a receiving role and current study access.",
    ),
    "REC-008": ("Receiving", "A study lock blocks arrival corrections."),
    "REC-009": (
        "Receiving",
        "Sites see current arrival conditions without staff notes, logger references or reasons.",
    ),
    "REC-010": (
        "Receiving",
        "An arrival correction invalidates pending site replies and staff decisions on the hold.",
    ),
    "REC-011": (
        "Receiving",
        "Competing corrections to one arrival save one correction and one audit event.",
    ),
    "REC-012": (
        "Receiving",
        "Retrying an arrival correction after an audit failure records it exactly once.",
    ),
    "REC-013": (
        "Receiving",
        "Changed condition codes block handoff only when the prepared file includes those codes.",
    ),
    "REC-014": (
        "Receiving",
        "Correcting arrival conditions after handoff leaves the delivered file unchanged.",
    ),
    "REC-015": (
        "Receiving",
        "Omitting a container requires confirmation and opens a question without starting custody.",
    ),
    "REC-016": (
        "Receiving",
        "Dispatch saves one line per expected container and one request per test, "
        "including tests on omitted containers.",
    ),
    "REC-017": (
        "Receiving",
        "The collection window uses the laboratory time zone recorded at dispatch.",
    ),
    "REC-018": (
        "Receiving",
        "A collection outside the visit window opens timing questions only for sent containers.",
    ),
    "REC-019": (
        "Receiving",
        "Competing site and staff declarations for one visit save one manifest "
        "and one matching declaration audit event.",
    ),
    "REC-020": (
        "Receiving",
        "Retrying dispatch after a custody audit failure records the manifest, "
        "requests, omissions and custody once.",
    ),
    "REC-021": (
        "Receiving",
        "Assigning a discrepancy requires a receiving role and current study access.",
    ),
    "REC-022": (
        "Receiving",
        "Only an active member of the study’s receiving team can take ownership of a discrepancy.",
    ),
    "REC-023": (
        "Receiving",
        "An assignment must change the owner and use a listed reason.",
    ),
    "REC-024": (
        "Receiving",
        "Open discrepancies return to the unassigned queue when the owner loses access, "
        "with the previous owner still in the history.",
    ),
    "REC-025": (
        "Receiving",
        "Competing assignments of the same discrepancy revision save one owner "
        "and one matching audit event.",
    ),
    "REC-026": (
        "Receiving",
        "An audit failure preserves the previous owner and a retry records the reassignment once.",
    ),
    "REC-027": (
        "Receiving",
        "Recording an aliquot requires a receiving role and current study access.",
    ),
    "REC-028": ("Receiving", "A study lock blocks new aliquot records."),
    "REC-029": ("Receiving", "Only an accepted primary container can have aliquots."),
    "REC-030": (
        "Receiving",
        "An aliquot keeps its parent’s visit and specimen type without duplicating test requests.",
    ),
    "REC-031": (
        "Receiving",
        "Competing entries for the same parent revision record only one aliquot and its custody.",
    ),
    "REC-032": (
        "Receiving",
        "After a custody audit failure, retrying with the same barcode records the aliquot "
        "and both audit events once.",
    ),
    "REC-033": (
        "Receiving",
        "Recording a custody transfer requires a receiving role and current study access.",
    ),
    "REC-034": ("Receiving", "A container cannot change custody before receipt."),
    "REC-035": (
        "Receiving",
        "A custody transfer cannot precede the latest movement or be in the future.",
    ),
    "REC-036": (
        "Receiving",
        "A custody transfer cannot move a container that is in storage.",
    ),
    "REC-037": (
        "Receiving",
        "A disposition instruction blocks custody transfers for the containers it covers.",
    ),
    "REC-038": ("Receiving", "A study lock blocks custody transfers."),
    "REC-039": (
        "Receiving",
        "Competing custody transfers for one container revision record one move "
        "and one matching audit event.",
    ),
    "REC-040": (
        "Receiving",
        "An audit failure preserves the previous location and a retry records the transfer once.",
    ),
    "REC-041": (
        "Receiving",
        "Deciding a timing hold requires a receiving role and current study access.",
    ),
    "REC-042": (
        "Receiving",
        "A timing hold requires an explicit choice to accept or reject and a reason.",
    ),
    "REC-043": (
        "Receiving",
        "A site reply invalidates a pending timing decision.",
    ),
    "REC-044": (
        "Receiving",
        "When timing is the only hold, acceptance allows result entry and rejection blocks it.",
    ),
    "REC-045": (
        "Receiving",
        "Competing timing decisions save one outcome with matching audit events "
        "for the discrepancy and specimen.",
    ),
    "REC-046": (
        "Receiving",
        "An audit failure leaves the timing hold in place and a retry records the decision once.",
    ),
    "RET-001": (
        "Retained specimens",
        "Removing a container from storage must commit with its audit event.",
    ),
    "RET-002": (
        "Retained specimens",
        "A box position cannot be reused before the prior occupant leaves.",
    ),
    "RET-003": (
        "Retained specimens",
        "Withdrawal notices require current access to the participant’s site.",
    ),
    "RET-004": (
        "Retained specimens",
        "Disposition requires approval by a supervisor other than the author.",
    ),
    "RET-005": (
        "Retained specimens",
        "Destruction after closeout frees the position and preserves custody history.",
    ),
    "RET-006": (
        "Retained specimens",
        "Moving a packed container invalidates the shipment’s pick list.",
    ),
    "RET-007": (
        "Retained specimens",
        "A failed dispatch audit preserves existing storage placements.",
    ),
    "RET-008": (
        "Retained specimens",
        "Only one study can claim a shared box position at a time.",
    ),
    "RET-009": (
        "Retained specimens",
        "A move and a removal cannot both use the same container revision.",
    ),
    "RET-010": (
        "Retained specimens",
        "Storing an aliquot outside its required condition needs a reason after closeout.",
    ),
    "RET-011": (
        "Retained specimens",
        "Ending a study assignment prevents further storage placements for that study.",
    ),
    "RET-012": (
        "Retained specimens",
        "An occupied box cannot be retired.",
    ),
    "RET-013": (
        "Retained specimens",
        "Adding a box invalidates a pending confirmation to retire its unit.",
    ),
    "RET-014": (
        "Retained specimens",
        "The box grid hides barcodes outside the reader’s current study access.",
    ),
    "RET-015": (
        "Retained specimens",
        "The inventory and its CSV include only the selected study’s stored containers.",
    ),
    "RET-016": (
        "Retained specimens",
        "Each inventory download records the reader and study.",
    ),
    "RET-017": (
        "Retained specimens",
        "Correcting a retention rule requires the current rule and a reason.",
    ),
    "RET-018": (
        "Retained specimens",
        "An instruction for a site excludes later arrivals at that site.",
    ),
    "RET-019": (
        "Retained specimens",
        "An instruction blocks aliquoting and removal for analysis before approval.",
    ),
    "RET-020": (
        "Retained specimens",
        "Ending a study assignment prevents execution of an approved instruction.",
    ),
    "RET-021": (
        "Retained specimens",
        "Disposition approval must commit with its audit event.",
    ),
    "RET-022": (
        "Retained specimens",
        "A storage move invalidates a pending return or shipment confirmation.",
    ),
    "RET-023": (
        "Retained specimens",
        "Only one competing instruction can cover the same container.",
    ),
    "RET-024": (
        "Retained specimens",
        "Concurrent dispositions record only one final custody event per container.",
    ),
    "RET-025": (
        "Retained specimens",
        "An instruction blocks first results even if staff already previewed the CSV.",
    ),
    "RET-026": (
        "Retained specimens",
        "An instruction blocks new repeat requests but allows corrections to released results.",
    ),
    "RET-027": (
        "Retained specimens",
        "A pending repeat requires confirmation that measurement preceded the instruction.",
    ),
    "RET-028": (
        "Retained specimens",
        "Packing requires an approved shipping or return instruction.",
    ),
    "RET-029": (
        "Retained specimens",
        "A return can include only containers from the selected study site.",
    ),
    "RET-030": (
        "Retained specimens",
        "Cancelling with a reason releases the containers and preserves the original pick list.",
    ),
    "RET-031": (
        "Retained specimens",
        "Concurrent packing attempts can reserve the same containers only once.",
    ),
    "RET-032": (
        "Retained specimens",
        "Dispatch and cancellation cannot both succeed for the same shipment.",
    ),
    "RET-033": (
        "Retained specimens",
        "Dispatch after closeout records final custody and frees each packed container’s position.",
    ),
    "RET-034": (
        "Retained specimens",
        "The shipment manifest preserves the parent barcode for each aliquot.",
    ),
    "RET-035": (
        "Retained specimens",
        "Downloading a shipment manifest requires a receiving role and current study access.",
    ),
    "RET-036": (
        "Retained specimens",
        "Each manifest download records the reader and the dispatch.",
    ),
    "RET-037": (
        "Retained specimens",
        "Only shipped barcodes may be reported missing or damaged, once each.",
    ),
    "RET-038": (
        "Retained specimens",
        "Concurrent replies to one dispatch save one receipt and one audit event.",
    ),
    "RET-039": (
        "Retained specimens",
        "An audit failure leaves the dispatch open for a receipt retry.",
    ),
    "RET-040": (
        "Retained specimens",
        "Resolving a shipment discrepancy requires a reason and preserves the recipient’s reply.",
    ),
    "RET-041": (
        "Retained specimens",
        "A withdrawal notice requires the visit’s participant code and a date no later than today.",
    ),
    "RET-042": (
        "Retained specimens",
        "Competing withdrawal notices for one participant leave one pending notice and one "
        "audit event, even for different dates.",
    ),
    "RET-043": (
        "Retained specimens",
        "After closeout, a site can report a withdrawal and the laboratory can issue an "
        "instruction limited to that participant.",
    ),
    "RET-044": (
        "Retained specimens",
        "Reviewing a withdrawal notice requires a study manager or supervisor role and "
        "current access to the notice’s study.",
    ),
    "RET-045": (
        "Retained specimens",
        "Closing a withdrawal notice without an instruction requires a reason the site cannot see.",
    ),
    "RET-046": (
        "Retained specimens",
        "Competing decisions on one withdrawal notice save one response and one review event.",
    ),
    "RET-047": (
        "Retained specimens",
        "If the audit fails, the site can retry the withdrawal without leaving a duplicate notice.",
    ),
    "RET-048": (
        "Retained specimens",
        "A failed review audit leaves the withdrawal notice pending for retry and saves "
        "no disposition instruction.",
    ),
    "MSK-001": (
        "Result masking",
        "Only personal accounts with the right role, study access and masking capability can "
        "manage result masking.",
    ),
    "MSK-002": (
        "Result masking",
        "Managers cannot grant themselves access to masked results.",
    ),
    "MSK-003": (
        "Result masking",
        "Protecting a test covers the same code across protocol versions, regardless of case.",
    ),
    "MSK-004": (
        "Result masking",
        "Managers must confirm their identity to protect tests, grant access or revoke it.",
    ),
    "MSK-005": (
        "Result masking",
        "A change to the protected tests invalidates a pending grant.",
    ),
    "MSK-006": (
        "Result masking",
        "A new access grant invalidates a pending decision to protect a test.",
    ),
    "MSK-007": (
        "Result masking",
        "A study lock blocks new protections and grants but allows revocation.",
    ),
    "MSK-008": (
        "Result masking",
        "Competing decisions to make the same masking change can succeed only once.",
    ),
    "MSK-009": (
        "Result masking",
        "Masking decisions require a reason that stays out of the study audit event.",
    ),
    "MSK-010": (
        "Result masking",
        "An audit failure rolls back the masking decision and the study revision.",
    ),
    "MSK-011": (
        "Result masking",
        "If the audit write fails, sites keep seeing the result until protection succeeds.",
    ),
    "RES-001": ("Results", "Numeric revisions preserve the entered decimal places and unit."),
    "RES-002": ("Results", "An account that entered any revision cannot review the request."),
    "RES-003": ("Results", "A quality hold requires a reason and prevents release."),
    "RES-004": ("Results", "A pending correction suspends the previous release for export."),
    "RES-005": ("Results", "Entry and review each commit together with their audit event."),
    "RES-006": ("Results", "A correction leaves other tests on the same container unchanged."),
    "RES-007": (
        "Results",
        "Correcting a reference range preserves the original release comparison.",
    ),
    "RES-008": ("Results", "A repeat cannot report a held, returned or unrelated observation."),
    "RES-009": ("Results", "With signing enabled, a corrected release requires a new signature."),
    "RES-010": (
        "Results",
        "A lapse in eligibility ends access to masked results until a new grant.",
    ),
    "RES-011": (
        "Results",
        "Requesting a repeat requires a result entry role and current study access.",
    ),
    "RES-012": (
        "Results",
        "An audit failure rolls back the repeat request and the study revision.",
    ),
    "RES-013": (
        "Results",
        "Competing repeat and review forms for the same result cannot both succeed.",
    ),
    "RES-014": (
        "Results",
        "Competing entries for one repeat save one observation and one submission event.",
    ),
    "RES-015": (
        "Results",
        "A pending repeat blocks handoff of a file prepared with the previous release.",
    ),
    "RES-016": (
        "Results",
        "Releasing a repeat requires the reviewer to choose an observation and give a reason.",
    ),
    "RES-017": (
        "Results",
        "The sponsor file uses the selected observation’s precision and reference limits.",
    ),
    "RES-018": (
        "Results",
        "A correction revises the selected observation without increasing the repeat count.",
    ),
    "RES-019": (
        "Results",
        "CSV confirmation requires the original uploader and current study access.",
    ),
    "RES-020": (
        "Results",
        "An altered or expired CSV preview cannot submit results.",
    ),
    "RES-021": (
        "Results",
        "If a test is masked for the uploader, CSV preview stops before checking any values.",
    ),
    "RES-022": (
        "Results",
        "A CSV preview identifies the line that repeats a barcode and test code pair.",
    ),
    "RES-023": (
        "Results",
        "CSV import preserves decimal places, leading zeros in codes and qualitative text.",
    ),
    "RES-024": (
        "Results",
        "If one specimen becomes ineligible after preview, the whole CSV import stops.",
    ),
    "RES-025": (
        "Results",
        "CSV confirmation submits first results without releasing them.",
    ),
    "RES-026": (
        "Results",
        "Each CSV submission event identifies the batch and line without the value or reason.",
    ),
    "RES-027": (
        "Results",
        "An audit failure rolls back the CSV import so a valid preview can be retried.",
    ),
    "RES-028": (
        "Results",
        "A competing manual entry cannot cause a partial CSV import.",
    ),
    "RES-029": (
        "Results",
        "When two CSV imports compete for one request, only one complete file is saved.",
    ),
    "RES-030": (
        "Results",
        "Only an independent reviewer with study access can close or reopen a test request.",
    ),
    "RES-031": ("Results", "Closing or reopening a test request requires a reason."),
    "RES-032": (
        "Results",
        "A pending review or a previous release prevents closure without a result.",
    ),
    "RES-033": (
        "Results",
        "Reopening a test request restores its previous state and keeps both decisions.",
    ),
    "RES-034": (
        "Results",
        "Earlier decisions to close or reopen a test request cannot be edited or deleted.",
    ),
    "RES-035": (
        "Results",
        "Masking hides the closure reason and blocks reopening without a current grant.",
    ),
    "RES-036": ("Results", "A study lock blocks test request closure and reopening."),
    "RES-037": (
        "Results",
        "Reopening before first entry invalidates earlier entry and closure forms.",
    ),
    "RES-038": (
        "Results",
        "A closure and a competing first entry for the same request cannot both succeed.",
    ),
    "RES-039": (
        "Results",
        "Competing closures or reopenings save one decision and one matching audit event.",
    ),
    "RES-040": (
        "Results",
        "Retrying closure or reopening after an audit failure records the decision once.",
    ),
    "RNG-001": (
        "Reference ranges",
        "Range changes require study access and a study manager or supervisor role.",
    ),
    "RNG-002": (
        "Reference ranges",
        "A correction preserves the original limits, precision and audit history.",
    ),
    "RNG-003": (
        "Reference ranges",
        "A correction without its audit event cannot replace the current range.",
    ),
    "RNG-004": (
        "Reference ranges",
        "Only one of two concurrent first versions of a range can take effect.",
    ),
    "RNG-005": (
        "Reference ranges",
        "The collection date takes precedence over the receipt date when selecting a range.",
    ),
    "RNG-006": (
        "Reference ranges",
        "Without a collection date, numeric results use the range for the receipt date.",
    ),
    "RNG-007": (
        "Reference ranges",
        "Numeric comparisons use exact decimals and include both limits.",
    ),
    "RNG-008": (
        "Reference ranges",
        "A change to the applicable range invalidates a pending manual entry.",
    ),
    "RNG-009": (
        "Reference ranges",
        "Correcting an applicable range invalidates the entire CSV or instrument preview.",
    ),
    "RNG-010": (
        "Reference ranges",
        "A correction flags a release for review only when its range indicator changes.",
    ),
    "RNG-011": (
        "Reference ranges",
        "Masking hides the limits, indicator and correction warning.",
    ),
    "RNG-012": (
        "Reference ranges",
        "Sponsor files with range columns keep the released limits and indicator after correction.",
    ),
    "SIG-001": (
        "Result signatures",
        "Only administrators can change the result signature rule.",
    ),
    "SIG-002": (
        "Result signatures",
        "Changing the signature rule requires a reason and records the previous setting.",
    ),
    "SIG-003": (
        "Result signatures",
        "The first rule change waits for transactions holding the default rule.",
    ),
    "SIG-004": (
        "Result signatures",
        "Changing the signature rule invalidates an open release form.",
    ),
    "SIG-005": (
        "Result signatures",
        "A wrong password records a failed attempt and leaves the result awaiting review.",
    ),
    "SIG-006": (
        "Result signatures",
        "A password change before the release transaction invalidates the earlier check.",
    ),
    "SIG-007": (
        "Result signatures",
        "Returning a result for correction requires no signature.",
    ),
    "SIG-008": (
        "Result signatures",
        "A repeat signature identifies the selected observation and the reviewed revision.",
    ),
    "SIG-009": (
        "Result signatures",
        "Result signatures cannot be edited or deleted.",
    ),
    "SIG-010": (
        "Result signatures",
        "After an audit failure, retrying saves one review, one signature and one release event.",
    ),
    "DEC-001": (
        "Decision signatures",
        "Changing the signing rule invalidates open study lock and handoff forms.",
    ),
    "DEC-002": (
        "Decision signatures",
        "A password change during a handoff invalidates the earlier password check.",
    ),
    "DEC-003": (
        "Decision signatures",
        "Audit entries link to signed decisions without copying their reasons or references.",
    ),
    "DEC-004": (
        "Decision signatures",
        "History flags a mismatch when a decision differs from its signed facts.",
    ),
    "DEC-005": (
        "Decision signatures",
        "Handoff history flags a missing signature after a restore.",
    ),
    "DEC-006": (
        "Decision signatures",
        "After an audit failure, retrying saves one decision, one signature and one audit entry.",
    ),
    "ALT-001": (
        "Alert notifications",
        "Recording a notification requires a review role and current study access.",
    ),
    "ALT-002": (
        "Alert notifications",
        "A reviewer without a masking grant cannot view or act on a protected alert.",
    ),
    "ALT-003": (
        "Alert notifications",
        "Each alert revision stays pending until it has its own notification decision.",
    ),
    "ALT-004": (
        "Alert notifications",
        "A decision not to notify the site requires a reason.",
    ),
    "ALT-005": (
        "Alert notifications",
        "A notification correction requires a reason and preserves the previous decision.",
    ),
    "ALT-006": (
        "Alert notifications",
        "A failed audit write rolls back the notification decision.",
    ),
    "ALT-007": (
        "Alert notifications",
        "The site sees notification details only for the reported observation.",
    ),
    "SIT-001": ("Site results", "Recipients see only selected tests at their authorized sites."),
    "SIT-002": ("Site results", "Sites cannot read unreleased values or their review reasons."),
    "SIT-003": ("Site results", "Protecting a test hides its results from the site immediately."),
    "SIT-004": ("Site results", "Each recipient acknowledges corrections separately."),
    "SIT-005": ("Site results", "Correction emails omit study details."),
    "SIT-006": (
        "Site results",
        "A correction supersedes issued reports without changing their files.",
    ),
    "SIT-007": ("Site results", "Losing access to one test blocks the entire issued report."),
    "SIT-008": (
        "Site results",
        "Only the account that issued a report can reopen or download it in the portal.",
    ),
    "SIT-009": (
        "Site results",
        "A cumulative report includes visible releases across visits for one participant.",
    ),
    "SIT-010": (
        "Site results",
        "A visit report includes only visible releases from the selected visit.",
    ),
    "SIT-011": (
        "Site results",
        "Study lock prevents new reports but leaves issued reports available for download.",
    ),
    "SIT-012": (
        "Site results",
        "A failed audit write rolls back the report, its lines and the study revision.",
    ),
    "SIT-013": (
        "Site results",
        "Issuing a report rechecks test visibility after a concurrent study change.",
    ),
    "SIT-014": (
        "Site results",
        "A later signed release cannot restore portal access to an unsigned report.",
    ),
    "SIT-015": (
        "Site results",
        "Acknowledging one corrected release leaves newer corrections pending.",
    ),
    "SIT-016": (
        "Site results",
        "Acknowledging a correction requires current access to the result and an open study.",
    ),
    "SIT-017": (
        "Site results",
        "When signing is required, an unsigned previous release blocks acknowledgement.",
    ),
    "SIT-018": (
        "Site results",
        "An invalid current signature prevents acknowledgement of earlier corrections.",
    ),
    "SIT-019": (
        "Site results",
        "Concurrent retries save one acknowledgement and audit event per recipient and release.",
    ),
    "SIT-020": (
        "Site results",
        "An audit failure rolls back the acknowledgement and the study revision.",
    ),
    "SIT-021": (
        "Site results",
        "Only a committed, visible correction can trigger a reminder.",
    ),
    "SIT-022": (
        "Site results",
        "Before sending a reminder, the system rechecks email settings and unseen corrections.",
    ),
    "SIT-023": (
        "Site results",
        "Changing visible tests or recipients requires study access and a study manager "
        "or supervisor role.",
    ),
    "SIT-024": (
        "Site results",
        "Adding a recipient requires current portal access to the selected study site.",
    ),
    "SIT-025": (
        "Site results",
        "A change to visible tests or recipients invalidates earlier sharing confirmations.",
    ),
    "SIT-026": (
        "Site results",
        "After study lock, managers can hide tests and remove recipients but cannot add either.",
    ),
    "SIT-027": (
        "Site results",
        "Competing changes to the same site result settings save one decision and one audit event.",
    ),
    "SIT-028": (
        "Site results",
        "If the audit write fails, a sharing decision leaves site access and the study revision "
        "unchanged.",
    ),
    "SIT-029": (
        "Site results",
        "An expired recipient renewal cannot restore an earlier grant.",
    ),
    "EXC-001": (
        "File exchanges",
        "Instrument confirmation rechecks study access and the target revision.",
    ),
    "EXC-002": ("File exchanges", "Downloading an EDC package does not record a handoff."),
    "EXC-003": ("File exchanges", "The offline mapping retains each source value and release ID."),
    "EXC-004": (
        "File exchanges",
        "Every EDC receipt row must match the selected transfer and the full package checksum.",
    ),
    "EXC-005": (
        "File exchanges",
        "An EDC receipt retry rechecks the frozen file before returning a saved comparison.",
    ),
    "EXC-006": (
        "File exchanges",
        "EDC receipt comparisons and retries require a transfer role and current study access.",
    ),
    "EXC-007": (
        "File exchanges",
        "Changing an EDC receipt file requires a new receipt number for that transfer.",
    ),
    "EXC-008": (
        "File exchanges",
        "Concurrent uploads with the same EDC receipt number save one comparison per transfer.",
    ),
    "EXC-009": (
        "File exchanges",
        "A corrected EDC receipt leaves earlier findings open until review.",
    ),
    "EXC-010": (
        "File exchanges",
        "Retrying an EDC receipt after an audit failure saves one comparison and one audit event.",
    ),
    "EXC-011": (
        "File exchanges",
        "A study lock blocks EDC receipt retries but allows downloads of the archived package.",
    ),
    "EXC-012": (
        "File exchanges",
        "A malformed instrument file consumes no attempt.",
    ),
    "EXC-013": (
        "File exchanges",
        "A rejected instrument file withholds valid rows and saves no results.",
    ),
    "EXC-014": (
        "File exchanges",
        "Resubmitting the exact instrument file returns its original receipt.",
    ),
    "EXC-015": (
        "File exchanges",
        "Different files cannot share an instrument attempt within the same study and run.",
    ),
    "EXC-016": (
        "File exchanges",
        "Each study keeps its own instrument receipts for the same source, run and attempt.",
    ),
    "EXC-017": (
        "File exchanges",
        "Concurrent retries of the same instrument attempt save only one receipt.",
    ),
    "EXC-018": (
        "File exchanges",
        "A competing manual entry cannot cause a partial instrument import.",
    ),
    "EXC-019": (
        "File exchanges",
        "Retrying after an audit failure saves one instrument receipt and one receipt event.",
    ),
    "EXC-020": (
        "File exchanges",
        "Viewing or downloading an instrument receipt requires an entry role and study access.",
    ),
    "EXC-021": (
        "File exchanges",
        "In a protected study, instrument retries and receipts require a current masking grant.",
    ),
    "EXC-022": (
        "File exchanges",
        "Instrument receipts and their line outcomes cannot be edited or deleted.",
    ),
    "TRF-001": ("Transfers", "Preparation checks the preview against current released rows."),
    "TRF-002": ("Transfers", "A pending correction blocks handoff of the affected file."),
    "TRF-003": ("Transfers", "Reissues and corrections refer back to the earlier delivery."),
    "TRF-004": ("Transfers", "Row acknowledgements leave the batch decision separate."),
    "TRF-005": ("Transfers", "Only a sent batch can receive a single final response."),
    "TRF-006": ("Transfers", "A signed handoff binds the file checksum and delivery reference."),
    "TRF-007": (
        "Transfers",
        "Recording a final batch response requires a transfer role and current study access.",
    ),
    "TRF-008": (
        "Transfers",
        "Revoking a masking grant blocks both acceptance and rejection of a protected batch.",
    ),
    "TRF-009": (
        "Transfers",
        "Each final response needs a reference and a rejection also needs a reason.",
    ),
    "TRF-010": (
        "Transfers",
        "Competing acceptance and rejection of one batch save one response and one audit event.",
    ),
    "TRF-011": (
        "Transfers",
        "After an audit failure the batch still awaits a response and a retry records it once.",
    ),
    "TRF-012": (
        "Transfers",
        "Rejection makes an unchanged release available for reissue against the rejected batch.",
    ),
    "TRF-013": (
        "Transfers",
        "Accepting a batch leaves outstanding acknowledgement findings in the review queue.",
    ),
    "TRF-014": (
        "Transfers",
        "Revising a transfer specification requires a transfer role and current study access.",
    ),
    "TRF-015": (
        "Transfers",
        "If any test is protected, changing the specification requires a current masking grant.",
    ),
    "TRF-016": (
        "Transfers",
        "Sponsor codes must be distinct and cover exactly the published tests.",
    ),
    "TRF-017": (
        "Transfers",
        "A new specification invalidates the previous preview even when the CSV is unchanged.",
    ),
    "TRF-018": (
        "Transfers",
        "A prepared file blocks specification changes until staff record a handoff or void it.",
    ),
    "TRF-019": (
        "Transfers",
        "Revising the specification preserves earlier CSV and EDC downloads byte for byte.",
    ),
    "TRF-020": (
        "Transfers",
        "Competing edits to one specification save one new version and one matching audit event.",
    ),
    "TRF-021": (
        "Transfers",
        "Retrying a specification change after an audit failure records the new version once.",
    ),
    "TRF-022": (
        "Transfers",
        "Voiding a prepared transfer requires a transfer role and current study access.",
    ),
    "TRF-023": (
        "Transfers",
        "If any test is protected, handoff and voiding require a current masking grant.",
    ),
    "TRF-024": (
        "Transfers",
        "Voiding a transfer requires a reason recorded with the staff member who voided it.",
    ),
    "TRF-025": (
        "Transfers",
        "A void and a competing handoff save one decision and one matching audit event.",
    ),
    "TRF-026": (
        "Transfers",
        "After an audit failure the file stays prepared and a retry records the void once.",
    ),
    "TRF-027": (
        "Transfers",
        "A voided file cannot be downloaded or handed off, but its frozen rows remain in history.",
    ),
    "TRF-028": (
        "Transfers",
        "A voided transfer never counts as a previous delivery for a replacement file.",
    ),
    "ACK-001": (
        "Sponsor reconciliation",
        "Only delivered transfers can receive acknowledgements.",
    ),
    "ACK-002": (
        "Sponsor reconciliation",
        "Comparison and review require a transfer role and current study access.",
    ),
    "ACK-003": (
        "Sponsor reconciliation",
        "Only release IDs in the selected delivery can match acknowledgement rows.",
    ),
    "ACK-004": (
        "Sponsor reconciliation",
        "Repeated release IDs count once and retain all their CSV line numbers.",
    ),
    "ACK-005": (
        "Sponsor reconciliation",
        "A malformed acknowledgement leaves no comparison or audit event.",
    ),
    "ACK-006": (
        "Sponsor reconciliation",
        "Each comparison with findings needs its own review and reason.",
    ),
    "ACK-007": (
        "Sponsor reconciliation",
        "Concurrent retries create only one comparison and one review for the same file.",
    ),
    "ACK-008": (
        "Sponsor reconciliation",
        "An audit failure rolls back the comparison and findings or the review.",
    ),
    "ACK-009": (
        "Sponsor reconciliation",
        "Revoking access to a protected file blocks retries and review of its acknowledgement.",
    ),
    "REV-001": ("Study review", "Metrics and downloads require both role and study access."),
    "REV-002": ("Study review", "The study median pools collection-to-receipt times across sites."),
    "REV-003": ("Study review", "An audit review with findings requires a follow-up reference."),
    "REV-004": ("Study review", "New study changes invalidate a pending audit review."),
    "REV-005": (
        "Study review",
        "Viewing, downloading and reviewing study history require both role and study access.",
    ),
    "REV-006": (
        "Study review",
        "Study history and CSV downloads hide protected results without a current grant.",
    ),
    "REV-007": (
        "Study review",
        "Losing access to part of the selected history invalidates a pending review.",
    ),
    "REV-008": (
        "Study review",
        "The history CSV includes every matching change across all pages.",
    ),
    "REV-009": (
        "Study review",
        "Opening study history and downloading its CSV each leave an access record.",
    ),
    "REV-010": (
        "Study review",
        "An audit failure rolls back the study history review.",
    ),
    "REV-011": (
        "Study review",
        "Resubmitting the same decision cannot create a second study history review.",
    ),
    "REV-012": (
        "Study review",
        "Recorded study history reviews cannot be edited or deleted.",
    ),
    "REV-013": (
        "Study review",
        "Receipt counts include shared and unexpected containers once each and exclude aliquots.",
    ),
    "REV-014": (
        "Study review",
        "Only the first entry after a repeat request for the same test counts as a repeat.",
    ),
    "REV-015": (
        "Study review",
        "Metrics, matching records and CSVs omit protected result values and reasons.",
    ),
    "REV-016": (
        "Study review",
        "The metrics CSV preserves site and study figures and leaves unavailable medians blank.",
    ),
    "REV-017": (
        "Study review",
        "Each metrics download records file access for the account and study.",
    ),
    "REV-018": (
        "Study review",
        "Visit counts and matching records respect the selected site and dates across pages.",
    ),
    "REV-019": (
        "Study review",
        "Receipt counts use the laboratory’s calendar day.",
    ),
    "REV-020": (
        "Study review",
        "Release to handoff times use the actual delivery date and time for a prior delivery.",
    ),
    "CLS-001": (
        "Study closeout",
        "A pending acknowledgement review blocks closeout even after acceptance.",
    ),
    "CLS-002": (
        "Study closeout",
        "An unresolved alert blocks closeout even when the result is masked.",
    ),
    "CLS-003": (
        "Study closeout",
        "A lock blocks receipt, result entry and sponsor transfer changes.",
    ),
    "CLS-004": (
        "Study closeout",
        "With signing enabled, locking and reopening each require a signature.",
    ),
    "CLS-005": (
        "Study closeout",
        "Viewing the checklist and locking a study require a management role and study access.",
    ),
    "CLS-006": (
        "Study closeout",
        "Study changes invalidate a confirmation even when checklist counts stay the same.",
    ),
    "CLS-007": (
        "Study closeout",
        "Only an assigned supervisor or an administrator can reopen a study.",
    ),
    "CLS-008": (
        "Study closeout",
        "Reopening requires a reason and an approval reference.",
    ),
    "CLS-009": (
        "Study closeout",
        "An audit failure rolls back the lock or reopening and its study revision.",
    ),
    "CLS-010": (
        "Study closeout",
        "Earlier closeout decisions cannot be edited or deleted.",
    ),
    "CLS-011": (
        "Study closeout",
        "A lock and a competing lock or draft edit cannot both succeed.",
    ),
    "CLS-012": (
        "Study closeout",
        "A pending repeat blocks closeout even after the sponsor accepted the earlier release.",
    ),
}
