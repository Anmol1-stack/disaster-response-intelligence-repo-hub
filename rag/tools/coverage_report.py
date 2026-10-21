"""
Coverage report: the hand-written test suite with vs without the
LLM-generated regression tests (tests/generated/, made by
tools/generate_tests.py on 2026-10-07: 48 of 50 generated tests kept).

Reads the coverage.py JSON reports written by scripts/coverage.sh - the
full suite, the suite with --ignore=tests/generated and (optional) the
generated tests on their own - and renders a Markdown report: total line
coverage of both runs, a per-module table, the modules where the
generated tests add the most, how much of what they execute the
hand-written suite executes anyway, and a short assessment built from
those numbers. Pure file processing: no pytest run, no LLM, so it is
unit-tested with small JSON fixtures.

Usage (from the repository root, after scripts/coverage.sh):
    python rag/tools/coverage_report.py --with reports/coverage/with-generated.json \\
        --without reports/coverage/without-generated.json \\
        --generated-only reports/coverage/generated-only.json --output reports/coverage-2026-10-21.md
"""

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

RAG_DIR = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(RAG_DIR))

import config  # noqa: E402


REPORTS_DIR = config.PROJECT_DIR / "reports"

# The generated-tests run that produced tests/generated/ (kept figure 48/50)
GENERATED_TESTS_REPORT = "reports/generated-tests-2026-10-07.md"

GENERATED_KEPT = "48 of 50"

# Modules the generator was allowed to target (tools/generate_tests.PURE_MODULES
# on 2026-10-07); the report separates them from the rest of the package
GENERATED_TARGETS = ("php_extractor.py", "chunking.py", "retrieval.py", "llm.py", "generator.py", "evaluate.py", "rag_api.py")

# Modules listed under "where generated tests add the most" / "least covered"
TOP_GAINS = 8

# Below this share of the package (in percentage points) the coverage gain
# of the generated tests is called negligible in the assessment
NEGLIGIBLE_POINTS = 0.5

# pytest's summary counts, in the order pytest prints them
_COUNT = r"\d+ (?:failed|passed|skipped|deselected|xfailed|xpassed|warnings?|errors?)"

_SUMMARY = re.compile(rf"^=*\s*((?:{_COUNT})(?:, {_COUNT})*) in ([\d.]+)s", re.MULTILINE)


# ============================================================
# 1. Reading coverage.py JSON and pytest logs
# ============================================================

def load_coverage(path):
    """The parsed coverage.py JSON report ({"meta", "files", "totals"})."""

    return json.loads(Path(path).read_text(encoding="utf-8"))


def module_name(path):
    """"rag/tools/x.py" / "./x.py" / "x.py" -> the path relative to rag/ with forward slashes."""

    text = str(path).replace("\\", "/")

    text = re.sub(r"^(\./)+", "", text)

    if text.startswith("rag/"):

        text = text[4:]

    return text


def module_rows(data):
    """
    {module: {"statements", "covered", "missing", "percent",
    "missing_lines", "executed_lines"}} for every measured file except
    tests/* (scripts/coveragerc omits them, but an older JSON may list
    them) and files without statements (coverage's skip_empty drops
    those from its own table, so they would show as a fake 100%).
    """

    rows = {}

    for path, entry in (data.get("files") or {}).items():

        name = module_name(path)

        summary = entry.get("summary") or {}

        statements = int(summary.get("num_statements") or 0)

        if name.startswith("tests/") or statements == 0:

            continue

        covered = int(summary.get("covered_lines") or 0)

        missing_lines = sorted(set(entry.get("missing_lines") or []))

        rows[name] = {
            "statements": statements,
            "covered": covered,
            "missing": int(summary.get("missing_lines") or len(missing_lines)),
            "percent": 100.0 * covered / statements,
            "missing_lines": missing_lines,
            "executed_lines": sorted(set(entry.get("executed_lines") or [])),
        }

    return rows


def totals(rows):
    """Statements / covered / missing / percent summed over the module rows (tests excluded)."""

    statements = sum(r["statements"] for r in rows.values())

    covered = sum(r["covered"] for r in rows.values())

    return {
        "statements": statements,
        "covered": covered,
        "missing": statements - covered,
        "percent": (100.0 * covered / statements) if statements else 100.0,
    }


