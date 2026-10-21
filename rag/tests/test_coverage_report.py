"""
Unit tests for tools/coverage_report.py on small hand-written coverage.py
JSON fixtures and pytest log excerpts (no pytest-cov run, no LLM).
"""

import json

import pytest

from tools import coverage_report as cr


def entry(statements, missing, executed=None):
    """One coverage.py "files" entry; `executed` defaults to the other statement lines 1..n."""
    executed = executed if executed is not None else [n for n in range(1, statements + len(missing) + 1) if n not in missing][:statements - len(missing)]
    return {
        "executed_lines": executed,
        "missing_lines": missing,
        "summary": {"num_statements": statements, "covered_lines": statements - len(missing), "missing_lines": len(missing)},
    }


def coverage(files, version="7.16.2"):
    return {"meta": {"version": version}, "files": files}


# generator.py: statements on odd lines 1..19 (blank lines in between, like this code base)
GEN_STATEMENTS = list(range(1, 20, 2))

WITH = coverage({
    "generator.py": entry(10, [15, 17], [n for n in GEN_STATEMENTS if n not in (15, 17)]),
    "llm.py": entry(4, [4], [1, 2, 3]),
    "tools/x.py": entry(2, [1, 2], []),
    "tools/__init__.py": entry(0, [], []),
    "tests/test_x.py": entry(5, [], [1, 2, 3, 4, 5]),
})

WITHOUT = coverage({
    "generator.py": entry(10, [11, 13, 15, 17], [n for n in GEN_STATEMENTS if n not in (11, 13, 15, 17)]),
    "llm.py": entry(4, [4], [1, 2, 3]),
    "tools/x.py": entry(2, [1, 2], []),
    "tools/__init__.py": entry(0, [], []),
})

GENERATED = coverage({
    "generator.py": entry(10, [1, 3, 5, 7, 9, 15, 17, 19], [11, 13]),
    "llm.py": entry(4, [3, 4], [1, 2]),
    "tools/x.py": entry(2, [1, 2], []),
})

LOG_WITH = """....
Name    Stmts   Miss  Cover   Missing
TOTAL      16      5  68.8%

1 empty file skipped.
---------- coverage: platform linux, python 3.14.4-final-0 ----------
12 passed, 2 deselected in 0.50s
"""

LOG_WITHOUT = "TOTAL      16      7  56.2%\n10 passed, 2 deselected in 0.40s\n"

LOG_GENERATED = "TOTAL      16     12  25.0%\n2 passed in 0.10s\n"


def test_module_names_are_relative_to_rag():
    assert cr.module_name("rag/tools/x.py") == "tools/x.py"
    assert cr.module_name("./././x.py") == "x.py"
    assert cr.module_name("tools\\ai_fix.py") == "tools/ai_fix.py"
    assert cr.module_name("retrieval.py") == "retrieval.py"


def test_module_rows_skip_tests_and_empty_files():
    rows = cr.module_rows(WITH)

    assert sorted(rows) == ["generator.py", "llm.py", "tools/x.py"]                 # no tests/, no 0-statement file
    assert rows["generator.py"]["percent"] == pytest.approx(80.0)
    assert rows["generator.py"]["missing_lines"] == [15, 17] and rows["llm.py"]["executed_lines"] == [1, 2, 3]
    assert cr.totals(rows) == {"statements": 16, "covered": 11, "missing": 5, "percent": pytest.approx(68.75)}
    assert cr.totals({}) == {"statements": 0, "covered": 0, "missing": 0, "percent": 100.0}


def test_compare_lists_gains_first():
    rows = cr.compare(cr.module_rows(WITH), cr.module_rows(WITHOUT))

    assert [r["module"] for r in rows] == ["generator.py", "llm.py", "tools/x.py"]
    gen = rows[0]
    assert (gen["gain_lines"], gen["newly_covered_lines"]) == (2, [11, 13])
    assert gen["gain_points"] == pytest.approx(20.0) and gen["statement_lines"] == GEN_STATEMENTS
    assert rows[1]["gain_lines"] == 0

    # a module measured in one run only
    one_sided = cr.compare({"new.py": cr.module_rows(WITH)["llm.py"]}, {})
    assert one_sided[0]["without_covered"] == 0 and one_sided[0]["statements"] == 4


