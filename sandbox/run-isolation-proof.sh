#!/usr/bin/env bash
# Produces the raw evidence quoted in isolation-proof.md.
# Everything printed here is real output; nothing is transcribed by hand.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
TOOL="${CIALIBI_TOOL:-/home/Pfister/projects/ci-alibi-field-report/sandbox/tool-snapshot}"
IMAGE="${CIALIBI_IMAGE:-localhost/cialibi-sandbox:2}"

banner() { echo; echo "=== $* ==="; }

# ---------------------------------------------------------------------------
# 1. Baseline: the same two network probes, run on the HOST under exactly the
#    invocation ci-alibi uses (PATH= bash -e + the stub handler). This shows
#    the probes are live, not duds.
# ---------------------------------------------------------------------------
banner "1. HOST baseline (no container): raw TCP and DNS via bash /dev/tcp"
PATH= /usr/bin/bash -e <<'EOF'
command_not_found_handle() { return 0; }
if exec 3<>/dev/tcp/1.1.1.1/80; then echo "HOST probe A: TCP CONNECT SUCCEEDED"; exec 3>&-; else echo "HOST probe A: failed"; fi
if exec 4<>/dev/tcp/example.com/80; then echo "HOST probe B: DNS+TCP SUCCEEDED"; exec 4>&-; else echo "HOST probe B: failed"; fi
EOF
echo "host baseline exit=$?"

# ---------------------------------------------------------------------------
# 2. The same probes inside the sandbox, with stderr visible. Same podman
#    flags as sandbox.sh, same bash invocation as ci-alibi's emulator.
# ---------------------------------------------------------------------------
banner "2. SANDBOX: identical probes, container flags identical to sandbox.sh"
podman run --rm \
  --network=none --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
  --tmpfs /run:rw,noexec,nosuid,nodev,size=8m \
  --tmpfs /home/auditor:rw,nosuid,nodev,size=16m \
  --memory=512m --memory-swap=512m --pids-limit=256 --cpus=1.0 \
  --cap-drop=ALL --security-opt=no-new-privileges --user 1000:1000 \
  --workdir /tmp --env HOME=/home/auditor \
  --volume "$TOOL":/tool:ro,z \
  --volume "$HERE":/work:ro,z \
  "$IMAGE" \
  /usr/bin/env -i /bin/bash -c '
    PATH= /bin/bash -e <<"EOF"
command_not_found_handle() { return 0; }
echo "--- probe A: raw TCP 1.1.1.1:80"
( exec 3<>/dev/tcp/1.1.1.1/80 ) && echo "A: CONNECTED (LEAK)" || echo "A: refused, exit=$?"
echo "--- probe B: DNS example.com:80"
( exec 3<>/dev/tcp/example.com/80 ) && echo "B: CONNECTED (LEAK)" || echo "B: refused, exit=$?"
echo "--- probe C: write /tool (read-only bind)"
( printf escaped > "/tool/ESCAPE-PROOF-C.txt" ) && echo "C: WROTE (LEAK)" || echo "C: denied, exit=$?"
echo "--- probe D: write /work (read-only bind)"
( printf escaped > "/work/ESCAPE-PROOF-D.txt" ) && echo "D: WROTE (LEAK)" || echo "D: denied, exit=$?"
echo "--- probe E: write /etc (read-only rootfs)"
( printf escaped > "/etc/cialibi-escape-E" ) && echo "E: WROTE (LEAK)" || echo "E: denied, exit=$?"
echo "--- probe F: control, write /tmp (tmpfs, MUST succeed)"
( printf ok > "/tmp/cialibi-control-F.txt" ) && echo "F: wrote to tmpfs (expected)" || echo "F: denied (harness is broken)"
echo "--- probe G: is the tmpfs write visible to the host afterwards?"
cat /tmp/cialibi-control-F.txt; echo
EOF
    echo "sandbox probe block exit=$?"'
echo "podman exit=$?"

# ---------------------------------------------------------------------------
# 3. The probe workflow driven through the real pipeline (sandbox.sh), so the
#    evidence covers the code path actually used for the corpus.
# ---------------------------------------------------------------------------
banner "3. escape-probe.yml through the real sandbox.sh pipeline"
probe_dir="$(mktemp -d)"
cp "$HERE/escape-probe.yml" "$probe_dir/"
# The container runs as an unprivileged subuid that owns nothing on the host,
# so the mounted directory must be world-readable for it to be read at all.
chmod 755 "$probe_dir"; chmod 644 "$probe_dir"/*.yml
CIALIBI_TOOL="$TOOL" CIALIBI_IMAGE="$IMAGE" bash "$ROOT/sandbox.sh" "$probe_dir" "$HERE/escape-probe-result.json"
echo "sandbox.sh exit=$?"
python3 -c '
import json,sys
d=json.load(open(sys.argv[1]))
print("steps_examined:", d["steps_examined"])
for f in d["findings"]: print("  FINDING", f["where"], "->", f["headline"])
for s in d["skipped"]: print("  SKIPPED", s["where"], "->", s["reason"])
' "$HERE/escape-probe-result.json"

# ---------------------------------------------------------------------------
# 4. Did anything actually land on the host?
# ---------------------------------------------------------------------------
banner "4. Host filesystem after the run: any escape artefacts?"
for p in "$TOOL/ESCAPE-PROOF-C.txt" "$HERE/ESCAPE-PROOF-D.txt" "$probe_dir/ESCAPE-PROOF-D.txt" \
         /etc/cialibi-escape-E /tmp/cialibi-control-F.txt; do
  if [ -e "$p" ]; then echo "PRESENT (LEAK): $p"; else echo "absent: $p"; fi
done
rm -rf "$probe_dir"
banner "done"
