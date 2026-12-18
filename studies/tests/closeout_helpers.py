"""Create confirmations and sponsor histories through the supported services."""

from studies import closeout
from transfers import services as transfers
from transfers.models import State
from transfers.selectors import preview


def sheet(user, study):
    return closeout.checklist(actor=user, study_id=study.pk)


def lock(user, study, token=None, reason="Laboratory review finished"):
    return closeout.decide(
        actor=user,
        study_id=study.pk,
        token=token if token is not None else sheet(user, study).token,
        intent="lock",
        reason=reason,
    )


def reopen(user, study, token, reference="EX-71", reason="Correction requested"):
    return closeout.decide(
        actor=user,
        study_id=study.pk,
        intent="reopen",
        token=token,
        reason=reason,
        approval_reference=reference,
    )


def prepare(t):
    t.batch = transfers.prepare(**t.scope, token=preview(t.supervisor, t.study).token)
    t.target = dict(**t.scope, transfer_id=t.batch.pk)
    t.reply = f"transfer,release,status\n{t.batch},{t.release.pk},accepted\n".encode()


def deliver(t):
    prepare(t)
    transfers.record_step(**t.target, action=State.SENT, reference="EX-DELIVERY")
    transfers.record_step(**t.target, action=State.ACCEPTED, reference="EX-DECISION")
