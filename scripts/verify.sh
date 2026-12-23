#!/usr/bin/env bash
# Every local quality check of the project, one named argument each.
#
#   scripts/verify.sh                 # every check, in order; fails if any fails
#   scripts/verify.sh <check> [args]  # one check
#   scripts/verify.sh api --against vX.Y.Z    # the API diff against a named latest release, and
#                                     # the final release in its history
#   scripts/verify.sh spec-data [archive]     # the vendored specification data and models against
#                                     # the release archive (default: $PROCESSGRID_SPEC_ARCHIVE)
#   scripts/verify.sh mutation [--changed | --all | --shard <name>...]
#                                     # mutation testing of the changed modules of the core (every
#                                     # shard when none changed), of the changed modules only, of
#                                     # every shard, or of the named shards
#   scripts/verify.sh conformance [<spec-dir> <result-file>]
#                                     # every case of the suite of the specification unpacked in
#                                     # <spec-dir> passes; without arguments, of the pinned release
#   scripts/verify.sh conformance-progress [--update]
#                                     # the conformance cases listed as passing still pass; --update
#                                     # adds the newly passing ones
#   scripts/verify.sh benchmark --import-baseline <run-id> <result.json>...
#                                     # the baseline from the results of a nightly run
#   scripts/verify.sh benchmark --require-baseline
#                                     # fail when the baseline does not name every benchmark
#                                     # measured (the nightly run passes it)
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

checks=(format lint types architecture tests compatibility property spec-data conformance conformance-progress api build mutation benchmark)

run() { uv run --locked --quiet "$@"; }

check_format() { run ruff format --check .; }

check_lint() { run ruff check .; }

check_types() { run pyright && run mypy; }

check_architecture() { run lint-imports; }

# Unit tests with the coverage gate on each part of the package that scripts/coverage_gate.py names
# (lines and branches, each at least its minimum), the tests of the gate scripts, and the comparator
# of conformance results against its corpus, and the documents' code blocks and conformance statement.
check_tests() {
  mkdir -p reports
  run pytest tests/unit tests/scripts tests/corpus tests/docs --cov=processgrid.core --cov=processgrid.cli \
    --cov=processgrid.runtime --cov=processgrid.adapters --cov=processgrid.ports \
    --cov=processgrid.authoring --cov=processgrid.engine --cov=processgrid.sync --cov-report=term-missing \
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
  run pytest tests/unit tests/property tests/scripts tests/corpus -p no:cacheprovider
}

# The property tests, each property on at least 2,000 examples (the "verify" profile of
# tests/property/conftest.py, derandomized on CI); HYPOTHESIS_PROFILE names another profile.
check_property() {
  HYPOTHESIS_PROFILE="${HYPOTHESIS_PROFILE:-verify}" run pytest tests/property --hypothesis-show-statistics
}

# The data vendored from the pinned specification release (src/processgrid/_spec/) and the models
# generated from it (src/processgrid/core/model/_generated.py) are what the release archive gives:
# no file missing, extra or changed, the module as the generator writes it, and every valid example
# of the release loads into its model. The archive is the argument or PROCESSGRID_SPEC_ARCHIVE; the
# check fails without it.
check_spec_data() {
  local archive="${1:-${PROCESSGRID_SPEC_ARCHIVE:-}}"
  if [ -z "$archive" ]; then
    echo "no specification archive: name it as an argument or in PROCESSGRID_SPEC_ARCHIVE"
    return 1
  fi
  run python scripts/vendor_spec.py "$archive" --check || return 1
  run python scripts/generate_models.py --check || return 1
  run python scripts/generate_models.py examples "$archive"
}

