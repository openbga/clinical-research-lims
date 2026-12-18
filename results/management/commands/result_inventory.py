"""Compare all result revisions and independent decisions across a backup and restore."""

from core.management.inventory import HistoryInventoryCommand
from results.models import Result, ResultReview


class Command(HistoryInventoryCommand):
    help = "Print or compare counts and digests of all result revisions and review decisions."
    label = "result"
    tables = {"results": Result, "reviews": ResultReview}
