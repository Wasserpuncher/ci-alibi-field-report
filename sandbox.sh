#!/usr/bin/env bash
# sandbox.sh -- run ci-alibi over one directory of untrusted workflow files
# inside a locked-down podman container.
#
# ci-alibi executes the `run:` scripts of third-party workflows. The commands
# themselves are stubbed (empty PATH + command_not_found_handle), but bash
# builtins, redirections and $(...) run for real. Over hundreds of foreign
# repositories that is only defensible inside a container.
#
# Usage:  sandbox.sh <workflow-dir> <output-json>
# Exit:   0 = ci-alibi produced JSON (whether or not it found anything)
#         3 = container failed / timed out; <output-json> is not written
#
# Everything the container can write to is a tmpfs. The image is mounted
# read-only, the tool and the workflows are mounted read-only, there is no
# network at all, and memory/PIDs/CPU-time are capped.

set -euo pipefail

IMAGE="${CIALIBI_IMAGE:-localhost/cialibi-sandbox:2}"
TOOL="${CIALIBI_TOOL:-/home/Pfister/projects/ci-alibi-field-report/sandbox/tool-snapshot}"
# Wall-clock cap for one repository. ci-alibi itself caps each script at 5s,
# but a repo with many steps must still not run forever.
REPO_TIMEOUT="${CIALIBI_REPO_TIMEOUT:-300}"

usage() {
  echo "usage: sandbox.sh <workflow-dir> <output-json>" >&2
  exit 2
}

[ "$#" -eq 2 ] || usage
WF_DIR="$1"
OUT_JSON="$2"

[ -d "$WF_DIR" ] || { echo "sandbox.sh: no such directory: $WF_DIR" >&2; exit 2; }
[ -d "$TOOL" ]   || { echo "sandbox.sh: no such tool dir: $TOOL"   >&2; exit 2; }

WF_ABS="$(cd "$WF_DIR" && pwd)"
TOOL_ABS="$(cd "$TOOL" && pwd)"

tmp_out="$(mktemp)"
tmp_err="$(mktemp)"
cleanup() { rm -f "$tmp_out" "$tmp_err"; }
trap cleanup EXIT

set +e
podman run --rm \
  --network=none \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
  --tmpfs /run:rw,noexec,nosuid,nodev,size=8m \
  --tmpfs /home/auditor:rw,nosuid,nodev,size=16m \
  --memory=512m \
  --memory-swap=512m \
  --pids-limit=256 \
  --cpus=1.0 \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --user 1000:1000 \
  --workdir /tool \
  --env HOME=/home/auditor \
  --env TMPDIR=/tmp \
  --env PYTHONPATH=/tool \
  --env PYTHONDONTWRITEBYTECODE=1 \
  --volume "$TOOL_ABS":/tool:ro,z \
  --volume "$WF_ABS":/work:ro,z \
  --timeout "$REPO_TIMEOUT" \
  "$IMAGE" \
  python3 -m cialibi /work --json \
  >"$tmp_out" 2>"$tmp_err"
rc=$?
set -e

# ci-alibi's exit codes: 0 = no findings, 1 = findings, 2 = nothing was found
# but at least one file would not parse (or there were no workflow files at
# all, which is written to stderr instead of stdout). All three are successful
# runs and the JSON is trustworthy. Anything else -- 124/125/137, a Python
# traceback, an OOM kill -- is the container dying, and must never be recorded
# as "this repository is clean".
if [ "$rc" -ne 0 ] && [ "$rc" -ne 1 ] && [ "$rc" -ne 2 ]; then
  echo "sandbox.sh: container exit $rc for $WF_ABS" >&2
  head -c 2000 "$tmp_err" >&2
  exit 3
fi

# "no workflow files under <path>" is reported on stderr with no JSON at all.
# That is a real, recordable outcome about the repository -- not a harness
# failure -- so it gets its own exit code instead of being lumped in with a
# dead container.
if [ ! -s "$tmp_out" ] && grep -q "no workflow files" "$tmp_err" 2>/dev/null; then
  echo "sandbox.sh: no workflow files under $WF_ABS" >&2
  exit 4
fi

if ! python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$tmp_out" 2>/dev/null; then
  echo "sandbox.sh: output was not JSON for $WF_ABS" >&2
  head -c 2000 "$tmp_err" >&2
  exit 3
fi

mkdir -p "$(dirname "$OUT_JSON")"
cp "$tmp_out" "$OUT_JSON"
exit 0
