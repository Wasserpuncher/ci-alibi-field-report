#!/usr/bin/env bash
# reproduce-me.sh -- rebuild this measurement from scratch.
#
# The workflow files of the 500 third-party repositories are NOT part of this
# repository; redistributing other people's files raises a licensing question
# that simply not doing it answers. What is here instead is corpus.json, which
# pins every file by repository, path, default-branch head commit SHA and git
# blob SHA. This script re-downloads exactly those blobs and re-runs the
# measurement over them.
#
#   ./reproduce-me.sh check     prerequisites and instrument self-test only
#   ./reproduce-me.sh fetch     re-download the pinned workflow files
#   ./reproduce-me.sh measure   run ci-alibi over them, in the sandbox
#   ./reproduce-me.sh all       all of the above, then classify and diff
#
# Requires: bash >= 5.3, podman, gh (authenticated, read-only), python3+pyyaml.
#
# On bash: the emulator inside ci-alibi depends on bash calling
# `command_not_found_handle` when PATH is set but empty. bash 5.2 does not do
# that, and the tool then silently reports every repository as clean. This
# script refuses to run on a bash that fails that check, rather than producing
# a confident measurement of nothing. That check is `assert_bash_handler`.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGE="${CIALIBI_IMAGE:-localhost/cialibi-sandbox:2}"
TOOL_SNAPSHOT="$ROOT/sandbox/tool-snapshot"
WORKFLOWS="$ROOT/workflows"
RESULTS="$ROOT/results"

say()  { printf '\n=== %s\n' "$*"; }
fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------------------

check_prereqs() {
  local missing=""
  local tool=""
  for tool in podman gh python3; do
    command -v "$tool" >/dev/null 2>&1 || missing="$missing $tool"
  done
  [ -z "$missing" ] || fail "missing tools:$missing"

  local major=""
  local minor=""
  major="${BASH_VERSINFO[0]}"
  minor="${BASH_VERSINFO[1]}"
  printf 'bash        %s.%s (%s)\n' "$major" "$minor" "${BASH_VERSION}"
  if [ "$major" -lt 5 ] || { [ "$major" -eq 5 ] && [ "$minor" -lt 3 ]; }; then
    printf 'WARNING: host bash is older than 5.3; see assert_bash_handler below\n'
  fi
  printf 'podman      %s\n' "$(podman --version)"
  printf 'python3     %s\n' "$(python3 --version)"
  python3 -c 'import yaml' 2>/dev/null || fail "python3 module 'yaml' is missing"
  printf 'gh          %s\n' "$(gh --version | head -1)"
}

# The single assumption the whole instrument rests on, checked out loud.
assert_bash_handler() {
  local out=""
  out="$(PATH= "$(command -v bash)" -e -c \
        'command_not_found_handle() { echo FIRED; return 0; }; definitely_not_a_command' \
        2>/dev/null || true)"
  if [ "$out" = "FIRED" ]; then
    printf 'stub-shell mechanism: OK on this bash\n'
  else
    fail "this bash does not call command_not_found_handle with an empty PATH
      (got '${out}'). ci-alibi would report every repository as clean.
      bash 5.3 or newer is required. The sandbox image pins fedora:43 for
      exactly this reason; see FINDINGS.md, 'Instrument bug 1'."
  fi
}

verify_tool_snapshot() {
  [ -f "$ROOT/sandbox/tool-snapshot.sha256" ] || fail "no tool-snapshot.sha256"
  ( cd "$TOOL_SNAPSHOT" && sha256sum -c "$ROOT/sandbox/tool-snapshot.sha256" ) \
    || fail "the measured ci-alibi snapshot does not match its recorded hashes"
}

build_image() {
  if podman image exists "$IMAGE"; then
    printf 'image %s already present\n' "$IMAGE"
  else
    podman build -t "${IMAGE#localhost/}" -f "$ROOT/sandbox/Containerfile" "$ROOT/sandbox"
  fi
}

relabel() {
  # Fedora/SELinux: the container needs to be able to read the bind mounts.
  if command -v chcon >/dev/null 2>&1 && [ "$(getenforce 2>/dev/null || echo Disabled)" != "Disabled" ]; then
    chcon -Rt container_file_t "$TOOL_SNAPSHOT" 2>/dev/null || true
    [ -d "$WORKFLOWS" ] && chcon -Rt container_file_t "$WORKFLOWS" 2>/dev/null || true
  fi
}

do_check() {
  say "prerequisites"
  check_prereqs
  say "stub-shell assumption"
  assert_bash_handler
  say "ci-alibi snapshot integrity"
  verify_tool_snapshot
  say "sandbox image"
  build_image
  relabel
  say "isolation proof"
  bash "$ROOT/sandbox/run-isolation-proof.sh"
  say "instrument self-test (must PASS or nothing below is evidence)"
  bash "$ROOT/sandbox/preflight.sh"
}

do_fetch() {
  say "re-downloading the pinned workflow files"
  [ -f "$ROOT/corpus.json" ] || fail "corpus.json is missing; it is the frozen input"
  gh auth status >/dev/null 2>&1 || fail "gh is not authenticated"
  python3 "$ROOT/harvest.py" fetch
  relabel
}

do_measure() {
  say "measuring (sandboxed)"
  [ -d "$WORKFLOWS" ] || fail "no workflows/ directory; run './reproduce-me.sh fetch' first"
  relabel
  python3 "$ROOT/analyze.py" measure \
    --corpus "$ROOT/corpus.json" --workflows "$WORKFLOWS" \
    --out "$RESULTS/raw.json" --tool "$TOOL_SNAPSHOT"
}

do_classify() {
  say "classifying"
  python3 "$ROOT/analyze.py" classify \
    --raw "$RESULTS/raw.json" --corpus "$ROOT/corpus.json" \
    --workflows "$WORKFLOWS" --out "$RESULTS/classified.json" >/dev/null
  python3 - "$RESULTS/classified.json" <<'PY'
import json, sys
a = json.load(open(sys.argv[1]))["aggregate"]
for k in ("repos_in_corpus", "repos_measured_ok", "steps_examined", "steps_skipped",
          "findings_total", "distinct_steps_affected", "repos_with_any_finding",
          "repos_with_problematic"):
    print(f"  {k:26s} {a[k]}")
print("  categories                ", a["categories"])
PY
}

main() {
  local phase="${1:-all}"
  case "$phase" in
    check)   do_check ;;
    fetch)   do_fetch ;;
    measure) do_measure ;;
    all)     do_check; do_fetch; do_measure; do_classify ;;
    *)       fail "unknown phase '$phase' (check|fetch|measure|all)" ;;
  esac
  say "done"
}

main "$@"
