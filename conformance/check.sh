#!/usr/bin/env bash
# Conformance and eval slots of this repository.
#
#   conformance/check.sh slots                     say which slots the engine has activated
#   conformance/check.sh fetch <dir>               download the pinned specification release,
#                                                  verify its SHA-256, unpack it into <dir>
#                                                  (PROCESSGRID_SPEC_ARCHIVE=<file>: use that local
#                                                  copy of the archive instead of downloading it)
#   conformance/check.sh archive <file>            the same checks; write the archive itself to <file>
#   conformance/check.sh conformance [<result>]    fetch, run the engine's conformance runner,
#                                                  require 100 % (default result:
#                                                  dist/conformance-result.json)
#   conformance/check.sh candidate <archive> <version> <sha256> [<result>]
#                                                  run the suite of a later, local release archive
#                                                  of the specification, given with its version and
#                                                  SHA-256, with the data of that release; print the
#                                                  counts of each outcome per case type and every
#                                                  skipped case (default result:
#                                                  reports/conformance-candidate-<version>.json);
#                                                  fails unless the archive is whole by its own
#                                                  SHA256SUMS, its CHANGELOG.md gives <version>,
#                                                  every case type has a case and every case but
#                                                  the http cases passes (a claim as an engine).
#                                                  A local command: it never replaces the pinned run
#   conformance/check.sh evals                     run the engine's eval suites
#   conformance/check.sh authoring-evals           run the specification's authoring benchmark
#
# A slot is active when `scripts/verify.sh --list` names it. An inactive slot is skipped
# with a message naming the command the engine must provide:
#
#   scripts/verify.sh conformance <spec-dir> <result-file>
#       run the conformance suite of the specification unpacked in <spec-dir> and write the
#       result in the specification's conformance result format to <result-file>
#   scripts/verify.sh evals
#       run `pg eval` on every eval suite of the repository; fail when a suite is below its
#       threshold
#   scripts/verify.sh authoring-evals
#       run the specification's authoring benchmark; fail on any regression in authoring
#       success against the recorded baseline
#
# Run from the repository root. Needs: bash, curl, tar, python3 (3.11 or later).
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=$(cd "$here/.." && pwd)
pin_file="$here/spec-release.txt"
work=$(mktemp -d)
# A directory of work beside a destination, removed on any exit; empty when there is none.
staged=""
trap 'rm -rf "$work"; [[ -z $staged ]] || rm -rf "$staged"' EXIT
cd "$root"

die() { echo "$*" >&2; exit 1; }

declare -A slot_command=(
  [conformance]="scripts/verify.sh conformance <spec-dir> <result-file> (the conformance runner: run the specification's suite, write the result in its conformance result format, 100 % required)"
  [evals]="scripts/verify.sh evals (run \`pg eval\` on every eval suite; fail when a suite is below its threshold)"
  [authoring-evals]="scripts/verify.sh authoring-evals (run the specification's authoring benchmark; fail on any regression in authoring success)"
)
slots=(conformance evals authoring-evals)

