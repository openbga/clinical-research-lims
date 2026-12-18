"""Shared constraints for text the lab sends unchanged in a sponsor transfer."""

import unicodedata

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _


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