EMPTY_ROW = {"statements": 0, "covered": 0, "missing": 0, "percent": 0.0, "missing_lines": [], "executed_lines": []}


def compare(with_rows, without_rows):
    """
    One row per module with both coverages and the lines the generated
    tests add ("gain_lines" = covered WITH minus covered WITHOUT, which
    can be negative only when the two runs measured different code).
    Sorted by gained lines (most first), then by name.
    """

    rows = []

    for name in sorted(set(with_rows) | set(without_rows)):

        a = with_rows.get(name, EMPTY_ROW)

        b = without_rows.get(name, EMPTY_ROW)

        newly_covered = sorted(set(b["missing_lines"]) - set(a["missing_lines"]))

        rows.append({
            "module": name,
            "statements": a["statements"] or b["statements"],
            "with_covered": a["covered"],
            "with_missing": a["missing"],
            "with_percent": a["percent"],
            "without_covered": b["covered"],
            "without_missing": b["missing"],
            "without_percent": b["percent"],
            "gain_lines": a["covered"] - b["covered"],
            "gain_points": a["percent"] - b["percent"],
            "newly_covered_lines": newly_covered,
            "statement_lines": sorted(set(b["missing_lines"]) | set(b["executed_lines"])),
        })

    return sorted(rows, key=lambda r: (-r["gain_lines"], r["module"]))


def overlap(generated_rows, without_rows):
    """
    How much of what the generated tests execute on their own the
    hand-written suite executes anyway: {"executed", "shared", "unique",
    "unique_by_module"}, counted in statements. Module-level lines (imports,
    def lines) count as executed for every module a run imports.
    """

    executed = shared = 0

    unique = {}

    for name, row in generated_rows.items():

        mine = set(row["executed_lines"])

        theirs = set(without_rows.get(name, EMPTY_ROW)["executed_lines"])

        executed += len(mine)

        shared += len(mine & theirs)

        if mine - theirs:

            unique[name] = sorted(mine - theirs)

    return {"executed": executed, "shared": shared, "unique": executed - shared, "unique_by_module": unique}


def test_counts(log_text):
    """
    ("359 passed, 16 deselected", "1.61") from the last pytest summary
    line of a log, or None. pytest prints "failed" before "passed"
    ("1 failed, 358 passed, ..."), so the whole count list is taken.
    """

    matches = _SUMMARY.findall(log_text or "")

    return matches[-1] if matches else None


def count_of(counts, kind):
    """The number in front of `kind` ("passed", "failed", ...) in a test_counts string; 0 when absent."""

    match = re.search(rf"(\d+) {kind}\b", counts or "")

    return int(match.group(1)) if match else 0


def log_total(log_text):
    """
    (statements, missing) from the TOTAL line of coverage's term-missing
    table in a pytest log, or None. Used to cross-check the totals this
    report computes from the JSON against coverage's own numbers.
    """

    matches = re.findall(r"^TOTAL\s+(\d+)\s+(\d+)\s", log_text or "", re.MULTILINE)

    return tuple(int(n) for n in matches[-1]) if matches else None


def cross_check(runs):
    """
    One sentence comparing [(label, totals, log_text)] with the TOTAL lines
    of the logs: "match" or the differences; None when no log has a TOTAL.
    """

    checked, differences = [], []

    for label, total, log_text in runs:

        found = log_total(log_text)

        if found is None:

            continue

        checked.append(label)

        if found != (total["statements"], total["missing"]):

            differences.append(f"{label}: log {found[0]} statements / {found[1]} missing, report {total['statements']} / {total['missing']}")

    if not checked:

        return None

    if differences:

        return "Cross-check against the TOTAL lines of the pytest logs FAILED: " + "; ".join(differences) + "."

    return f"Cross-check: the totals above equal the TOTAL line coverage printed in the pytest log of each run ({', '.join(checked)})."


def python_version(log_text):
    """"3.14.4" from pytest-cov's "coverage: platform linux, python 3.14.4-final-0" line, or None."""

    match = re.search(r"coverage: platform \S+, python (\d+\.\d+\.\d+)", log_text or "")

    return match.group(1) if match else None


# ============================================================
# 2. Rendering
# ============================================================

