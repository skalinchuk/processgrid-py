#!/usr/bin/env bash
# Every local quality check of the project, one named argument each.
#
#   scripts/verify.sh                 # every check, in order; fails if any fails
#   scripts/verify.sh <check> [args]  # one check
#   scripts/verify.sh api --against vX.Y.Z    # the API diff against a named previous release
#   scripts/verify.sh benchmark --import-baseline <run-id> <result.json>...
#                                     # the baseline from the results of a nightly run
#   scripts/verify.sh --list          # the names of the checks, one per line
#
# A check runs as the condition of an "if", where "set -e" does not apply: every step that can
# fail returns explicitly. Each check ends with one verdict line, "<check>: PASS" or "<check>: FAIL", and a non-zero exit
# code on failure. Tools run from the locked environment (uv run --locked). Reports go to reports/.
#
# Environment: MUTATION_WORKERS (default 2) bounds the parallel mutation test runs;
# BENCHMARK_ATTEMPTS (default 3) bounds the benchmark measurements before a slowdown is reported.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

checks=(format lint types architecture tests compatibility property api build mutation benchmark)

run() { uv run --locked --quiet "$@"; }

check_format() { run ruff format --check .; }

check_lint() { run ruff check .; }

check_types() { run pyright && run mypy; }

check_architecture() { run lint-imports; }

# Unit tests with the coverage gate on the core (lines and branches, each at least its minimum), and the tests of the gate scripts.
check_tests() {
  mkdir -p reports
  run pytest tests/unit tests/scripts --cov=processgrid.core --cov-report=term-missing \
    --cov-report=xml:reports/coverage.xml --cov-report=json:reports/coverage.json || return 1
  run python scripts/coverage_gate.py reports/coverage.json
}

# The unit, property and gate-script tests on the interpreter that UV_PYTHON names (default: the
# one in .python-version), without the gates that measure. CI runs it on every supported version
# other than the default; it fails when the interpreter is not the one asked for.
check_compatibility() {
  local want="${UV_PYTHON:-$(cat .python-version)}" have
  have="$(run python -c 'import sys; print("%d.%d" % sys.version_info[:2])')" || return 1
  echo "python $have (asked for $want)"
  [ "$have" = "$want" ] || { echo "running on python $have, not $want"; return 1; }
  run pytest tests/unit tests/property tests/scripts -p no:cacheprovider
}

check_property() { run pytest tests/property --hypothesis-show-statistics; }

# "--against <tag>" names the previous release; by default it is the highest release tag
# reachable from HEAD and not on HEAD.
check_api() { run python scripts/api_check.py "$@"; }

# The wheel and source distribution in dist/; the wheel must import under the package name.
check_build() {
  rm -rf dist
  uv build --quiet --out-dir dist || return 1
  local artefacts=(dist/*.whl dist/*.tar.gz)
  for artefact in "${artefacts[@]}"; do
    [ -f "$artefact" ] || { echo "missing artefact: $artefact"; return 1; }
  done
  ls -1 dist
  # The wheel installs and imports under the package name, in a new environment without the
  # project; no cache, so a wheel of the same file name built before is never used instead.
  uv run --isolated --no-project --offline --no-cache --quiet --with "${artefacts[0]}" \
    python -c 'import processgrid; print("wheel imports", processgrid.__name__)' || return 1
}

# Mutation testing of the core; the score is written to reports/mutation-score.json.
check_mutation() {
  mkdir -p reports
  rm -rf mutants
  run mutmut run --max-children "${MUTATION_WORKERS:-2}" >reports/mutation.log 2>&1 || {
    tail -n 30 reports/mutation.log
    return 1
  }
  run mutmut results
  run mutmut export-cicd-stats >/dev/null
  run python scripts/mutation_gate.py mutants/mutmut-cicd-stats.json reports/mutation-score.json
}

# Benchmarks against benchmarks/baseline.json. A measurement is repeated (up to
# BENCHMARK_ATTEMPTS) only while it looks slower: each attempt is compared on its own, and a
# benchmark fails only when it is slower in every attempt. Noise only adds time, so a genuine
# slowdown fails every attempt and a noisy one passes on a later one.
#
# "--import-baseline <run-id> <result.json>..." replaces the baseline with the results of a
# hosted nightly run (its benchmark-results artefact, downloaded) and records the run id; it
# measures nothing. A baseline is never measured locally.
check_benchmark() {
  if [ "${1:-}" = "--import-baseline" ]; then
    shift
    run python scripts/benchmark_gate.py --import "$@"
    return
  fi
  if [ $# -gt 0 ]; then
    echo "unknown argument '$1' (a baseline is imported: --import-baseline <run-id> <result.json>...)"
    return 1
  fi
  mkdir -p reports
  rm -f reports/benchmark-*.json reports/benchmark-*.log
  local attempts="${BENCHMARK_ATTEMPTS:-3}" results=() attempt
  if ! [[ "$attempts" =~ ^[1-9][0-9]*$ ]]; then
    echo "BENCHMARK_ATTEMPTS='$attempts': a positive whole number expected"
    return 1
  fi
  for ((attempt = 1; attempt <= attempts; attempt++)); do
    run pytest tests/benchmarks --benchmark-only --benchmark-disable-gc \
      --benchmark-json="reports/benchmark-$attempt.json" >"reports/benchmark-$attempt.log" 2>&1 || {
      tail -n 30 "reports/benchmark-$attempt.log"
      return 1
    }
    results+=("reports/benchmark-$attempt.json")
    if run python scripts/benchmark_gate.py "${results[@]}"; then
      return 0
    fi
    [ "$attempt" -lt "$attempts" ] && echo "attempt $attempt looks slower; measuring again"
  done
  return 1
}

verdict() {
  local name="$1"
  shift
  if "check_$name" "$@"; then
    echo "$name: PASS"
  else
    echo "$name: FAIL"
    return 1
  fi
}

case "${1:-}" in
  --list)
    printf '%s\n' "${checks[@]}"
    ;;
  "")
    failed=()
    for name in "${checks[@]}"; do
      echo "=== $name"
      verdict "$name" || failed+=("$name")
    done
    if [ ${#failed[@]} -gt 0 ]; then
      echo "verify: FAIL: ${failed[*]}"
      exit 1
    fi
    echo "verify: PASS: ${#checks[@]} checks"
    ;;
  *)
    name="$1"
    shift
    if [[ " ${checks[*]} " != *" $name "* ]]; then
      echo "verify: unknown check '$name' (known: ${checks[*]})" >&2
      exit 2
    fi
    verdict "$name" "$@"
    ;;
esac