def test_overlap_counts_what_only_the_generated_tests_reach():
    shared = cr.overlap(cr.module_rows(GENERATED), cr.module_rows(WITHOUT))

    assert shared == {"executed": 4, "shared": 2, "unique": 2, "unique_by_module": {"generator.py": [11, 13]}}


@pytest.mark.parametrize("log, expected", [
    ("359 passed, 16 deselected in 1.61s\n", ("359 passed, 16 deselected", "1.61")),
    # pytest prints "failed" first; the old pattern dropped it
    ("1 failed, 358 passed, 16 deselected in 2.0s\n", ("1 failed, 358 passed, 16 deselected", "2.0")),
    ("===== 3 passed, 1 skipped, 2 warnings in 0.12s =====\n", ("3 passed, 1 skipped, 2 warnings", "0.12")),
    ("2 errors in 0.3s\n", ("2 errors", "0.3")),
    ("10 passed in 1.0s\nrerun\n11 passed in 1.1s\n", ("11 passed", "1.1")),
    ("no summary here", None),
    (None, None),
])
def test_pytest_summary_parsing(log, expected):
    assert cr.test_counts(log) == expected


def test_count_python_version_and_log_total():
    assert cr.count_of("1 failed, 358 passed, 16 deselected", "passed") == 358
    assert cr.count_of("1 failed, 358 passed", "failed") == 1 and cr.count_of("3 passed", "failed") == 0
    assert cr.python_version(LOG_WITH) == "3.14.4" and cr.python_version("nothing") is None
    assert cr.log_total(LOG_WITH) == (16, 5) and cr.log_total("no table") is None


def test_cross_check_reports_agreement_and_differences():
    good = {"statements": 16, "missing": 5}

    assert cr.cross_check([("with", good, LOG_WITH)]).startswith("Cross-check: the totals above equal")
    assert "FAILED: with: log 16 statements / 5 missing, report 16 / 6" in cr.cross_check([("with", {"statements": 16, "missing": 6}, LOG_WITH)])
    assert cr.cross_check([("with", good, None)]) is None


def test_format_lines_collapses_ranges():
    assert cr.format_lines([]) == "-"
    assert cr.format_lines([3, 1, 2, 7, 9, 10]) == "1-3, 7, 9-10"
    # blank lines between statements do not break a range of missing statements
    assert cr.format_lines([11, 13, 15, 19], statements=GEN_STATEMENTS) == "11-15, 19"
    assert cr.format_lines(list(range(1, 40, 2)), limit=3) == "1, 3, 5, ... (+17)"


def test_usefulness_text_follows_the_numbers():
    rows = cr.compare(cr.module_rows(WITH), cr.module_rows(WITHOUT))
    total_with, total_without = cr.totals(cr.module_rows(WITH)), cr.totals(cr.module_rows(WITHOUT))
    shared = cr.overlap(cr.module_rows(GENERATED), cr.module_rows(WITHOUT))

    text = cr.usefulness_text(rows, total_with, total_without, generated_tests=2, shared=shared)

    assert text.startswith("The 2 generated tests (reports/generated-tests-2026-10-07.md: 48 of 50 kept on 2026-10-07, 7 target modules)")
    assert "add 2 covered statement(s) to the hand-written suite: total line coverage 56.2% -> 68.8% (+12.50 points)" in text
    assert "led by `generator.py` (60.0% -> 80.0%, +2 line(s): 11-13)" in text
    assert "Run on their own they execute 4 statements, 2 (50.0%) of which" in text
    assert "For 1 of the 2 modules the generator targeted (`llm.py`)" in text
    assert "They raise coverage by 12.5 points" in text and "it was not run for this report" in text

    flat = cr.usefulness_text(cr.compare(cr.module_rows(WITHOUT), cr.module_rows(WITHOUT)), total_without, total_without)
    assert flat.startswith("The generated tests (") and "add 0 covered statement(s)" in flat
    assert "No module gains a single line." in flat and "redundant today" in flat and "Run on their own" not in flat


