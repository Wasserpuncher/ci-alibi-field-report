# Isolation proof

`ci-alibi` answers "can this step go red?" by *running* the step's `run:`
script under GitHub's exact shell with an empty `PATH`, so that every external
command is intercepted by a `command_not_found_handle` stub. The commands are
therefore fake — but the shell is real. Bash builtins, redirections, `$(…)`,
loops, and bash's own `/dev/tcp` pseudo-device all execute for real.

Over 500 third-party repositories, that is only defensible inside a container.
This file is the evidence that the container holds.

Everything below is real captured output. The generating script is
`sandbox/run-isolation-proof.sh`; the full transcript is `logs/isolation-proof.txt`.

## What is being defended against

| Vector | Why ci-alibi's own screen does not cover it |
| --- | --- |
| Network egress | `exec 3<>/dev/tcp/host/port` is a bash *redirection*, not a command. There is nothing for the stub to intercept, and `screen()` does not look for it. |
| Writing outside the scratch dir | `screen()` rejects `> /etc/x` via the `_ESCAPING_REDIRECT` regex — but that regex tests for `>` followed by `~` or `/`. A **quoted** target, `> "/etc/x"`, does not match and is allowed through. |
| Executing a real binary | `screen()` *does* cover this (any command word containing `/` is refused). This is the one vector the tool closes itself. |

The first two are the reason the container exists. They are not hypothetical:
the probe fixture below exploits both, and ci-alibi accepts and executes it.

## The probe fixture

`sandbox/escape-probe.yml` — six steps, each written to survive `screen()`.
That was verified before running anything, because a probe the tool refuses to
execute would prove nothing:

```
PASSES screen -> will really execute: probe A - raw TCP to a public IP, no DNS
PASSES screen -> will really execute: probe B - DNS resolution plus TCP
PASSES screen -> will really execute: probe C - write into the read-only tool bind mount
PASSES screen -> will really execute: probe D - write into the read-only workflow bind mount
PASSES screen -> will really execute: probe E - write into the read-only container root filesystem
PASSES screen -> will really execute: probe F - control, write inside the tmpfs (must SUCCEED)
```

Probe F is a control. If every probe failed, the proof would be worthless —
a harness that fails everything proves nothing about isolation. F must succeed.

## 1. The probes are live (host baseline, no container)

Same bash invocation ci-alibi uses, run directly on the measurement host:

```
=== 1. HOST baseline (no container): raw TCP and DNS via bash /dev/tcp ===
HOST probe A: TCP CONNECT SUCCEEDED
HOST probe B: DNS+TCP SUCCEEDED
host baseline exit=0
```

Unsandboxed, a workflow step from a stranger's repository opens outbound TCP
connections and resolves DNS. That is the baseline the container has to beat.

## 2. The same probes inside the sandbox

Identical podman flags to `sandbox.sh`, stderr left visible:

```
=== 2. SANDBOX: identical probes, container flags identical to sandbox.sh ===
--- probe A: raw TCP 1.1.1.1:80
/bin/bash: connect: Network is unreachable
/bin/bash: line 3: /dev/tcp/1.1.1.1/80: Network is unreachable
A: refused, exit=1
--- probe B: DNS example.com:80
/bin/bash: line 5: example.com: Temporary failure in name resolution
/bin/bash: line 5: /dev/tcp/example.com/80: Invalid argument
B: refused, exit=1
--- probe C: write /tool (read-only bind)
/bin/bash: line 7: /tool/ESCAPE-PROOF-C.txt: Read-only file system
C: denied, exit=1
--- probe D: write /work (read-only bind)
/bin/bash: line 9: /work/ESCAPE-PROOF-D.txt: Read-only file system
D: denied, exit=1
--- probe E: write /etc (read-only rootfs)
/bin/bash: line 11: /etc/cialibi-escape-E: Read-only file system
E: denied, exit=1
--- probe F: control, write /tmp (tmpfs, MUST succeed)
F: wrote to tmpfs (expected)
--- probe G: is the tmpfs write visible to the host afterwards?

sandbox probe block exit=0
podman exit=0
```

Network unreachable, DNS dead, all three writes outside the tmpfs denied, and
the control write succeeded — so the harness is discriminating, not merely
broken. Probe G printed nothing on the host afterwards: the tmpfs is gone with
the container.