# Conformance: the engine passes every case of the specification's suite. The runner writes the
# result to the file named, and conformance/result.py, the judge that conformance/check.sh uses too,
# fails unless it is complete and every case passed: one that failed, was skipped or ended in an
# error fails the check. A case that conformance/passing.txt lists and the suite does not have fails
# it too, so a directory that has lost cases does not pass.
#
# Without arguments, as in the run of every check, conformance/check.sh fetches the pinned release
# (PROCESSGRID_SPEC_ARCHIVE names a local copy of its archive) and calls this check with it; the
# result is then reports/conformance-suite-result.json.
check_conformance() {
  if [ $# -eq 0 ]; then
    conformance/check.sh conformance reports/conformance-suite-result.json
    return
  fi
  if [ $# -ne 2 ]; then
    echo "usage: scripts/verify.sh conformance [<spec-dir> <result-file>]"
    return 1
  fi
  local version
  version="$(sed -n 's/^version=//p' conformance/spec-release.txt)" || return 1
  run python scripts/conformance_runner.py "$1" "$2" || return 1
  run python conformance/result.py "$2" "$version" "$1" conformance/passing.txt
}

# Progress towards conformance: the specification pinned in conformance/spec-release.txt is
# fetched (conformance/check.sh fetch, which uses PROCESSGRID_SPEC_ARCHIVE when it is set), the
# runner writes reports/conformance-result.json with one entry for every case, and the gate fails
# when conformance/passing.txt is empty, names a case that does not pass, an entry is an error, or
# the cases of the suite, the entries and the release's results/schema-level.json disagree, or a
# case listed in any commit of the history is no longer listed without a reason in
# conformance/passing-removed.txt. "--update" adds the newly passing cases to the list; it never
# removes one. Beside the conformance check, which judges one release, this one keeps a case that
# passed once from being lost with a new release.
check_conformance_progress() {
  local update=()
  case "${1:-}" in
    "") ;;
    --update) update=(--update) ;;
    *) echo "unknown argument '$1' (only --update)"; return 1 ;;
  esac
  mkdir -p reports
  conformance/check.sh fetch reports/spec || return 1
  run python scripts/conformance_runner.py reports/spec reports/conformance-result.json || return 1
  run python scripts/conformance_progress.py reports/conformance-result.json reports/spec \
    conformance/passing.txt "${update[@]}"
}

# "--against <tag>" names the latest release, a pre-release included; by default it is the highest
# release tag reachable from HEAD and not on HEAD. The changes since it are reported, and the API of
# the latest final release in its history is kept while the version promises it.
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
  local probe status=0
  probe="$(mktemp -d)" || return 1
  probe_wheel "$probe" "$root/${artefacts[0]}" || status=$?
  rm -rf "$probe"
  return "$status"
}

# The wheel installs and imports under the package name in a new environment of its own, made in
# <dir>, as on a release runner whose cache is empty: the run-time dependencies are installed first,
# at the exact versions and hashes of uv.lock (from the package index when the cache does not have
# them), then the wheel without resolving anything, and the installed set is checked to satisfy the
# wheel's requirements. The package is fetched again from the wheel, so a wheel of the same file name
# built before is never used instead. The probe runs in <dir>, outside the source tree, and fails if
# the package it imports is not the installed one. The wheel must ship the vendored specification
# data unchanged and import the generated models.
probe_wheel() {
  local dir="$1" wheel="$2"
  uv export --locked --quiet --no-dev --no-emit-project --format requirements-txt \
    --output-file "$dir/requirements.txt" || return 1
  uv venv --quiet "$dir/venv" || return 1
  uv pip install --quiet --python "$dir/venv" --require-hashes -r "$dir/requirements.txt" ||
    return 1
  uv pip install --quiet --python "$dir/venv" --no-deps --refresh-package processgrid "$wheel" ||
    return 1
  uv pip check --quiet --python "$dir/venv" || return 1
  (cd "$dir" && "$dir/venv/bin/python" -I -c "$wheel_probe" "$root")
}

wheel_probe='
import sys
import processgrid, processgrid._spec as spec, processgrid.core.model as model
source = sys.argv[1]
assert not processgrid.__file__.startswith(source), f"imported from the source tree: {processgrid.__file__}"
files = spec.files()
assert files, "the wheel ships no specification data"
assert not spec.altered(), f"changed in the wheel: {spec.altered()}"
assert len(spec.schemas()) == len(model.SCHEMAS), "a schema without its model"
print("wheel imports", processgrid.__name__, "with", len(files), "files of specification",
      spec.spec_version(), "and", len(model.SCHEMAS), "schema models")
