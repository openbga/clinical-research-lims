"""Every shipped translation survives Django's catalog merging and locale fallback."""

from gettext import GNUTranslations

import pytest
from django.conf import settings
from django.utils import translation

from core import changelog
from core.templatetags.whats_new import release_note_label, release_note_text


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


@pytest.mark.parametrize("language", [code for code, _ in settings.LANGUAGES if code != "en"])
def test_whats_new_entries_have_active_contextual_translations(language):
    locale = translation.to_locale(language)
    path = settings.BASE_DIR / "core" / "locale" / locale / "LC_MESSAGES" / "django.mo"
    with path.open("rb") as source:
        catalog = GNUTranslations(source)

    failures = []
    with translation.override(language):
        for entry in changelog.read_entries():
            impact_label = changelog.IMPACTS[entry.impact]
            messages = (
                ("title", entry.title, "release note", release_note_text),
                ("summary", entry.summary, "release note", release_note_text),
                ("notes", entry.notes, "release note", release_note_text),
                ("type", entry.type_label, "release note label", release_note_label),
                ("impact", impact_label, "release note label", release_note_label),
                ("area", entry.area, "release note label", release_note_label),
            )
            for field, message, context, render in messages:
                if not message:
                    continue
                # A valid entry can equal the source text, so check catalog membership directly.
                expected = catalog._catalog.get(f"{context}\x04{message}", "")
                if not expected.strip():
                    failures.append(f"{entry.id}.md [{field}]: missing {context!r} for {message!r}")
                elif render(message) != expected:
                    failures.append(f"{entry.id}.md [{field}]: expected {expected!r} at runtime")

    if failures:
        pytest.fail(f"{path.relative_to(settings.BASE_DIR)}\n" + "\n".join(failures), pytrace=False)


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
