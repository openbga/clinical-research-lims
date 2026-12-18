"""Study team members can read. Only the receiving team makes laboratory changes."""

from accounts.roles import has_role
from studies.permissions import READERS

RECEIVE_ROLES = ("supervisor", "client_services")
READ_ROLES = READERS
STORAGE_MANAGERS = ("supervisor",)


def can_receive(user):
    return has_role(user, *RECEIVE_ROLES)
