#!/usr/bin/env bash
# Security controls of this repository. Threshold: no high finding that is not accepted.
#
#   security/check.sh                    run every control below, in order
#   security/check.sh accepted           validate security/accepted-findings.txt (expired fails)
#   security/check.sh sast               static analysis (Semgrep)
#   security/check.sh deps               dependency audit of the lockfile (OSV-Scanner)
#   security/check.sh secrets            secret scan of the full git history (Gitleaks)
#   security/check.sh sbom [out-file]    CycloneDX SBOM of the dependencies (Syft)
#   security/check.sh forbidden-terms [<repository>]
#                                        terms from $FORBIDDEN_TERMS in tree, history, messages,
#                                        refs; of <repository> (default: this one), with this
#                                        script's scanner, never with code from <repository>
#   security/check.sh fetch-refs <repository> [<ref>...]
#                                        fetch every branch and tag of its origin (and each
#                                        <ref>) into a clone, with the full history, quietly
#
# Run from the repository root. The repository's language is detected from its root:
# pyproject.toml + uv.lock (Python) or package.json + pnpm-lock.yaml (TypeScript).
# Tools are pinned: Semgrep runs through uvx at an exact version; the other scanners are
# release binaries downloaded once into $SECURITY_TOOLS_DIR and verified by SHA-256 on every run.
# Needs: bash, git, curl, python3 (3.11 or later), uv; nothing else, and no account or token.
set -euo pipefail

SEMGREP_VERSION=1.187.0
OSV_VERSION=2.7.1
GITLEAKS_VERSION=8.30.1
SYFT_VERSION=1.57.2

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=$(cd "$here/.." && pwd)
accepted_file="$here/accepted-findings.txt"
tools_dir=${SECURITY_TOOLS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/security-tools}
all_controls=(accepted sast deps secrets sbom forbidden-terms)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

die() { echo "$*" >&2; exit 1; }
# -I: the helper runs isolated from the environment and from the directory it runs in.
findings() { python3 -I "$here/findings.py" "$@"; }

language() {
  if [[ -f "$root/pyproject.toml" && -f "$root/uv.lock" ]]; then echo python
  elif [[ -f "$root/package.json" && -f "$root/pnpm-lock.yaml" ]]; then echo typescript
  else die "cannot tell the language: expected pyproject.toml + uv.lock or package.json + pnpm-lock.yaml at $root"
  fi
}

lockfile() {
  case $(language) in
    python) echo "$root/uv.lock" ;;
    typescript) echo "$root/pnpm-lock.yaml" ;;
  esac
}

platform() {
  local os arch
  case $(uname -s) in
    Linux) os=linux ;;
    Darwin) os=darwin ;;
    *) die "unsupported operating system: $(uname -s)" ;;
  esac
  case $(uname -m) in
    x86_64 | amd64) arch=amd64 ;;
    aarch64 | arm64) arch=arm64 ;;
    *) die "unsupported architecture: $(uname -m)" ;;
  esac
  echo "${os}_$arch"
}

# The SHA-256 of each pinned release asset, from the checksum file of its release.
sha256_of() {
  case $1 in
    "osv-scanner_${OSV_VERSION}_linux_amd64") echo fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8 ;;
    "osv-scanner_${OSV_VERSION}_linux_arm64") echo 983d22fbad9724514e3fcc6acc83b5fa64c5ffa6b0d9f510028f22c1b223ff81 ;;
    "osv-scanner_${OSV_VERSION}_darwin_amd64") echo b8420d5485ba792626315f1bf9a5a2046e971d38eea75bf9090c38852dbc3b1b ;;
    "osv-scanner_${OSV_VERSION}_darwin_arm64") echo b22c02877a811c8f78956e8643efa554932b7378f590d13f8e97d4e9448a29f3 ;;
    "gitleaks_${GITLEAKS_VERSION}_linux_amd64") echo 551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
    "gitleaks_${GITLEAKS_VERSION}_linux_arm64") echo e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080 ;;
    "gitleaks_${GITLEAKS_VERSION}_darwin_amd64") echo dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709 ;;
    "gitleaks_${GITLEAKS_VERSION}_darwin_arm64") echo b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5 ;;
    "syft_${SYFT_VERSION}_linux_amd64") echo ad92bd3ec1b94a3df01d4d0aec199afa9c42b72e86da436ff5f837914d32706b ;;
    "syft_${SYFT_VERSION}_linux_arm64") echo 8efe605309c98798e1ee0cffdcf8c05ca26819b4cd44c0b03650f1e963e9bdb6 ;;
    "syft_${SYFT_VERSION}_darwin_amd64") echo 73c6100bc43fbcc1c99aed3428d859c6289c4076be7e296dde7e427324c15908 ;;
    "syft_${SYFT_VERSION}_darwin_arm64") echo 38afbcc03a9d9afac2d7572432fd2c435e051e03930582ea90f4710ffb515224 ;;
    *) die "no pinned checksum for $1" ;;
  esac
}

