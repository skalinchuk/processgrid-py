#!/usr/bin/env bash
# Release controls of this repository.
#
#   release/check.sh commits [<range>|<tag>]    every commit of the range is a conventional commit
#                                               (a tag: the commits since the release before it;
#                                               default: since the last version tag, or all)
#   release/check.sh changelog [<from>] [<to>]  print the changelog of a range in Markdown
#                                               (default: the release before <to>, to HEAD)
#   release/check.sh schemas [<base>]           report how the published schemas changed since
#                                               <base> (default: the last version tag)
#   release/check.sh version <tag>              the tag matches the package metadata and is a
#                                               large enough step for the commits and schemas
#   release/check.sh previous <tag>             print the release before <tag> (nothing for the
#                                               first release); fails if <tag> is not above it
#   release/check.sh latest <tag>               print the version before <tag>, a pre-release
#                                               included (nothing for the first release)
#   release/check.sh api <tag>                  compare the public API with the versions before
#                                               <tag>: scripts/verify.sh api --against <latest>
#   release/check.sh approval [<environment>]   the release environment (default: release) of
#                                               this repository requires a reviewer's approval
#   release/check.sh sign <dir>                 sign every file of <dir> with Sigstore (keyless)
#   release/check.sh publish <tag> <dir> <notes-file>
#                                               create the release of <tag> with the files of <dir>
#
# approval, sign and publish run only inside the release workflow, which a version tag pushed
# by a maintainer starts, in a job that waits for a reviewer's approval; see
# release/README.md. Run from the repository root.
# Needs: bash, git, python3 (3.11 or later); sign needs cosign, approval and publish need gh.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=$(cd "$here/.." && pwd)
cd "$root"

die() { echo "$*" >&2; exit 1; }
releasing() { python3 "$here/releasing.py" "$@"; }

last_tag() {
  # The highest release tag reachable from $1 (default HEAD), pre-releases excluded.
  git tag --merged "${1:-HEAD}" --list 'v[0-9]*' --sort=-v:refname \
    | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | head -n 1 || true
}

# The release before <rev>: the last release tag reachable from its parent, if it has one.
release_before() {
  if git rev-parse -q --verify "$1^" >/dev/null; then last_tag "$1^"; fi
}

check_commits() {
  local range=${1:-} base
  if [[ -z $range ]]; then
    base=$(last_tag)
    range=${base:+$base..}HEAD
  elif [[ $range != *..* ]]; then
    base=$(release_before "$range")
    range=${base:+$base..}$range
  fi
  releasing commits "$range"
}

check_changelog() {
  local from=${1:-} to=${2:-HEAD} title
  if [[ -z $from && $to == HEAD ]]; then from=$(last_tag)
  elif [[ -z $from ]]; then from=$(release_before "$to")
  fi
  if [[ $to == HEAD ]]; then title=Unreleased; else title=$to; fi
  releasing changelog "${from:+$from..}$to" "$title"
}

check_schemas() {
  local base=${1:-}
  [[ -n $base ]] || base=$(last_tag)
  if [[ -z $base ]]; then
    echo "schemas: OK (no earlier release to compare with)"
    return 0
  fi
  releasing schemas "$base"
}

check_version() {
  [[ $# -eq 1 ]] || die "usage: release/check.sh version <tag>"
  releasing version "$1"
}

check_previous() {
  [[ $# -eq 1 ]] || die "usage: release/check.sh previous <tag>"
  releasing previous "$1"
}

check_latest() {
  [[ $# -eq 1 ]] || die "usage: release/check.sh latest <tag>"
  releasing latest "$1"
}

# The engine's API check compares the checked-out tree with the latest version it is given,
# a pre-release included, and reports the changes since it; the engine holds the tree to the
# API of the latest final release in that version's history, unless the version of the tree
# may break it. The baseline is chosen here, from the tag being released, so that a tag on
# the current commit can never be its own baseline; scripts/verify.sh api without --against
# chooses the same baseline before a tag is made.
check_api() {
  [[ $# -eq 1 ]] || die "usage: release/check.sh api <tag>"
  local latest
  latest=$(releasing latest "$1") || { echo "$latest"; echo "api: FAIL (no earlier version could be chosen for $1)"; return 1; }
  if [[ -z $latest ]]; then
    echo "api: OK ($1 is the first release; there is no earlier API to compare with)"
    return 0
  fi
  echo "api: comparing the public API of $1 with $latest and the final release before it"
  scripts/verify.sh api --against "$latest"
}

# The publishing job runs in a GitHub environment whose required reviewers approve each
# release. GitHub skips the approval when the environment has no reviewers (or does not
# exist, in which case it is created without any), so the job confirms the protection
# before it signs or publishes anything: required reviewers, and deployments limited by
# custom rules to the one tag rule v* (no branch rule, no other pattern).
check_approval() {
  local environment=${1:-release} dir status=0
  local repository=${GITHUB_REPOSITORY:?approval: GITHUB_REPOSITORY is not set}
  command -v gh >/dev/null || die "approval: gh is not installed"
  dir=$(mktemp -d)
  gh api "repos/$repository/environments/$environment" >"$dir/environment.json" || status=$?
  if [[ $status -ne 0 ]]; then
    rm -rf "$dir"
    echo "approval: FAIL (cannot read the environment $environment of $repository)"
    return 1
  fi
  # Answered only when the environment uses custom rules; without them the environment's
  # description alone fails the check, and "null" stands for the missing listing.
  gh api "repos/$repository/environments/$environment/deployment-branch-policies?per_page=100" \
    >"$dir/policies.json" || echo null >"$dir/policies.json"
  releasing approval "$environment" "$dir/environment.json" "$dir/policies.json" || status=$?
  rm -rf "$dir"
  return "$status"
}

check_sign() {
  local dir=${1:?usage: release/check.sh sign <dir>} file count=0
  command -v cosign >/dev/null || die "sign: cosign is not installed"
  for file in "$dir"/*; do
    [[ -f $file && $file != *.sigstore.json ]] || continue
    # Keyless: the signing identity is the workflow run, recorded in the transparency log.
    cosign sign-blob --yes --bundle "$file.sigstore.json" "$file" >/dev/null
    count=$((count + 1))
  done
  [[ $count -gt 0 ]] || die "sign: FAIL (no artefact in $dir)"
  echo "sign: OK ($count artefact(s) signed)"
}

check_publish() {
  [[ $# -eq 3 ]] || die "usage: release/check.sh publish <tag> <dir> <notes-file>"
  local tag=$1 dir=$2 notes=$3 flags=()
  command -v gh >/dev/null || die "publish: gh is not installed"
  [[ $tag == *-* ]] && flags+=(--prerelease)
  gh release create "$tag" --verify-tag --title "$tag" --notes-file "$notes" "${flags[@]}" "$dir"/*
  echo "publish: OK ($tag)"
}

command=${1:-}
[[ -n $command ]] || die "usage: release/check.sh commits|changelog|schemas|version|previous|latest|api|approval|sign|publish [args]"
shift
case $command in
  commits) check_commits "$@" ;;
  changelog) check_changelog "$@" ;;
  schemas) check_schemas "$@" ;;
  version) check_version "$@" ;;
  previous) check_previous "$@" ;;
  latest) check_latest "$@" ;;
  api) check_api "$@" ;;
  approval) check_approval "$@" ;;
  sign) check_sign "$@" ;;
  publish) check_publish "$@" ;;
  *) die "unknown command '$command'" ;;
esac