'

# Mutation testing of the core, in shards: one per sub-package of processgrid.core that holds
# code, and "core" for the modules directly in it (scripts/mutation_gate.py shards lists them).
#
#   scripts/verify.sh mutation                  # the modules of the core changed against the
#                                               # default branch (MUTATION_BASE, default: the
#                                               # remote's default branch, else main), committed
#                                               # or not; every shard when none changed, so that
#                                               # the full verification of the tip of the default
#                                               # branch, or of a change to the documents alone,
#                                               # mutates the whole core
#   scripts/verify.sh mutation --changed        # the changed modules alone; fails when none
#                                               # changed, naming --shard and --all
#   scripts/verify.sh mutation --shard <name>...  # the named shards, e.g. --shard cel
#   scripts/verify.sh mutation --all            # every shard, as the nightly does shard by shard
#
# Each shard is scored on its own and prints its score and its count of "# pragma: no mutate"
# exclusions; the scores are written to reports/mutation-score.json.
check_mutation() {
  mkdir -p reports
  local selection=("$@") patterns=() selected
  if [ ${#selection[@]} -eq 0 ]; then
    selection=(--changed-or-all "${MUTATION_BASE:-$(default_branch)}")
  elif [ "${selection[*]}" = "--changed" ]; then
    selection=(--changed "${MUTATION_BASE:-$(default_branch)}")
  fi
  selected="$(run python scripts/mutation_gate.py select "${selection[@]}")" || {
    echo "$selected"
    return 1
  }
  mapfile -t patterns <<<"$selected"
  rm -rf mutants
  # The property tests draw the same examples in every run, as on CI: whether a mutant is killed
  # must not depend on luck.
  HYPOTHESIS_PROFILE="${HYPOTHESIS_PROFILE:-ci}" run mutmut run \
    --max-children "${MUTATION_WORKERS:-2}" "${patterns[@]}" >reports/mutation.log 2>&1 || {
    tail -n 30 reports/mutation.log
    return 1
  }
  run mutmut results --all true >reports/mutation-results.txt || return 1
  run python scripts/mutation_gate.py gate mutants reports/mutation-results.txt \
    reports/mutation-score.json "${patterns[@]}"
}

# The default branch: the one the remote names, else main.
default_branch() {
  local remote
  remote="$(git symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null)" || remote=""
  echo "${remote:-main}"
}

# Benchmarks against benchmarks/baseline.json. A measurement is repeated (up to
# BENCHMARK_ATTEMPTS) only while it looks slower: each attempt is compared on its own, and a
# benchmark fails only when it is slower in every attempt. Noise only adds time, so a genuine
# slowdown fails every attempt and a noisy one passes on a later one.
#
# "--import-baseline <run-id> <result.json>..." replaces the baseline with the results of a
# hosted nightly run (its benchmark-results artefact, downloaded) and records the run id; it
# measures nothing. A baseline is never measured locally.
#
# A benchmark the baseline does not name yet is reported and passes; "--require-baseline", which
# the nightly run passes, makes it fail, and an empty baseline with it, so that the nightly stays
# red until a baseline is imported. Measuring again cannot change that, so it is not retried.
check_benchmark() {
  if [ "${1:-}" = "--import-baseline" ]; then
    shift
    run python scripts/benchmark_gate.py --import "$@"
    return
  fi
  local require=()
  if [ "${1:-}" = "--require-baseline" ]; then
    require=(--require-baseline)
    shift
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
    local status=0
    run python scripts/benchmark_gate.py "${require[@]}" "${results[@]}" || status=$?
    [ "$status" -eq 0 ] && return 0
    # 3: a required baseline is missing, which no other attempt can change.
    [ "$status" -eq 3 ] && return 1
    [ "$attempt" -lt "$attempts" ] && echo "attempt $attempt looks slower; measuring again"
  done
  return 1
}

verdict() {
  local name="$1"
  shift
  # A hyphen in the name of a check is an underscore in the name of its function.
  if "check_${name//-/_}" "$@"; then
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