# The checks the engine names, read once. Only a listing that succeeded says a slot is
# inactive: a verifier that is missing, fails or lists nothing at all is an error.
listed=""
listed_ok=0
list_checks() {
  [[ $listed_ok -eq 1 ]] && return 0
  local status=0
  if [[ ! -x scripts/verify.sh ]]; then
    die "conformance: FAIL (scripts/verify.sh is missing or not executable; cannot tell which slots are active)"
  fi
  listed=$(scripts/verify.sh --list) || status=$?
  if [[ $status -ne 0 ]]; then
    die "conformance: FAIL (scripts/verify.sh --list exited with $status; cannot tell which slots are active)"
  fi
  if [[ -z ${listed//[[:space:]]/} ]]; then
    die "conformance: FAIL (scripts/verify.sh --list named no check; cannot tell which slots are active)"
  fi
  listed_ok=1
}

active() { list_checks && grep -qxF "$1" <<<"$listed"; }

# Print a GitHub Actions annotation in CI, a plain line elsewhere.
notice() {
  if [[ ${GITHUB_ACTIONS:-} == true ]]; then echo "::notice title=$1::$2"; else echo "$1: $2"; fi
}

skip() {
  notice "$1 skipped" "the engine does not provide it yet; to activate it, add the check '$1' to scripts/verify.sh: ${slot_command[$1]}"
}

pin() {
  local value
  value=$(sed -n "s/^$1=//p" "$pin_file" | tail -n 1)
  [[ -n $value ]] || die "conformance: FAIL ('$1' is empty in conformance/spec-release.txt; pin the specification release first)"
  echo "$value"
}

sha256() {
  if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1
  fi
}

do_slots() {
  local slot state
  list_checks
  for slot in "${slots[@]}"; do
    if active "$slot"; then state=true; else state=false; skip "$slot"; fi
    echo "$slot: active=$state"
    if [[ -n ${GITHUB_OUTPUT:-} ]]; then echo "$slot=$state" >>"$GITHUB_OUTPUT"; fi
  done
}

# Put the pinned archive at $1: the local copy that PROCESSGRID_SPEC_ARCHIVE names, or the
# download of the pinned url. Prints where it came from.
obtain() {
  local archive=$1 url=$2 version=$3 local_copy=${PROCESSGRID_SPEC_ARCHIVE:-} code
  if [[ -n $local_copy ]]; then
    [[ -f $local_copy ]] ||
      die "conformance: FAIL (PROCESSGRID_SPEC_ARCHIVE names $local_copy, which is not a file)"
    cp "$local_copy" "$archive" || die "conformance: FAIL (cannot read $local_copy)"
    echo "$local_copy"
    return 0
  fi
  code=$(curl -sSL --retry 3 -o "$archive" -w '%{http_code}' "$url") || code=${code:-000}
  if [[ $code == 404 ]]; then
    if [[ ${GITHUB_ACTIONS:-} == true ]]; then
      echo "::error title=specification not yet published::$url answers 404" >&2
    fi
    die "conformance: FAIL (specification $version not yet published: $url answers 404; set PROCESSGRID_SPEC_ARCHIVE to a local copy of the archive)"
  fi
  if [[ ! -s $archive || ( $code != 200 && $code != 000 ) ]]; then
    die "conformance: FAIL (cannot download $url: status $code)"
  fi
  echo "$url"
}

# Put the pinned archive at $work/spec.tar.gz and check that it is the pinned release: its digest,
# and its single top-level directory processgrid-spec-<version>/. Sets `from` (where it came from)
# and `got` (its digest).
verified_archive() {
  local archive=$work/spec.tar.gz url want version
  version=$(pin version)
  url=$(pin url)
  want=$(pin sha256)
  from=$(obtain "$archive" "$url" "$version")
  checked_archive "$archive" "$version" "$want" pinned
}

# Check that the archive $1, which came from $from, is the release $2 with the SHA-256 $3, which
# the word $4 says where it was given: its digest, no member outside the directory, and its single
# top-level directory processgrid-spec-<version>/. Sets `got` (its digest).
checked_archive() {
  local archive=$1 version=$2 want=$3 given=$4 root members unsafe tops
  root=processgrid-spec-$version
  got=$(sha256 "$archive")
  if [[ $got != "$want" ]]; then
    die "conformance: FAIL (digest mismatch for $from: $given $want, fetched $got)"
  fi
  members=$(tar -tzf "$archive") || die "conformance: FAIL (cannot list $from)"
  # A member that is absolute or has a ".." component would be unpacked outside the directory; it
  # fails before anything is unpacked.
  unsafe=$(grep -m 1 -E '^/|(^|/)\.\.(/|$)' <<<"$members") || true
  if [[ -n $unsafe ]]; then
    die "conformance: FAIL (unsafe member $unsafe in $from: absolute or with a '..' component)"
  fi
  # A release archive holds exactly one top-level directory, processgrid-spec-<version>/; its name
  # is the only place the archive states its version, so it must be the pinned one.
  tops=$(sed -e 's#^\./##' -e 's#/.*##' <<<"$members" | grep -v '^$' | sort -u) || true
  if [[ $tops != "$root" ]]; then
    die "conformance: FAIL (the archive is not the $given version $version: expected the single top-level directory $root/, found: $(tr '\n' ' ' <<<"$tops"))"
  fi
}

# Make the directory that will hold the destination $1 and a directory of work in it, in
# `staged`, so that the destination is replaced by a rename within one directory. Every step
# fails the command.
stage_beside() {
  local parent
  parent=$(dirname "$1")
  mkdir -p "$parent" 2>/dev/null || die "conformance: FAIL (cannot create the directory $parent for $1)"
  staged=$(mktemp -d "$parent/.conformance-staged.XXXXXX" 2>/dev/null) ||
    die "conformance: FAIL (cannot write in $parent, so $1 cannot be replaced)"
}

do_archive() {
  local file=${1:?usage: conformance/check.sh archive <file>} from got
  verified_archive
  [[ ! -d $file || -L $file ]] || die "conformance: FAIL ($file is a directory; the archive is a file)"
  stage_beside "$file"
  cp "$work/spec.tar.gz" "$staged/spec.tar.gz" || die "conformance: FAIL (cannot write the archive beside $file)"
  # A rename within one directory: the earlier file stays until the new one replaces it whole.
  mv -f "$staged/spec.tar.gz" "$file" || die "conformance: FAIL (cannot put the archive at $file)"
  rm -rf "$staged"
  staged=""
  echo "archive: OK (specification $(pin version), sha256 $got, from $from, in $file)"
}

do_fetch() {
  local dir=${1:?usage: conformance/check.sh fetch <dir>} from got unpacked=$work/unpacked
  verified_archive
  # Unpacked and checked aside, and moved to <dir> only when complete: a failure leaves nothing.
  mkdir -p "$unpacked"
  tar -xzf "$work/spec.tar.gz" -C "$unpacked" --strip-components=1 ||
    die "conformance: FAIL (cannot unpack $from)"
  [[ -d $unpacked/conformance/cases ]] || die "conformance: FAIL (the archive has no conformance/cases directory)"
  [[ -f $unpacked/conformance/result.schema.json ]] ||
    die "conformance: FAIL (the archive has no conformance/result.schema.json)"
  # Moved beside <dir> first, then swapped in by renames within one directory: a failure at any
  # step leaves the earlier <dir>, if there was one, as it was.
  stage_beside "$dir"
  mv "$unpacked" "$staged/new" || die "conformance: FAIL (cannot move the unpacked specification beside $dir)"
  if [[ -e $dir || -L $dir ]]; then
    mv "$dir" "$staged/old" || die "conformance: FAIL (cannot move the earlier $dir aside)"
  fi
  if ! mv "$staged/new" "$dir"; then
    if [[ -e $staged/old || -L $staged/old ]]; then
      if ! mv "$staged/old" "$dir"; then
        local kept=$staged/old
        staged=""  # kept, not removed on exit: it holds the earlier specification
        die "conformance: FAIL (cannot put the specification at $dir, nor the earlier one back, which is in $kept)"
      fi
    fi
    die "conformance: FAIL (cannot put the specification at $dir; the earlier one is kept)"
  fi
  rm -rf "$staged"
  staged=""
  echo "fetch: OK (specification $(pin version), sha256 $got, from $from, in $dir)"
}

do_conformance() {
  local result=${1:-dist/conformance-result.json} status=0
  list_checks
  if ! active conformance; then skip conformance; return 0; fi
  do_fetch "$work/spec"
  mkdir -p "$(dirname "$result")"
  rm -f "$result"
  scripts/verify.sh conformance "$work/spec" "$result" || status=$?
  [[ -f $result ]] || die "conformance: FAIL (the runner wrote no result file at $result)"
  python3 "$here/result.py" "$result" "$(pin version)" "$work/spec" || status=1
  if [[ $status -ne 0 ]]; then
    echo "conformance: FAIL (runner exit status or result above)"
    return 1
  fi
}

# The suite of a later release than the pinned one, from a local archive given with its version
# and SHA-256: checked as the pinned archive is, unpacked aside, and run with the data of that
# release (scripts/conformance_runner.py --candidate). The vendored data, the pin and the list of
# passing cases take no part, and the pinned run is not affected.
do_candidate() {
  local usage="usage: conformance/check.sh candidate <archive> <version> <sha256> [<result>]"
  local archive=${1:?$usage} version=${2:?$usage} want=${3:?$usage} result=${4:-} got status=0
  result=${result:-reports/conformance-candidate-$version.json}
  [[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+([-+][0-9A-Za-z.+-]+)?$ ]] ||
    die "conformance: FAIL (the candidate version '$version' is not a version)"
  [[ $want =~ ^[0-9a-f]{64}$ ]] ||
    die "conformance: FAIL (the candidate SHA-256 '$want' is not 64 lowercase hexadecimal digits)"
  [[ -f $archive ]] || die "conformance: FAIL (the candidate archive $archive is not a file)"
  from=$archive
  cp "$archive" "$work/candidate.tar.gz" || die "conformance: FAIL (cannot read $archive)"
  checked_archive "$work/candidate.tar.gz" "$version" "$want" candidate
  mkdir -p "$work/candidate"
  tar -xzf "$work/candidate.tar.gz" -C "$work/candidate" --strip-components=1 ||
    die "conformance: FAIL (cannot unpack $archive)"
  [[ -d $work/candidate/conformance/cases ]] ||
    die "conformance: FAIL (the archive has no conformance/cases directory)"
  # Every file as the release's own SHA256SUMS lists it, and the version its CHANGELOG.md gives.
  python3 "$here/release.py" "$work/candidate" "$version" ||
    die "conformance: FAIL (the archive is not the whole release $version that its SHA256SUMS and CHANGELOG.md describe)"
  echo "candidate: specification $version, sha256 $got, from $archive (pinned: $(pin version))"
  mkdir -p "$(dirname "$result")"
  rm -f "$result"
  uv run --locked --quiet python scripts/conformance_runner.py "$work/candidate" "$result" \
    --spec-version "$version" --candidate || status=$?
  if [[ $status -ne 0 ]]; then
    echo "candidate: FAIL (specification $version: a case type has no case, a case other than an http case failed, ended in an error or was skipped, or the run stopped)"
    return 1
  fi
  [[ -f $result ]] || die "candidate: FAIL (the runner wrote no result file at $result)"
  # The result is judged as the pinned one is, for a claim as an engine: every case but the
  # http cases passes.
  if ! python3 "$here/result.py" --engine "$result" "$version" "$work/candidate"; then
    echo "candidate: FAIL (specification $version: the result above is not that of a claim as an engine)"
    return 1
  fi
  echo "candidate: OK (specification $version: every case passed but the http cases, which are listed above as skipped)"
}

do_slot() {
  list_checks
  if ! active "$1"; then skip "$1"; return 0; fi
  scripts/verify.sh "$1"
}

command=${1:-}
[[ -n $command ]] || die "usage: conformance/check.sh slots|fetch|archive|conformance|candidate|evals|authoring-evals [args]"
shift
case $command in
  slots) do_slots ;;
  fetch) do_fetch "$@" ;;
  archive) do_archive "$@" ;;
  conformance) do_conformance "$@" ;;
  candidate) do_candidate "$@" ;;
  evals | authoring-evals) do_slot "$command" ;;
  *) die "unknown command '$command'" ;;
esac
