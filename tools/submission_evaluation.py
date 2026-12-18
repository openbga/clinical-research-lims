"""Evaluate the bundled LAB-EXAMPLE mapping offline using only invented records."""

import argparse
import csv
import io
import json
import os
import re
import sys
import unicodedata
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

FIXTURES = Path(__file__).resolve().parent / "submission_example" / "v1"
FILES = ("guide", "terms", "mapping", "manifest")
COLUMNS = (
    "study protocol site participant visit timepoint collected_at specimen material test "
    "result unit release revision released_at change prior_batch prior_release prior_revision"
).split()
PLAN = ("protocol", "visit", "timepoint")
VISIT = ("site", "participant", *PLAN)
TEST = (*PLAN, "test_code")
CODE = re.compile(r"[^\W_][\w./-]{0,39}")
NUMBER = re.compile(r"-?(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,12})?")


class Finding(Exception):
    """Only fixed rule and diagnostic names may reach the report."""

    def diagnostic(self, ordinal=None):
        code, rule = self.args
        return {"code": code, "rule": rule, "ordinal": ordinal}


def check(condition, code, rule):
    if not condition:
        raise Finding(code, rule)


def encoded(document):
    text = json.dumps(document, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)
    return (text + "\n").encode("utf-8")


def digest(document):
    return sha256(encoded(document)).hexdigest()


def _unique_object(pairs):
    obj = dict(pairs)
    check(len(obj) == len(pairs), "duplicate", "json_key")
    return obj


def load_example():
    return {
        name: json.loads(
            (FIXTURES / f"{name}.json").read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
        )
        for name in FILES
    }


def _fields(obj, keys, rule):
    check(isinstance(obj, dict) and obj.keys() == set(keys), "fields", rule)


def _text(value):
    return (
        isinstance(value, str)
        and value
        and value == value.strip()
        and all(unicodedata.category(c) not in ("Cc", "Cf", "Zl", "Zp") for c in value)
    )


def _qualitative(value):
    return len(value) <= 100 and not unicodedata.normalize("NFKC", value).lstrip().startswith(
        ("=", "+", "-", "@")
    )


def _positive(value):
    return type(value) is int and value > 0


def _unique_codes(values, rule):
    check(isinstance(values, list) and all(map(_text, values)), "codes", rule)
    check(len({v.casefold() for v in values}) == len(values), "duplicate", rule)


def _key(row, fields):
    return tuple(row[field] for field in fields)


def _index(rows, fields, extras, rule):
    check(isinstance(rows, list), "table", rule)
    index = {}
    for row in rows:
        _fields(row, (*fields, *extras), rule)
        for name, value in row.items():
            check(_text(value) or name in ("timepoint", "unit") and value == "", "text", rule)
        key = _key(row, fields)
        check(key not in index, "duplicate", rule)
        index[key] = row
    return index


def _lookup(table, key, rule):
    check(key in table, "unmapped", rule)
    return table[key]


def _visit_identities(visits):
    # A study participant keeps one spelling, site and mapped subject across visits.
    sites, participants, subjects, targets = {}, {}, {}, set()
    for visit in visits:
        site, participant, subject = _key(visit, ("site", "participant", "subject_id"))
        check(sites.setdefault(site.upper(), site) == site, "collision", "site")
        identity = (site, participant, subject)
        known = participants.setdefault(participant.upper(), identity)
        check(known == identity, "collision", "participant")
        check(subjects.setdefault(subject, participant) == participant, "collision", "subject_id")
        target = (subject, visit["visit_id"])
        check(target not in targets, "collision", "visit_id")
        targets.add(target)


