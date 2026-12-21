# Read study visits and expected containers

Use this endpoint to check receipt and current storage from a laboratory system. It returns
coded visit and container data. It offers no writes, results or portal access.

## Issue and retire a token

1. As an administrator, open **API tokens** in the account menu and choose **Issue token**.
   Choose an active staff account with a study role. Use a distinct label without study or
   personal details. Choose an end date from today through 365 days ahead, inclusive.
2. Confirm your identity if prompted. Copy the secret from this response into the caller’s
   secret store. You cannot recover it later. Never place it in a URL, log, email or script.
3. Send requests over HTTPS with the header `Authorization: Bearer <secret>`. Forward this
   header through the reverse proxy. Exclude it and response bodies from logging.
4. Check **Last used** on **API tokens**. The owner or an administrator can choose **Revoke**
   and confirm. To rotate, issue a new token under a different label, switch the caller,
   then revoke the old token.

The token works through its end date in laboratory time. Changing the time zone later
leaves the expiry instant unchanged. It uses the owner’s current access
on each request. Study managers, supervisors, accessioning and client services staff, analysts,
reviewers and data managers need an active assignment. Administrators can read all studies.
Study locks permit reads. Losing a role or assignment or deactivating an account removes
the corresponding access. Restoring it can restore access with the same unexpired token.
Revocation is permanent. Browser sessions and passwords have a separate lifetime.

For a [local demonstration](../README.md#try-it-with-docker), sign in as `demo_admin`,
issue to `demo_data_manager` and use the numeric ID in the address of the **AURORA-01**
study page. Find barcode `AUR-001-B` in box `BOX-2`. Check the token’s last use, revoke
the token and repeat the request to see a 401 response.

## Request and paging

`GET /api/v1/studies/{study_id}/visits/`

Start without a query string. The response contains up to 50 visits in increasing ID order.
If `next_after` is a number, send it as `?after=42` (substitute that number) to continue
strictly after that visit. Stop at null. The only accepted parameter is a single nonnegative
decimal integer named `after` (up to 19 digits and at most 9223372036854775807).
Each page reads one snapshot. Changes between requests can affect later pages. Start again
to see changes to earlier visits.

## JSON response

| Field | Type | Meaning |
| --- | --- | --- |
| study_id | integer | Requested study |
| next_after | integer or null | Cursor for the next page |
| visits | array | Zero or more visits |
| visits[].id | integer | Visit ID |
| participant_code | string | Coded participant within this study |
| visit, time_point | strings | Original visit plan name and time point, with an empty string if no time point |
| scheduled_on | string | Scheduled date in YYYY-MM-DD format |
| status | string | Visit state of `scheduled`, `missed` or `cancelled` |
| containers | array | One entry per planned container, including shared containers once. Excludes unexpected items and child aliquots. |
| containers[].requirement_id | integer | The first requirement in the container group. Pair with the visit ID to identify the expected container. |
| specimen_type | string | Planned specimen type |
| barcode | string or null | Recorded barcode if available |
| status | string | `expected` before a manifest, then `declared`, `not_sent`, `missing`, `accepted`, `kit`, `timing`, `held` or `rejected`. The visit status still applies. |
| received_at | string or null | UTC receipt timestamp in ISO 8601 if recorded |
| storage | object or null | Current placement only. Null when no longer stored or never placed. |
| storage.unit, storage.box | string, nullable string | Unit code and optional box code |
| storage.row, storage.column | integer or null | One-based position or null for unit-only storage |

Example using invented codes

```json
{
  "study_id": 7,
  "next_after": null,
  "visits": [
    {
      "id": 42,
      "participant_code": "P-012",
      "visit": "Baseline",
      "time_point": "Morning",
      "scheduled_on": "2026-11-03",
      "status": "scheduled",
      "containers": [
        {
          "requirement_id": 8,
          "specimen_type": "Matrix A",
          "barcode": "EX-012-A",
          "status": "accepted",
          "received_at": "2026-11-03T16:10:00Z",
          "storage": {"unit": "FZ-01", "box": "BOX-2", "row": 1, "column": 3}
        }
      ]
    }
  ]
}
```

## Errors and access records

| HTTP status | JSON error | Action |
| --- | --- | --- |
| 400 | invalid_query | Check the cursor and remove extra parameters. |
| 401 | invalid_token | Check the header, expiry, revocation, account status and study role. |
| 404 | not_found | Check the study ID and assignment. An inaccessible study gives the same answer as an unknown one. |
| 405 | method_not_allowed | Use GET. The web service may reject unsafe methods earlier with a CSRF error. |
| 429 | rate_limited | Wait 60 seconds before retrying. The limits are 60 requests per token and 30 failed credential lookups per client address per minute. |

Errors from this endpoint use a single `error` string. Each authenticated GET leaves an access
record with the owner, token ID, label, time and the response’s `X-Request-ID`. A successful
page records the study ID. A refused request records the token check alone. To trace a request
in a database review, match the header to `core_accessrecord.request_ref` and check
`api_token_label`. Access records exclude the response contents.