def format_lines(lines, limit=12, statements=None):
    """
    "12, 15-18, 40" style list of line numbers, cut after `limit` items.
    With `statements` (every statement line of the file, run or not), a
    range also spans the blank and comment lines between two listed
    statements - the ranges coverage's own term-missing column prints
    (this code base puts a blank line between most statements).
    """

    if not lines:

        return "-"

    lines = sorted(lines)

    position = {line: i for i, line in enumerate(sorted(statements))} if statements else {}

    def adjacent(a, b):

        return b == a + 1 or (a in position and b in position and position[b] == position[a] + 1)

    ranges = []

    start = previous = lines[0]

    for line in lines[1:]:

        if adjacent(previous, line):

            previous = line

            continue

        ranges.append((start, previous))

        start = previous = line

    ranges.append((start, previous))

    parts = [f"{a}-{b}" if a != b else str(a) for a, b in ranges]

    if len(parts) > limit:

        parts = parts[:limit] + [f"... (+{len(parts) - limit})"]

    return ", ".join(parts)


def statement_lines(row):
    """Every statement line of a module row (missing or executed)."""

    return sorted(set(row.get("missing_lines") or []) | set(row.get("executed_lines") or []))


def usefulness_text(rows, total_with, total_without, generated_tests=None, shared=None, generated_report=GENERATED_TESTS_REPORT):
    """
    5-7 sentences on what the generated tests do and do not add, built
    from the measured numbers so the text can never contradict the
    tables. `generated_tests` is the number of generated tests that ran
    (passed with minus passed without), `shared` the result of overlap()
    for the generated-only run (None when it was not measured).
    """

    gained = [r for r in rows if r["gain_lines"] > 0]

    targets = [r for r in rows if r["module"] in GENERATED_TARGETS]

    untouched_targets = [r["module"] for r in targets if r["gain_lines"] <= 0]

    delta = total_with["percent"] - total_without["percent"]

    extra = total_with["covered"] - total_without["covered"]

    count = f"{generated_tests} generated tests" if generated_tests is not None else "generated tests"

    effect = f"add {extra} covered statement(s) to" if extra >= 0 else f"change the covered statements by {extra:+d} against"

    sentences = [
        f"The {count} ({generated_report}: {GENERATED_KEPT} kept on 2026-10-07, {len(GENERATED_TARGETS)} target modules) "
        f"{effect} the hand-written suite: total line coverage {total_without['percent']:.1f}% -> "
        f"{total_with['percent']:.1f}% ({delta:+.2f} points) of {total_with['statements']} measured statements."
    ]

    if gained:

        best = gained[0]

        sentences.append(
            f"The gain is in {len(gained)} module(s), led by `{best['module']}` "
            f"({best['without_percent']:.1f}% -> {best['with_percent']:.1f}%, +{best['gain_lines']} line(s): "
            f"{format_lines(best['newly_covered_lines'], limit=4, statements=best['statement_lines'])})."
        )

    else:

        sentences.append("No module gains a single line.")

    if shared is not None and shared["executed"]:

        sentences.append(
            f"Run on their own they execute {shared['executed']} statements, {shared['shared']} "
            f"({100.0 * shared['shared'] / shared['executed']:.1f}%) of which the hand-written suite executes as well; "
            f"{shared['unique']} statement(s) are reached only by them."
        )

    if untouched_targets:

        sentences.append(
            f"For {len(untouched_targets)} of the {len(targets)} modules the generator targeted "
            f"({', '.join('`' + m + '`' for m in untouched_targets)}) they cover no line the hand-written tests miss."
        )

    sentences.append(
        "By construction they can only reach pure helpers: the generator's import allow-list has no ChromaDB, torch, "
        "network or subprocess modules and its prompt forbids Retriever / get_retriever and LLM calls (on 2026-10-07 the "
        "LLM also saw at most the first 14,000 characters of a module), so database-backed retrieval, the Groq key chain, "
        "ingestion and the API handlers are out of their reach."
    )

    if delta < NEGLIGIBLE_POINTS:

        sentences.append(
            "Measured by line coverage they are therefore redundant today; what they still contribute is a second set of "
            "concrete expected values for those helpers (a changed result fails them even where coverage cannot tell), "
            "so they are a cheap regression net, not a coverage tool, and more tests of the same kind on the same helpers "
            "would not raise it."
        )

    else:

        sentences.append(
            f"They raise coverage by {delta:.1f} points, so they earn their place next to the hand-written suite as a "
            "regression net on the helpers they reach."
        )

    sentences.append(
        "`tools/generate_tests.py --uncovered reports/coverage/without-generated.json` names the functions with uncovered "
        "lines in the prompt (and shows their source for long modules) so a next round targets the gaps; it was not run "
        "for this report, which made no LLM calls."
    )

    return " ".join(sentences)