def _tables(guide, terms, mapping):
    _fields(guide, "name version scope key numeric optional excluded_fields".split(), "guide")
    _fields(terms, "version tests materials units outcomes".split(), "terms")
    _fields(
        mapping,
        "version guide_version terms_version study study_id visits "
        "tests materials units outcomes".split(),
        "mapping",
    )
    for name, doc in (("guide", guide), ("terms", terms), ("mapping", mapping)):
        check(_positive(doc["version"]), "version", name)
    for name, doc in (("guide_version", guide), ("terms_version", terms)):
        check(_positive(mapping[name]) and mapping[name] == doc["version"], "version", name)
    check(guide["numeric"] == "alias_only", "conversion", "numeric")
    check(
        guide["name"] == "LAB-EXAMPLE"
        and guide["scope"] == "frozen_releases"
        and guide["key"] == ["study_id", "subject_id", "visit_id", "test"]
        and guide["optional"] == ["collected_at"]
        and guide["excluded_fields"] == ["converted_value", "study_day", "absence_reason"],
        "unsupported",
        "guide",
    )
    check(_text(mapping["study"]) and _text(mapping["study_id"]), "text", "study")
    tables = {
        "visits": _index(mapping["visits"], VISIT, ("subject_id", "visit_id"), "visits"),
        "tests": _index(mapping["tests"], TEST, ("format", "unit", "target"), "tests"),
    }
    _visit_identities(mapping["visits"])
    for field in ("materials", "units", "outcomes"):
        _unique_codes(terms[field], field)
        keys = ("test", "source") if field == "outcomes" else ("source",)
        tables[field] = _index(mapping[field], keys, ("target",), field)
        for rule in tables[field].values():
            check(rule["target"] in terms[field], "term", field)
    targets = _index(terms["tests"], ("code",), ("format", "unit"), "test_terms")
    for target in targets.values():
        fmt = target["format"]
        check(fmt in ("numeric", "coded", "qualitative"), "format", "test_terms")
        valid_unit = target["unit"] in terms["units"] if fmt == "numeric" else target["unit"] == ""
        check(valid_unit, "unit", "test_terms")
    for test in tables["tests"].values():
        target = _lookup(targets, (test["target"],), "test_terms")
        check(test["format"] == target["format"], "format", "tests")
        unit = test["unit"]
        alias = _lookup(tables["units"], (unit,), "units")["target"] if unit else ""
        check(alias == target["unit"], "unit", "tests")
    for test, _ in tables["outcomes"]:
        check(_lookup(targets, (test,), "test_terms")["format"] == "coded", "format", "outcomes")
    return tables


def _batch_id(value):
    if isinstance(value, str) and re.fullmatch(r"TR-[0-9]{6,19}", value):
        number = int(value[3:])
        if value == f"TR-{number:06d}":
            return number
    return 0


