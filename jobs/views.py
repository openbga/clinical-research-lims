"""The Scheduled jobs page (administrators only).

The overview reads jobs.selectors: each job's last run and the email notices that need attention.
A notice names its record, and whom it was for, only when the reader may open the record
(selectors.notices_needing_attention)."""

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils.translation import gettext, gettext_lazy, ngettext_lazy, pgettext

from accounts.roles import require_role

from . import selectors
from .models import JobOutcome, NoticeStatus
from .outbox import mail_enabled

TITLE = gettext_lazy("Scheduled jobs")

# What a notice was about, by event code (the events of accounts.security_notices). Feature work
# adds the events of its own notice topics.
EVENT_LABELS = {
    "password_marked_compromised": gettext_lazy("Password marked as compromised"),
    "authenticator_removed": gettext_lazy("Authenticator removed"),
    "authenticator_added": gettext_lazy("Authenticator added"),
    "recovery_codes_replaced": gettext_lazy("New recovery codes"),
    "kit_shipment_sent": gettext_lazy("Kit shipment sent"),
    "result_corrected": gettext_lazy("Result corrected"),
}

# A job's last-run counts in words. Keys not listed are left out.
COUNT_WORDS = {
    "notices": ngettext_lazy("%(count)s notice recorded", "%(count)s notices recorded", "count"),
    "sent": ngettext_lazy("%(count)s notice sent", "%(count)s notices sent", "count"),
    "retrying": ngettext_lazy("%(count)s notice to retry", "%(count)s notices to retry", "count"),
    "failed": ngettext_lazy("%(count)s notice failed", "%(count)s notices failed", "count"),
    "not_sent": ngettext_lazy("%(count)s notice not sent", "%(count)s notices not sent", "count"),
    "kept_removed": ngettext_lazy(
        "%(count)s kept copy of typing removed", "%(count)s kept copies of typing removed", "count"
    ),
    "busy": gettext_lazy("%(count)s left for the next run"),
    "left_for_next_run": ngettext_lazy(
        "%(count)s notice left for the next run (the mail server failed three times in a row)",
        "%(count)s notices left for the next run (the mail server failed three times in a row)",
        "count",
    ),
}


OUTCOMES = {
    JobOutcome.SUCCEEDED: (gettext_lazy("Succeeded"), "success"),
    JobOutcome.FAILED: (gettext_lazy("Failed"), "danger"),
    JobOutcome.RUNNING: (gettext_lazy("Running"), "progress"),
}


def require_admin(user):
    require_role(user, "admin")


def counts_text(counts):
    """'3 notices sent, 1 notice to retry', or 'Nothing to do'."""
    counts = counts or {}
    parts = []
    for key, label in COUNT_WORDS.items():
        count = int(counts.get(key) or 0)
        if count:
            parts.append(label % {"count": count})
    return ", ".join(parts) or gettext("Nothing to do")


def _job(row):
    state = row.state
    outcome = OUTCOMES.get(state.last_outcome) if state and not row.never_run else None
    return {
        "label": row.job.label,
        "summary": row.job.summary,
        "started_at": None if row.never_run else state.last_started_at,
        "outcome": outcome[0] if outcome else "",
        "tone": outcome[1] if outcome else "",
        "error": state.last_error if row.failed else "",
        "failures": state.consecutive_failures if row.failed else 0,
        "did": counts_text(state.last_counts)
        if state and state.last_outcome == JobOutcome.SUCCEEDED
        else "",
    }


def recipient_label(user):
    """Who a notice was for: the full name, else the username, never anything that holds an
    email address (an account can use its address as its username, or type it as its name):
    then "Account" and its number."""
    for label in (user.get_full_name(), user.username):
        if label and "@" not in label:
            return label
    return gettext("Account %(number)s") % {"number": user.pk}


def _notice(notice):
    from accounts.security_notices import TOPIC as ACCOUNT_TOPIC

    url = getattr(notice, "url", None)  # set by notices_needing_attention
    named = url is not None
    recipient = notice.recipient
    return {
        "created_at": notice.created_at,
        "url": url,
        # A notice to a person about their own sign-in factors (accounts.security_notices): about
        # no record, and the page does not say whose account it was.
        "account": notice.topic == ACCOUNT_TOPIC,
        "reference": notice.reference if named else "",
        "recipient": recipient_label(recipient) if named else "",
        "events": ", ".join(
            str(EVENT_LABELS.get(code) or pgettext("notice event", "Other"))
            for code in notice.events
        ),
        "failed": notice.status == NoticeStatus.FAILED,
        "attempts": notice.attempts,
        "last_error": notice.last_error,
        "next_attempt_at": notice.next_attempt_at
        if notice.status == NoticeStatus.WAITING
        else None,
    }


@login_required
def overview(request):
    require_admin(request.user)
    rows = selectors.job_rows()
    status, latest = selectors.scheduler_status(rows)
    return render(
        request,
        "jobs/overview.html",
        {
            "page_title": TITLE,
            "scheduler": status,
            "latest_start": latest,
            "jobs": [_job(row) for row in rows],
            "counts": selectors.notice_counts(),
            "notices": [_notice(n) for n in selectors.notices_needing_attention(request.user)],
            "mail_enabled": mail_enabled(),
        },
    )