def render_markdown(with_data, without_data, when, with_log=None, without_log=None, commands=None,
                    generated_data=None, generated_log=None):
    """The whole Markdown report."""

    with_rows = module_rows(with_data)

    without_rows = module_rows(without_data)

    total_with = totals(with_rows)

    total_without = totals(without_rows)

    rows = compare(with_rows, without_rows)

    counts_with = test_counts(with_log)

    counts_without = test_counts(without_log)

    generated_tests = None

    if counts_with and counts_without:

        generated_tests = count_of(counts_with[0], "passed") - count_of(counts_without[0], "passed")

    generated_rows = module_rows(generated_data) if generated_data else None

    shared = overlap(generated_rows, without_rows) if generated_rows is not None else None

    tool = (with_data.get("meta") or {}).get("version")

    python = python_version(with_log)

    measured_with = ", ".join(x for x in (f"coverage.py {tool}" if tool else "", f"Python {python}" if python else "") if x)

    lines = [
        f"# Test coverage with vs without LLM-generated tests — {when}",
        "",
        "Line coverage of `rag/` (tests excluded) measured with pytest-cov on the host venv"
        + (f" ({measured_with})" if measured_with else "")
        + ", unit suite only (`-m \"not integration\"`). `with` = full suite including `tests/generated/`; "
        "`without` = `--ignore=tests/generated`"
        + ("; `generated only` = `tests/generated/` alone" if generated_data else "")
        + ". Raw data and pytest logs: `reports/coverage/` (gitignored).",
        "",
        "## Headline",
        "",
        "| run | tests | statements | covered | missing | line coverage |",
        "|---|---|---|---|---|---|",
        f"| with generated tests | {counts_with[0] if counts_with else 'n/a'} | {total_with['statements']} | {total_with['covered']} | {total_with['missing']} | **{total_with['percent']:.1f}%** |",
        f"| without generated tests | {counts_without[0] if counts_without else 'n/a'} | {total_without['statements']} | {total_without['covered']} | {total_without['missing']} | **{total_without['percent']:.1f}%** |",
        f"| difference | {f'{generated_tests:+d} tests' if generated_tests is not None else ''} | | {total_with['covered'] - total_without['covered']:+d} | "
        f"{total_with['missing'] - total_without['missing']:+d} | {total_with['percent'] - total_without['percent']:+.2f} points |",
    ]

    checks = [("with", total_with, with_log), ("without", total_without, without_log)]

    if generated_rows is not None:

        total_generated = totals(generated_rows)

        counts_generated = test_counts(generated_log)

        lines.append(
            f"| generated tests only | {counts_generated[0] if counts_generated else 'n/a'} | {total_generated['statements']} | "
            f"{total_generated['covered']} | {total_generated['missing']} | {total_generated['percent']:.1f}% |"
        )

        checks.append(("generated only", total_generated, generated_log))

    check = cross_check(checks)

    if check:

        lines += ["", check]

    lines += [
        "",
        "## Where the generated tests add the most",
        "",
        "| module | without | with | lines gained | newly covered lines |",
        "|---|---|---|---|---|",
    ]

    gains = [r for r in rows if r["gain_lines"] > 0][:TOP_GAINS]

    for r in gains:

        lines.append(
            f"| `{r['module']}` | {r['without_percent']:.1f}% | {r['with_percent']:.1f}% | +{r['gain_lines']} | "
            f"{format_lines(r['newly_covered_lines'], statements=r['statement_lines'])} |"
        )

    if not gains:

        lines.append("| (none) | | | | the generated tests cover no line the hand-written suite misses |")

    if shared is not None:

        lines += [
            "",
            f"Generated tests alone: {shared['executed']} statements executed, {shared['shared']} of them also executed by the "
            f"hand-written suite, {shared['unique']} only by the generated tests"
            + (" (" + "; ".join(
                f"`{name}` {format_lines(found, limit=6, statements=statement_lines(without_rows.get(name, EMPTY_ROW)))}"
                for name, found in sorted(shared["unique_by_module"].items())
            ) + ")" if shared["unique_by_module"] else "")
            + ".",
        ]

    lines += [
        "",
        "## Per module",
        "",
        "| module | statements | missing (with) | with | missing (without) | without | generated target |",
        "|---|---|---|---|---|---|---|",
    ]

    for r in sorted(rows, key=lambda r: r["module"]):

        lines.append(
            f"| `{r['module']}` | {r['statements']} | {r['with_missing']} | {r['with_percent']:.1f}% | "
            f"{r['without_missing']} | {r['without_percent']:.1f}% | {'yes' if r['module'] in GENERATED_TARGETS else ''} |"
        )

    lines += [
        "",
        "## Usefulness of the generated tests",
        "",
        usefulness_text(rows, total_with, total_without, generated_tests=generated_tests, shared=shared),
        "",
        "## Least covered modules (with generated tests)",
        "",
        "| module | coverage | missing lines |",
        "|---|---|---|",
    ]

    for r in sorted(rows, key=lambda r: (r["with_percent"], r["module"]))[:TOP_GAINS]:

        row = with_rows.get(r["module"], EMPTY_ROW)

        lines.append(f"| `{r['module']}` | {r['with_percent']:.1f}% | {format_lines(row['missing_lines'], statements=statement_lines(row))} |")

    if commands:

        lines += ["", "## Commands", ""] + [f"    {c}" for c in commands]

    return "\n".join(lines) + "\n"


