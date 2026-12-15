"""Build the checked-in gettext catalogs or verify them without changing the checkout."""

import argparse
import gettext
import io
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def messages(data):
    # Compare entries, plural forms and header, independent of the msgfmt version's binary layout.
    return gettext.GNUTranslations(io.BytesIO(data))._catalog


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", nargs="?", help="One app directory, or . for the shared catalog")
    parser.add_argument("--check", action="store_true", help="Fail for missing or stale catalogs")
    args = parser.parse_args()
    if args.app and args.app != "." and not args.app.isidentifier():
        parser.error("Expected an app directory name or .")
    parents = [ROOT / args.app] if args.app else [ROOT, *ROOT.glob("*/")]
    catalogs = sorted(path for root in parents for path in root.glob("locale/*/LC_MESSAGES/*.po"))
    if not catalogs:
        parser.error("No translation catalogs found")
    if args.check:
        for root in parents:
            for binary in root.glob("locale/*/LC_MESSAGES/*.mo"):
                if not binary.with_suffix(".po").is_file():
                    parser.error(f"Missing source for {binary.relative_to(ROOT)}")
    for source in catalogs:
        compiled = subprocess.check_output(
            ["msgfmt", "--check", "--no-hash", "--endianness=little", "-o", "-", source]
        )
        target = source.with_suffix(".mo")
        if args.check:
            if not target.exists() or messages(target.read_bytes()) != messages(compiled):
                parser.error(f"Rebuild {target.relative_to(ROOT)} with tools/catalogs.py")
        else:
            target.write_bytes(compiled)


if __name__ == "__main__":
    main()
