"""Compare all result revisions and independent decisions across a backup and restore."""

from core.management.inventory import HistoryInventoryCommand
from results.models import RepeatRequest, Result, ResultReview


class Command(HistoryInventoryCommand):
    help = "Print or compare counts and digests of result revisions, repeats and review decisions."
    label = "result"
    tables = {"results": Result, "reviews": ResultReview, "repeats": RepeatRequest}