# ============================================================
# 3. CLI
# ============================================================

def read_text(path):
    """A log's text, or None when no path was given or the file is missing."""

    return Path(path).read_text(encoding="utf-8", errors="replace") if path and Path(path).is_file() else None


def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("--with", dest="with_json", required=True, help="coverage JSON of the full suite")

    parser.add_argument("--without", dest="without_json", required=True, help="coverage JSON of the suite without tests/generated")

    parser.add_argument("--generated-only", dest="generated_json", help="coverage JSON of tests/generated alone (optional)")

    parser.add_argument("--with-log", help="pytest log of the full run (for the test counts)")

    parser.add_argument("--without-log", help="pytest log of the run without generated tests")

    parser.add_argument("--generated-log", help="pytest log of the generated-only run")

    parser.add_argument("--output", help=f"markdown path (default {REPORTS_DIR}/coverage-<date>.md)")

    args = parser.parse_args(argv)

    try:

        with_data = load_coverage(args.with_json)

        without_data = load_coverage(args.without_json)

        generated_data = load_coverage(args.generated_json) if args.generated_json else None

    except (OSError, ValueError) as error:

        print(f"Cannot read a coverage JSON report: {error}")

        return 2

    when = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    options = "-q -p no:cacheprovider --cov=. --cov-config=../scripts/coveragerc --cov-report=term-missing"

    commands = [
        "scripts/coverage.sh",
        f"cd rag && ../.venv/bin/python -m pytest {options} --cov-report=json:../reports/coverage/with-generated.json",
        f"cd rag && ../.venv/bin/python -m pytest {options} --ignore=tests/generated --cov-report=json:../reports/coverage/without-generated.json",
    ]

    if generated_data is not None:

        commands.append(f"cd rag && ../.venv/bin/python -m pytest tests/generated {options} --cov-report=json:../reports/coverage/generated-only.json")

    report = render_markdown(
        with_data, without_data, when, with_log=read_text(args.with_log), without_log=read_text(args.without_log),
        commands=commands, generated_data=generated_data, generated_log=read_text(args.generated_log),
    )

    output = Path(args.output) if args.output else REPORTS_DIR / f"coverage-{datetime.date.today()}.md"

    output.parent.mkdir(parents=True, exist_ok=True)

    output.write_text(report, encoding="utf-8")

    print(f"with generated tests:    {totals(module_rows(with_data))['percent']:.1f}%")

    print(f"without generated tests: {totals(module_rows(without_data))['percent']:.1f}%")

    print(f"Report written to {output}")

    # A report whose totals disagree with coverage's own TOTAL line must not pass silently
    return 1 if "FAILED" in report.split("## Where", 1)[0] else 0


if __name__ == "__main__":

    sys.exit(main())
