"""Shared constraints for text the lab sends unchanged in a sponsor transfer."""

import re
import unicodedata

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

# Results and their limits share the same exact, signed decimal format.
MAX_DIGITS = 24
MAX_DECIMALS = 12
DECIMAL = re.compile(rf"-?[0-9]{{1,{MAX_DIGITS - MAX_DECIMALS}}}(?:\.[0-9]{{1,{MAX_DECIMALS}}})?")


def validate_export_text(value):
    """Reject ambiguous spreadsheet cells at entry, before a source record is frozen."""
    normalized = unicodedata.normalize("NFKC", value).lstrip()
    if normalized.startswith(("=", "+", "-", "@")) or any(
        unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp") for char in value
    ):
        raise ValidationError(
            _("Use one line of text without control characters or a leading =, +, - or @ sign."),
            code="invalid_export_text",
        )
