"""Every shipped translation survives Django's catalog merging and locale fallback."""

from gettext import GNUTranslations

import pytest
from django.conf import settings
from django.utils import translation


def test_shipped_catalogs_match_django_runtime():
    root = settings.BASE_DIR
    languages = {
        translation.to_locale(code): code for code, _ in settings.LANGUAGES if code != "en"
    }
    failures = []
    for directory in (root / "locale", *sorted(root.glob("*/locale"))):
        paths = {
            path.parents[1].name: path for path in sorted(directory.glob("*/LC_MESSAGES/django.mo"))
        }
        if paths.keys() != languages.keys():
            failures.append(
                f"{directory.relative_to(root)}: expected locales {sorted(languages)}, "
                f"found {sorted(paths)}"
            )
        for locale, path in paths.items():
            if locale not in languages:
                continue
            with translation.override(languages[locale]), path.open("rb") as source:
                failures.extend(_mismatches(path.relative_to(root), GNUTranslations(source)))

    if failures:
        pytest.fail("\n".join(failures), pytrace=False)


def _mismatches(path, catalog):
    # Include million-based rules used by some of the shipped catalogs.
    counts = {}
    for count in (*range(200), 1_000_000, 2_000_000):
        counts.setdefault(catalog.plural(count), count)

    # GNUTranslations exposes runtime lookup but no public entry iterator. Its compiled
    # plural keys store the singular ID and form index, so use a distinct fallback ID.
    plural_fallback = "untranslated plural form"
    for key, expected in catalog._catalog.items():
        if key == "":  # The gettext metadata header isn't a message.
            continue
        if isinstance(key, tuple):
            message, index = key
            if index not in counts:
                yield f"{path}: {key!r} has no representative plural count"
                continue
            count = counts[index]
            context, separator, message_id = message.partition("\x04")
            if separator:
                actual = translation.npgettext(context, message_id, plural_fallback, count)
            else:
                actual = translation.ngettext(message, plural_fallback, count)
        else:
            context, separator, message_id = key.partition("\x04")
            actual = (
                translation.pgettext(context, message_id) if separator else translation.gettext(key)
            )
        if actual != expected:
            yield f"{path}: {key!r} expected {expected!r}, got {actual!r}"
