#!/usr/bin/env bash
# Line coverage of the rag/ package: hand-written suite WITH and WITHOUT the
# LLM-generated regression tests (tests/generated/, made by
# tools/generate_tests.py), plus the generated tests on their own, so the
# usefulness of AI-generated tests can be measured instead of assumed.
#
# Runs from the repository root with the host venv (no Docker, no LLM):
#     scripts/coverage.sh                 # writes reports/coverage-<date>.md
#     PYTHON=python3 scripts/coverage.sh  # another interpreter
#
# Outputs (reports/coverage/ is gitignored raw data; the .md is kept):
#     reports/coverage/with-generated.json      coverage.py JSON, full suite
#     reports/coverage/without-generated.json   coverage.py JSON, --ignore=tests/generated
#     reports/coverage/generated-only.json      coverage.py JSON, tests/generated alone
#     reports/coverage/*.log                    the pytest --cov-report=term-missing output
#     reports/coverage-<date>.md                rendered by rag/tools/coverage_report.py
#
# Exit status: 0 when every pytest run passed and the report was written,
# 1 otherwise (the report is still written, with the failed counts in it).
#
# The JSON of the run WITHOUT generated tests is the input for coverage-guided
# generation:  python rag/tools/generate_tests.py --all --uncovered reports/coverage/without-generated.json
set -uo pipefail

cd "$(dirname "$0")/.."

PY=${PYTHON:-"$PWD/.venv/bin/python"}
DATE=${DATE:-$(date +%F)}   # override to re-render a given day: DATE=2026-10-21 scripts/coverage.sh
OUT=reports/coverage

mkdir -p "$OUT"

run_suite() {
    # $1 = label, remaining args = extra pytest arguments; returns pytest's status
    local label=$1; shift
    echo "== pytest with coverage: $label =="
    (
        cd rag && "$PY" -m pytest -q -p no:cacheprovider "$@" \
            --cov=. --cov-config=../scripts/coveragerc \
            --cov-report=term-missing \
            --cov-report="json:../$OUT/$label.json"
    ) > "$OUT/$label.log" 2>&1
    local status=$?
    grep -E "passed|failed|error|^TOTAL" "$OUT/$label.log" || true
    return $status
}

status=0

run_suite with-generated || status=1
run_suite without-generated --ignore=tests/generated || status=1
run_suite generated-only tests/generated || status=1

"$PY" rag/tools/coverage_report.py \
    --with "$OUT/with-generated.json" \
    --without "$OUT/without-generated.json" \
    --generated-only "$OUT/generated-only.json" \
    --with-log "$OUT/with-generated.log" \
    --without-log "$OUT/without-generated.log" \
    --generated-log "$OUT/generated-only.log" \
    --output "reports/coverage-$DATE.md" || status=1

exit $status