def _archive(manifest):
    _fields(manifest, "batch specification columns test_codes csv_sha256 rows".split(), "manifest")
    check(
        _batch_id(manifest["batch"]) and _positive(manifest["specification"]), "batch", "manifest"
    )
    rows = manifest["rows"]
    check(isinstance(rows, list) and 1 <= len(rows) <= 100, "count", "rows")
    columns = manifest["columns"]
    check(
        isinstance(columns, list)
        and all(isinstance(pair, list) and len(pair) == 2 for pair in columns)
        and [key for key, _ in columns] == COLUMNS,
        "layout",
        "columns",
    )
    headings = [heading for _, heading in columns]
    _unique_codes(headings, "columns")
    check(all(re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,39}", h) for h in headings), "layout", "columns")
    aliases = manifest["test_codes"]
    check(isinstance(aliases, dict) and all(map(_text, aliases)), "layout", "test_codes")
    _unique_codes(list(aliases.values()), "test_codes")
    check(
        all(CODE.fullmatch(code) for code in (*aliases, *aliases.values())), "alias", "test_codes"
    )

    # Re-create the frozen, fully quoted CSV independently of the application.
    output = io.StringIO(newline="")
    writer = csv.writer(output, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(headings)
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("cells"), dict):
            return False
        writer.writerow(row["cells"].get(key) for key in COLUMNS)
    return sha256(output.getvalue().encode("utf-8")).hexdigest() == manifest["csv_sha256"]


def _utc(value):
    try:
        return (
            value.endswith("Z")
            and datetime.fromisoformat(value).isoformat() == value[:-1] + "+00:00"
        )
    except ValueError:
        return False


def _original(cells, result, requirement, aliases):
    _fields(
        result,
        "specimen test_code release revision released_at number decimal_places qualitative code "
        "unit qc decision".split(),
        "result",
    )
    _fields(requirement, (*TEST, "material", "format", "unit", "allowed_codes"), "requirement")
    check(result["qc"] == "pass" and result["decision"] == "release", "unreleased", "result")
    for name in ("specimen", "release", "revision", "released_at", "unit"):
        check(cells[name] == result[name], "mismatch", "result")
    for name in (*PLAN, "material", "unit"):
        check(cells[name] == requirement[name], "mismatch", "requirement")
    local = result["test_code"]
    check(
        _text(local) and local == requirement["test_code"] and aliases.get(local) == cells["test"],
        "mismatch",
        "test_code",
    )
    codes = requirement["allowed_codes"]
    _unique_codes(codes, "allowed_codes")
    check(len(codes) <= 100 and all(map(CODE.fullmatch, codes)), "codes", "allowed_codes")
    fmt = requirement["format"]
    check(fmt in ("numeric", "qualitative", "coded"), "format", "requirement")
    check(bool(codes) == (fmt == "coded"), "codes", "requirement")
    check(bool(cells["unit"]) == (fmt == "numeric"), "unit", "requirement")
    value, number, places = cells["result"], result["number"], result["decimal_places"]
    if fmt == "numeric":
        check(
            isinstance(number, str)
            and NUMBER.fullmatch(number)
            and NUMBER.fullmatch(value)
            and type(places) is int
            and 0 <= places <= 12,
            "number",
            "result",
        )
        # Value equality alone loses scale. Formatting alone could round a different number.
        exact = Decimal(number)
        check(
            exact == Decimal(value)
            and format(exact, f".{places}f") == value
            and not (exact.is_zero() and exact.is_signed()),
            "precision",
            "result",
        )
    else:
        check(number is None and places is None, "format", "result")
    check(result["qualitative"] == (value if fmt == "qualitative" else ""), "text", "result")
    check(result["code"] == (value if fmt == "coded" else ""), "code", "result")
    if fmt == "coded":
        check(value in codes, "code", "allowed_codes")
    if fmt == "qualitative":
        check(_qualitative(value), "text", "result")


def _lineage(batch, row):
    cells, prior = row["cells"], row["previous"]
    frozen = _key(cells, ("prior_batch", "prior_release", "prior_revision"))
    if prior is None:
        check(cells["change"] == "NEW" and frozen == ("", "", ""), "lineage", "new")
        return
    _fields(prior, "batch state specimen test_code release revision value unit".split(), "previous")
    check(
        frozen == _key(prior, ("batch", "release", "revision"))
        and 0 < _batch_id(prior["batch"]) < _batch_id(batch)
        and prior["state"] in ("sent", "accepted", "rejected")
        and prior["specimen"] == cells["specimen"]
        and prior["test_code"] == row["result"]["test_code"]
        and prior["unit"] == cells["unit"]
        and _text(prior["value"])
        and re.fullmatch("[1-9][0-9]{0,18}", prior["release"])
        and re.fullmatch("[1-9][0-9]{0,18}", prior["revision"]),
        "lineage",
        "previous",
    )
    fmt, value = row["requirement"]["format"], prior["value"]
    if fmt == "numeric":
        check(
            NUMBER.fullmatch(value) and not (value.startswith("-") and Decimal(value).is_zero()),
            "lineage",
            "previous",
        )
    elif fmt == "coded":
        check(value in row["requirement"]["allowed_codes"], "lineage", "previous")
    else:
        check(_qualitative(value), "lineage", "previous")
    if prior["release"] == cells["release"]:
        check(
            cells["change"] == "REISSUE"
            and prior["state"] == "rejected"
            and prior["revision"] == cells["revision"]
            and prior["value"] == cells["result"],
            "lineage",
            "reissue",
        )
    else:
        check(
            cells["change"] == "CORRECTION" and int(prior["revision"]) < int(cells["revision"]),
            "lineage",
            "correction",
        )


def _project(row, ordinal, manifest, mapping, tables):
    _fields(row, ("ordinal", "cells", "requirement", "result", "previous"), "row")
    check(_positive(row["ordinal"]) and row["ordinal"] == ordinal, "order", "ordinal")
    cells, requirement = row["cells"], row["requirement"]
    _fields(cells, COLUMNS, "cells")
    optional = {
        "timepoint",
        "collected_at",
        "unit",
        "prior_batch",
        "prior_release",
        "prior_revision",
    }
    for field in COLUMNS:
        check(_text(cells[field]) or field in optional and cells[field] == "", "text", field)
    for field in ("release", "revision"):
        check(re.fullmatch("[1-9][0-9]{0,18}", cells[field]), "identifier", field)
    check(_utc(cells["released_at"]), "time", "released_at")
    check(not cells["collected_at"] or _utc(cells["collected_at"]), "time", "collected_at")
    check(cells["study"] == mapping["study"], "unmapped", "study")
    _original(cells, row["result"], requirement, manifest["test_codes"])
    _lineage(manifest["batch"], row)

    visit = _lookup(tables["visits"], _key(cells, VISIT), "visits")
    test = _lookup(tables["tests"], _key(requirement, TEST), "tests")
    check(test["format"] == requirement["format"], "format", "tests")
    check(test["unit"] == cells["unit"], "unit", "tests")
    unit, value, target = cells["unit"], cells["result"], test["target"]
    if test["format"] == "numeric":
        unit = _lookup(tables["units"], (unit,), "units")["target"]
    elif test["format"] == "coded":
        for code in requirement["allowed_codes"]:
            _lookup(tables["outcomes"], (target, code), "outcomes")
        value = tables["outcomes"][target, value]["target"]
    return {
        "ordinal": ordinal,
        "source": cells,
        "test_code": requirement["test_code"],
        "key": [mapping["study_id"], visit["subject_id"], visit["visit_id"], target],
        "format": test["format"],
        "material": _lookup(tables["materials"], (cells["material"],), "materials")["target"],
        "unit": unit,
        "value": value,
        "collected_at": cells["collected_at"],
    }


def _report():
    return {
        "report_version": 1,
        "evaluator_version": 1,
        "passed": False,
        "checked_rows": 0,
        "failed_rows": 0,
        "excluded_fields": [],
        "diagnostics": [],
        "candidate_sha256": None,
    }


def evaluate(example):
    """Return evidence and an all-or-nothing projection of this one synthetic batch."""
    report = _report()
    issues = report["diagnostics"]
    try:
        _fields(example, FILES, "example")
        guide, terms, mapping, manifest = (example[name] for name in FILES)
        report["sha256"] = {name: digest(doc) for name, doc in example.items()}
        tables = _tables(guide, terms, mapping)
        report["versions"] = {
            name: example[name]["version"] for name in ("guide", "terms", "mapping")
        }
        report["excluded_fields"] = guide["excluded_fields"]
        report["excluded_count"] = len(guide["excluded_fields"])
        if not _archive(manifest):
            issues.append(Finding("csv_checksum", "manifest").diagnostic())
        report["batch"] = manifest["batch"]
        report["specification"] = manifest["specification"]
        if isinstance(manifest["csv_sha256"], str) and re.fullmatch(
            "[a-f0-9]{64}", manifest["csv_sha256"]
        ):
            report["csv_sha256"] = manifest["csv_sha256"]
    except Finding as error:
        issues.append(error.diagnostic())
        return report, None
    except ValueError, TypeError, RecursionError:
        issues.append(Finding("invalid", "example").diagnostic())
        return report, None

    inventory = report["inventory"] = []
    rows = []
    releases, requests, keys = set(), set(), set()
    prior_releases, prior_states = set(), {}
    specimens, collections, requirements = {}, {}, {}
    for ordinal, row in enumerate(manifest["rows"], 1):
        report["checked_rows"] += 1
        inventory.append({"ordinal": ordinal, "sha256": digest(row)})
        try:
            projected = _project(row, ordinal, manifest, mapping, tables)
            cells = projected["source"]
            request = (cells["specimen"], projected["test_code"])
            key = tuple(projected["key"])
            check(cells["release"] not in releases, "duplicate", "release")
            check(request not in requests, "duplicate", "request")
            check(key not in keys, "collision", "key")
            # Compare original facts, even when separate sources map to the same term.
            visit = _key(cells, VISIT)
            specimen = (cells["specimen"], cells["material"], visit)
            recorded = specimens.setdefault(cells["specimen"].upper(), specimen)
            check(recorded == specimen, "mismatch", "specimen")
            collected = collections.setdefault(visit, cells["collected_at"])
            check(collected == cells["collected_at"], "mismatch", "collected_at")
            requirement = row["requirement"]
            original = requirements.setdefault(_key(requirement, TEST), requirement)
            check(original == requirement, "mismatch", "requirement")
            check(cells["release"] not in prior_releases, "lineage", "release")
            if prior := row["previous"]:
                check(prior["release"] not in releases | prior_releases, "lineage", "release")
                state = prior_states.setdefault(prior["batch"], prior["state"])
                check(state == prior["state"], "lineage", "batch_state")
                prior_releases.add(prior["release"])
            releases.add(cells["release"])
            requests.add(request)
            keys.add(key)
            rows.append(projected)
        except Finding as error:
            issues.append(error.diagnostic(ordinal))
            report["failed_rows"] += 1
    if issues:
        return report, None
    candidate = {"guide": guide["name"], "batch": manifest["batch"], "rows": rows}
    report.update(passed=True, candidate_sha256=digest(candidate))
    return report, candidate


def _write(path, document):
    # Publish a complete file exclusively. An existing name must never be replaced.
    with NamedTemporaryFile(dir=path.parent) as temporary:
        temporary.write(encoded(document))
        temporary.flush()
        os.link(temporary.name, path)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. Use --help for usage.\n")


def main(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--output-dir", required=True, type=Path, help="New directory for evidence")
    parser.add_argument("--export", action="store_true", help="Also save the passing example")
    args = parser.parse_args(argv)
    try:
        args.output_dir.mkdir(mode=0o700)
        try:
            report, candidate = evaluate(load_example())
        except Finding as error:
            report, candidate = _report(), None
            report["diagnostics"].append(error.diagnostic())
        except OSError, ValueError, RecursionError:
            report, candidate = _report(), None
            report["diagnostics"].append(Finding("unreadable", "fixtures").diagnostic())
        _write(args.output_dir / "evaluation.json", report)
        if args.export and candidate is not None:
            _write(args.output_dir / "fixture-export.json", candidate)
        return 0 if report["passed"] else 1
    except OSError:
        print("Cannot save evidence. Use a new directory under a writable parent.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