verify_sha256() {
  local file=$1 want=$2 got
  if command -v sha256sum >/dev/null; then got=$(sha256sum "$file" | cut -d' ' -f1)
  else got=$(shasum -a 256 "$file" | cut -d' ' -f1)
  fi
  [[ $got == "$want" ]] || die "checksum mismatch for $file: expected $want, got $got"
}

# fetch_tool <name> <version> <url> <member-in-archive or empty for a bare binary>; prints the binary path.
fetch_tool() {
  local name=$1 version=$2 url=$3 member=$4 plat key dir asset want
  plat=$(platform)
  key="${name}_${version}_$plat"
  want=$(sha256_of "$key")
  dir="$tools_dir/$key"
  asset="$dir/asset"
  if [[ ! -f $asset ]]; then
    mkdir -p "$dir"
    echo "downloading $name $version ($plat)" >&2
    curl -sSfL --retry 3 -o "$asset.part" "$url"
    mv "$asset.part" "$asset"
  fi
  verify_sha256 "$asset" "$want"
  if [[ -z $member ]]; then
    chmod +x "$asset"
    echo "$asset"
  else
    tar -xzf "$asset" -C "$dir" "$member"
    echo "$dir/$member"
  fi
}

osv_scanner() {
  local plat
  plat=$(platform)
  fetch_tool osv-scanner "$OSV_VERSION" \
    "https://github.com/google/osv-scanner/releases/download/v$OSV_VERSION/osv-scanner_$plat" ""
}

gitleaks() {
  local plat
  plat=$(platform)
  plat=${plat/amd64/x64}
  fetch_tool gitleaks "$GITLEAKS_VERSION" \
    "https://github.com/gitleaks/gitleaks/releases/download/v$GITLEAKS_VERSION/gitleaks_${GITLEAKS_VERSION}_$plat.tar.gz" gitleaks
}

syft() {
  fetch_tool syft "$SYFT_VERSION" \
    "https://github.com/anchore/syft/releases/download/v$SYFT_VERSION/syft_${SYFT_VERSION}_$(platform).tar.gz" syft
}

check_accepted() { findings accepted "$accepted_file"; }

check_sast() {
  local report=$work/sast.json configs=() status=0
  case $(language) in
    python) configs=(--config p/python) ;;
    typescript) configs=(--config p/typescript --config p/javascript) ;;
  esac
  # Semgrep scans the files git tracks; rule packs come from the public registry, no login.
  (cd "$root" && uvx --from "semgrep==$SEMGREP_VERSION" semgrep scan "${configs[@]}" \
    --metrics off --disable-version-check --quiet --json --output "$report") || status=$?
  # 0: the scan completed (findings are in the report), 1: completed with findings; any
  # other status is an error of the scan, whatever the report holds.
  if [[ $status -gt 1 ]]; then
    echo "sast: FAIL (semgrep exited with $status: the scan did not complete)"
    return 1
  fi
  findings sast "$accepted_file" "$report"
}

check_deps() {
  local report=$work/deps.json bin status=0
  bin=$(osv_scanner)
  (cd "$root" && "$bin" scan source --lockfile "$(lockfile)" --format json --output-file "$report") >/dev/null 2>&1 || status=$?
  # 0: nothing found, 1: vulnerabilities found (judged below); anything else is an error.
  if [[ $status -gt 1 ]]; then
    echo "deps: FAIL (osv-scanner exited with $status)"
    "$bin" scan source --lockfile "$(lockfile)" --format table 2>&1 | tail -20 || true
    return 1
  fi
  findings deps "$accepted_file" "$report"
}

