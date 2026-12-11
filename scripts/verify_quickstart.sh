#!/usr/bin/env bash
# Offline quickstart verification for Elves. This script reads .env.example only;
# it never opens or sources the secret .env file.

set -euo pipefail

cd "$(dirname "$0")/.."

failures=0
subcommands=(init bridge cleanup run watch jobs report receipts say doctor ps pull bench disk hands)

pass() {
    printf 'PASS: %s\n' "$1"
}

fail() {
    printf 'FAIL: %s\n' "$1"
    failures=$((failures + 1))
}

run_elves() {
    if [[ -n "${ELVES_PYTHON:-}" ]]; then
        "$ELVES_PYTHON" -c 'from elves.cli import app; app()' "$@"
    else
        uv run elves "$@"
    fi
}

run_pytest_suite() {
    # Live tests are opt-in, but force them off here so verification stays offline
    # even when the caller's shell happens to export ELVES_LIVE_TESTS=1.
    if [[ -n "${ELVES_PYTHON:-}" ]]; then
        ELVES_LIVE_TESTS=0 "$ELVES_PYTHON" -m pytest -q
    else
        ELVES_LIVE_TESTS=0 uv run pytest -q
    fi
}

last_nonempty_line() {
    local text="$1" line detail=""
    while IFS= read -r line || [[ -n "$line" ]]; do
        if [[ -n "$line" ]]; then
            detail="$line"
        fi
    done <<< "$text"
    if ((${#detail} > 180)); then
        detail="${detail:0:177}..."
    fi
    printf '%s' "$detail"
}

check_command() {
    local label="$1"
    shift
    local output status detail
    if output="$(run_elves "$@" 2>&1)"; then
        pass "$label exits 0"
    else
        status=$?
        detail="$(last_nonempty_line "$output")"
        if [[ -n "$detail" ]]; then
            fail "$label exits 0 (exit $status: $detail)"
        else
            fail "$label exits 0 (exit $status)"
        fi
    fi
}

check_env_example() {
    local example=".env.example"
    local config="elves/config.py"
    local line var count=0

    if [[ ! -f "$example" ]]; then
        fail "$example exists"
        return
    fi
    if [[ ! -f "$config" ]]; then
        fail "$config exists"
        return
    fi

    while IFS= read -r line || [[ -n "$line" ]]; do
        if [[ $line =~ ^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*= ]]; then
            var="${BASH_REMATCH[2]}"
            count=$((count + 1))
            if grep -q -- "$var" "$config"; then
                pass "$example variable $var is read by $config"
            else
                fail "$example variable $var is read by $config"
            fi
        fi
    done < "$example"

    if ((count == 0)); then
        fail "$example declares at least one variable"
    fi
}

check_help_output() {
    check_command "elves --help" --help
    local subcommand
    for subcommand in "${subcommands[@]}"; do
        check_command "elves $subcommand --help" "$subcommand" --help
    done
}

check_readme() {
    local readme="README.md"
    local subcommand

    if [[ ! -f "$readme" ]]; then
        fail "$readme exists"
        return
    fi

    for subcommand in "${subcommands[@]}"; do
        if grep -Eq -- "(^|[^A-Za-z0-9_-])${subcommand}([^A-Za-z0-9_-]|$)" "$readme"; then
            pass "$readme mentions the $subcommand subcommand"
        else
            fail "$readme mentions the $subcommand subcommand"
        fi
    done
}

check_offline_tests() {
    local output status detail
    if output="$(run_pytest_suite 2>&1)"; then
        pass "offline test suite passes (pytest -q)"
    else
        status=$?
        detail="$(last_nonempty_line "$output")"
        if [[ -n "$detail" ]]; then
            fail "offline test suite passes (pytest -q) (exit $status: $detail)"
        else
            fail "offline test suite passes (pytest -q) (exit $status)"
        fi
    fi
}

check_env_example
check_help_output
check_readme
check_offline_tests

if ((failures == 0)); then
    printf 'PASS: all quickstart checks passed\n'
else
    if ((failures == 1)); then
        printf 'FAIL: quickstart verification found 1 failing check\n'
    else
        printf 'FAIL: quickstart verification found %d failing checks\n' "$failures"
    fi
    exit 1
fi
