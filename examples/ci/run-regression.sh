#!/bin/sh
set -eu

test -f "${TESTPILOT_DB:?}"
mkdir -p artifacts

if [ -n "${TESTPILOT_SUITE_ID:-}" ]; then
    set -- --db "$TESTPILOT_DB" suite-run --suite "$TESTPILOT_SUITE_ID"
    if [ -n "${TESTPILOT_SQLITE_CONNECTION_ID:-}" ]; then
        set -- "$@" --database "$TESTPILOT_SQLITE_CONNECTION_ID"
    fi
else
    set -- --db "$TESTPILOT_DB" run
fi

exec testpilot-run "$@" --project "${TESTPILOT_PROJECT_ID:?}" --environment "${TESTPILOT_ENVIRONMENT:?}" \
    --junit artifacts/junit.xml --html artifacts/report.html --enforce-quality-gate