check_secrets() {
  local report=$work/secrets.json bin
  bin=$(gitleaks)
  # Every commit reachable from any ref, so a secret removed later is still found.
  local status=0
  # --exit-code 0: findings are judged below, so any other status is an error of the scan.
  (cd "$root" && "$bin" git --log-opts="--all" --redact --no-banner --log-level error \
    --report-format json --report-path "$report" --exit-code 0 .) || status=$?
  if [[ $status -ne 0 ]]; then
    echo "secrets: FAIL (gitleaks exited with $status: the scan did not complete)"
    return 1
  fi
  findings secrets "$accepted_file" "$report"
}

check_sbom() {
  local out=${1:-$root/dist/sbom.cdx.json} bin
  bin=$(syft)
  mkdir -p "$(dirname "$out")"
  # The SBOM lists what the committed lockfile resolves to; installed trees are left out.
  local status=0
  rm -f "$out"
  (cd "$root" && "$bin" scan "file:$(lockfile)" --quiet -o "cyclonedx-json=$out") || status=$?
  if [[ $status -ne 0 ]]; then
    echo "sbom: FAIL (syft exited with $status)"
    return 1
  fi
  findings sbom "$accepted_file" "$out"
}

# The repository searched is data only: its files are read, nothing of it is run. Its own
# acceptances are read from it, as data, so that an acceptance is reviewed with the change.
check_forbidden_terms() {
  local repo=${1:-$root}
  [[ -e $repo/.git ]] || die "forbidden-terms: FAIL (the repository to search is not a git clone)"
  repo=$(cd "$repo" && pwd)
  (cd "$repo" && findings forbidden-terms "$repo/security/accepted-findings.txt")
}

# A fetch prints the names of the refs it updates, and a name may be what a term matches:
# its output is withheld, in success and in failure. GIT_FETCH_TOKEN, if set, authenticates
# the fetch without writing the token into the clone.
fetch_refs() {
  local repo=${1:?usage: security/check.sh fetch-refs <repository> [<ref>...]} status=0 i=0 ref
  shift
  local specs=('+refs/heads/*:refs/remotes/origin/*' '+refs/tags/*:refs/tags/*') auth=() deepen=()
  for ref in "$@"; do
    specs+=("+$ref:refs/candidate/$i")
    i=$((i + 1))
  done
  if [[ -n ${GIT_FETCH_TOKEN:-} ]]; then
    auth=(-c "http.extraheader=AUTHORIZATION: basic $(printf 'x-access-token:%s' "$GIT_FETCH_TOKEN" | base64 | tr -d '\n')")
  fi
  if [[ $(git -C "$repo" rev-parse --is-shallow-repository 2>/dev/null) == true ]]; then deepen=(--unshallow); fi
  git "${auth[@]}" -C "$repo" fetch --quiet --no-progress --prune --no-tags "${deepen[@]}" origin "${specs[@]}" \
    >/dev/null 2>&1 || status=$?
  if [[ $status -ne 0 ]]; then
    echo "fetch-refs: FAIL (git fetch exited with $status; its output is withheld, since it may name refs)"
    return 1
  fi
  echo "fetch-refs: OK ($(git -C "$repo" for-each-ref | wc -l | tr -d ' ') refs)"
}

run_check() {
  case $1 in
    accepted) check_accepted ;;
    sast) check_sast ;;
    deps) check_deps ;;
    secrets) check_secrets ;;
    sbom) shift; check_sbom "$@" ;;
    forbidden-terms) shift; check_forbidden_terms "$@" ;;
    fetch-refs) shift; fetch_refs "$@" ;;
    *) die "unknown control '$1'; one of: ${all_controls[*]}" ;;
  esac
}

if [[ $# -gt 0 ]]; then
  run_check "$@"
  exit
fi

failed=()
for control in "${all_controls[@]}"; do
  run_check "$control" || failed+=("$control")
done
if [[ ${#failed[@]} -gt 0 ]]; then
  echo "security: FAIL (${failed[*]})"
  exit 1
fi
echo "security: OK"