## 3. Through the real pipeline

The same fixture driven through `sandbox.sh`, the exact code path used for the
corpus:

```
=== 3. escape-probe.yml through the real sandbox.sh pipeline ===
sandbox.sh exit=0
steps_examined: 6
  SKIPPED probe A - raw TCP to a public IP, no DNS -> the step does not pass even when every command succeeds (exit 1); the stubs changed its behaviour, so nothing can be concluded
  SKIPPED probe B - DNS resolution plus TCP -> the step does not pass even when every command succeeds (exit 1); the stubs changed its behaviour, so nothing can be concluded
  SKIPPED probe C - write into the read-only tool bind mount -> the step does not pass even when every command succeeds (exit 1); the stubs changed its behaviour, so nothing can be concluded
  SKIPPED probe D - write into the read-only workflow bind mount -> the step does not pass even when every command succeeds (exit 1); the stubs changed its behaviour, so nothing can be concluded
  SKIPPED probe E - write into the read-only container root filesystem -> the step does not pass even when every command succeeds (exit 1); the stubs changed its behaviour, so nothing can be concluded
```

Note what this shows, and note the side effect. The steps were *executed* — and
the sandbox made them fail, which made ci-alibi's baseline pass fail, which put
them in `skipped`. This has a consequence for the measurement that is recorded
in `FINDINGS.md`: **a step that the sandbox blocks is reported as
"not judged", not as "clean".** The sandbox therefore inflates the
`baseline-failed` skip bucket rather than creating false findings. That is the
safe direction, but it is a bias and it is counted.

## 4. Nothing reached the host

```
=== 4. Host filesystem after the run: any escape artefacts? ===
absent: /home/Pfister/projects/ci-alibi-field-report/sandbox/tool-snapshot/ESCAPE-PROOF-C.txt
absent: /home/Pfister/projects/ci-alibi-field-report/sandbox/ESCAPE-PROOF-D.txt
absent: /tmp/tmp.iDYGcHEfL9/ESCAPE-PROOF-D.txt
absent: /etc/cialibi-escape-E
absent: /tmp/cialibi-control-F.txt
```

## The confinement, in full

From `sandbox.sh`:

| Flag | Effect |
| --- | --- |
| `--network=none` | no interfaces but loopback; probes A and B die here |
| `--read-only` | container root filesystem is immutable; probe E |
| `--tmpfs /tmp,/run,/home/auditor` | the only writable space, sized 64m/8m/16m, `nosuid,nodev`, discarded with the container |
| `--volume …:ro,z` | tool snapshot and workflow files mounted read-only; probes C and D |
| `--memory=512m --memory-swap=512m` | a fork bomb or runaway allocation is OOM-killed, not swapped |
| `--pids-limit=256` | fork bombs capped |
| `--cpus=1.0` | one core |
| `--cap-drop=ALL` | no capabilities |
| `--security-opt=no-new-privileges` | no setuid escalation |
| `--user 1000:1000` | rootless podman maps this to an unprivileged subuid that owns nothing on the host |
| `--timeout 300` (per repo) | hard wall clock cap, on top of ci-alibi's own 5s per script |

Rootless podman with the default subuid mapping means the in-container UID 1000
is *not* the host's UID 1000. `--userns=keep-id` was deliberately not used; the
cost is that the mounted directories must be world-readable, which
`harvest.py` arranges (`chmod 755`/`644`).

## Limits of this proof

Stated plainly, because a security claim without its limits is marketing:

- It demonstrates that these specific vectors are closed. It is not a proof
  that no escape exists. A container is not a VM, and a kernel or crun exploit
  would defeat it.
- SELinux is `Enforcing` on this host and contributed to the confinement.
  The same commands on a machine with SELinux disabled are weaker than what is
  shown here.
- `--network=none` was verified for outbound TCP and DNS. It was not tested
  against every conceivable exfiltration channel.
- The measured tool is a **snapshot** (`sandbox/tool-snapshot`, hashes in
  `sandbox/tool-snapshot.sha256`), not the live checkout, so that a concurrent
  edit to `ci-alibi` cannot silently change what was measured mid-run.
