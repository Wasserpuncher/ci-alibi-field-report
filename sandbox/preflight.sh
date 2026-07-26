#!/usr/bin/env bash
# Instrument self-test: prove, inside the sandbox, that ci-alibi's stub-shell
# mechanism is actually live before measuring anything with it.
#
# This exists because a broken mechanism does not announce itself. On bash 5.2
# the emulator silently classifies every step as "skipped" and the tool reports
# a clean bill of health for every repository on earth. A run that has not
# passed this check is not evidence of anything.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"

work="$(mktemp -d)"; chmod 755 "$work"
cp "$HERE/preflight.yml" "$work/"; chmod 644 "$work"/*.yml
bash "$ROOT/sandbox.sh" "$work" "$work/out.json" || { echo "PREFLIGHT FAIL: sandbox.sh errored"; exit 1; }

python3 - "$work/out.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
swallowed = {f["where"] for f in d["findings"]}
skipped   = {s["where"]: s["reason"] for s in d["skipped"]}
ok = True
for name in [s for s in (list(swallowed) + list(skipped))]:
    pass
expect_swallowed = [w for w in ["EXPECT-SWALLOWED implicit shell has no pipefail",
                                "EXPECT-SWALLOWED or-true"]]
expect_clean     = ["EXPECT-CLEAN explicit bash sets pipefail",
                    "EXPECT-CLEAN plain command really fails",
                    "EXPECT-CLEAN chained commands really fail"]
for w in expect_swallowed:
    if w in swallowed: print(f"  ok   detected swallow: {w}")
    else: ok = False; print(f"  FAIL missed swallow:  {w}  (skipped: {skipped.get(w,'-')})")
for w in expect_clean:
    if w in swallowed: ok = False; print(f"  FAIL false positive:  {w}")
    elif w in skipped: ok = False; print(f"  FAIL unexpectedly skipped: {w} -- {skipped[w]}")
    else: print(f"  ok   correctly clean:  {w}")
print("steps_examined:", d["steps_examined"], "(expected 5)")
if d["steps_examined"] != 5: ok = False; print("  FAIL steps_examined")
print("PREFLIGHT", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
PY
rc=$?
rm -rf "$work"
exit $rc