def test_render_markdown_tables_and_sections():
    report = cr.render_markdown(
        WITH, WITHOUT, "2026-10-21 23:00", with_log=LOG_WITH, without_log=LOG_WITHOUT, commands=["scripts/coverage.sh"],
        generated_data=GENERATED, generated_log=LOG_GENERATED,
    )

    assert report.startswith("# Test coverage with vs without LLM-generated tests — 2026-10-21 23:00")
    assert "(coverage.py 7.16.2, Python 3.14.4)" in report
    assert "| with generated tests | 12 passed, 2 deselected | 16 | 11 | 5 | **68.8%** |" in report
    assert "| without generated tests | 10 passed, 2 deselected | 16 | 9 | 7 | **56.2%** |" in report
    assert "| difference | +2 tests | | +2 | -2 | +12.50 points |" in report
    assert "| generated tests only | 2 passed | 16 | 4 | 12 | 25.0% |" in report
    assert "Cross-check: the totals above equal the TOTAL line coverage printed in the pytest log of each run (with, without, generated only)." in report
    assert "| `generator.py` | 60.0% | 80.0% | +2 | 11-13 |" in report
    assert "4 statements executed, 2 of them also executed by the hand-written suite, 2 only by the generated tests (`generator.py` 11-13)" in report
    assert "| `tools/x.py` | 2 | 2 | 0.0% | 2 | 0.0% |  |" in report and "tools/__init__.py" not in report and "test_x" not in report
    assert "## Least covered modules (with generated tests)" in report and "| `tools/x.py` | 0.0% | 1-2 |" in report
    assert report.rstrip().endswith("    scripts/coverage.sh")


def test_render_markdown_without_logs_or_generated_run():
    report = cr.render_markdown(WITHOUT, WITHOUT, "now")

    assert "| with generated tests | n/a |" in report and "generated tests only" not in report
    assert "| (none) | | | | the generated tests cover no line the hand-written suite misses |" in report
    assert "Cross-check" not in report


def write(path, data):
    path.write_text(json.dumps(data) if not isinstance(data, str) else data)
    return str(path)


def test_main_writes_the_report(tmp_path, capsys):
    argv = [
        "--with", write(tmp_path / "w.json", WITH), "--without", write(tmp_path / "wo.json", WITHOUT),
        "--generated-only", write(tmp_path / "g.json", GENERATED),
        "--with-log", write(tmp_path / "w.log", LOG_WITH), "--without-log", write(tmp_path / "wo.log", LOG_WITHOUT),
        "--generated-log", write(tmp_path / "g.log", LOG_GENERATED), "--output", str(tmp_path / "out" / "coverage.md"),
    ]

    assert cr.main(argv) == 0

    out = capsys.readouterr().out
    assert "with generated tests:    68.8%" in out and "without generated tests: 56.2%" in out
    report = (tmp_path / "out" / "coverage.md").read_text()
    assert "pytest tests/generated" in report and "| generated tests only |" in report


def test_main_fails_on_a_mismatch_or_unreadable_input(tmp_path, capsys):
    base = ["--with", write(tmp_path / "w.json", WITH), "--without", write(tmp_path / "wo.json", WITHOUT), "--output", str(tmp_path / "r.md")]

    # the log's TOTAL disagrees with the JSON: the report says so and the exit code is 1
    assert cr.main(base + ["--with-log", write(tmp_path / "bad.log", "TOTAL 16 9 43.8%\n")]) == 1
    assert "Cross-check against the TOTAL lines of the pytest logs FAILED" in (tmp_path / "r.md").read_text()

    assert cr.main(["--with", str(tmp_path / "missing.json"), "--without", str(tmp_path / "wo.json")]) == 2
    assert cr.main(["--with", write(tmp_path / "broken.json", "{"), "--without", str(tmp_path / "wo.json")]) == 2
    assert "Cannot read a coverage JSON report" in capsys.readouterr().out
