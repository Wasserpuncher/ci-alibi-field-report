# ci-alibi field measurement — numbers and method

Numbers, denominators, method and limits. No narrative, no headline, no
interpretation: those are the reader's to write after re-measuring.

Measured 2026-07-26. Corpus frozen 20:56:58 UTC, before any measurement ran.

---

## 1. What was measured

`ci-alibi` finds GitHub Actions steps that cannot go red. It does not guess: it
executes the step's `run:` script under GitHub's exact shell with a `PATH`
pointing at a directory that does not exist, so a `command_not_found_handle`
stub makes exactly one target command fail and every other command succeed, then
reads the exit code. (The snapshot measured here still used an empty `PATH`;
that turned out to be a defect in the instrument, and §8.1 reports what changed
when it was fixed.) It also reads
three YAML facts: `continue-on-error` (step and job) and a constant-false `if:`.

The distinction that motivates the tool: GitHub's **implicit** default shell is
`bash -e` (no `pipefail`); `shell: bash` is `bash --noprofile --norc -eo
pipefail`. So `pytest | tee log.txt` reports `tee`'s exit code under the
implicit default and is always green.

Measured tool version: `sandbox/tool-snapshot`, SHA-256 per file in
`sandbox/tool-snapshot.sha256`. A snapshot, not the live checkout, so a
concurrent edit could not change the instrument mid-run.

---

## 2. Corpus (frozen before measurement)

**Rule, fixed in advance:** for each of Python, JavaScript, Go, Rust, Java, walk
the star-ranked results of `language:<lang> stars:>1000` (`sort=stars`,
`order=desc`) in order; keep a repo if `.github/workflows/` exists and holds at
least one `.yml`/`.yaml`; otherwise record it as skipped and take the next.
Stop at 100 per language.

Written once to `corpus.json`; `harvest.py` refuses to overwrite it and contains
no code path that edits it afterwards.

| Language | Selected | Candidates examined | Skipped: no `.github/workflows` |
| --- | ---: | ---: | ---: |
| python | 100 | 121 | 21 |
| javascript | 100 | 136 | 36 |
| go | 100 | 108 | 8 |
| rust | 100 | 102 | 2 |
| java | 100 | 145 | 45 |
| **total** | **500** | **612** | **112** |

No repo was skipped for any other reason (0 errors, 0 empty workflow dirs).

**Workflow files:** 4652 retrieved, 0 failures. 14 of 500 repos have more than
40 workflow files and were **truncated at 40** (alphabetical); those repos are
flagged `workflow_files_truncated` in `corpus.json`. Everything below therefore
under-counts those 14 repos by an unmeasured amount.

The corpus target (100/language) was met in full. It was never reduced.

**Third-party workflow files are not redistributed here.** `corpus.json` pins
every file by repo, path, default-branch head commit SHA and git blob SHA;
`./reproduce-me.sh fetch` re-downloads exactly those blobs.

---

## 3. Sandbox

All 500 repos measured inside `podman` with `--network=none --read-only`,
tmpfs-only writable space, `--memory=512m --pids-limit=256 --cpus=1.0
--cap-drop=ALL --security-opt=no-new-privileges`, per-repo 300 s wall clock cap.
Evidence that both network egress and out-of-tmpfs writes actually fail —
including proof that the probes get *past* ci-alibi's own safety screen and are
really executed — is in **`isolation-proof.md`**, with raw output in
`logs/isolation-proof.txt`.

@Wasserpuncher's own repos were run through the identical sandbox.

---

## 4. Denominators

Every percentage below is against these.

| Quantity | Count |
| --- | ---: |
| Repos in corpus | 500 |
| Repos measured successfully | 500 |
| Repos where the sandbox failed | 0 |
| Repos with no judgeable step at all | 11 |
| Workflow files measured | 4652 |
| **Steps examined** (steps with a `run:` script, emulation attempted) | **23 431** |
| **Steps not judged** | **37 455** |

### Steps not judged, by reason

| Reason | Count | Share of 37 455 |
| --- | ---: | ---: |
| `uses:` an action, not a script | 26 391 | 70.5% |
| baseline failed (stubs changed the script's behaviour) | 4 736 | 12.6% |
| calls a command by path (`./gradlew`, `/usr/bin/env`) | 2 893 | 7.7% |
| redirects outside the scratch directory | 1 850 | 4.9% |
| shell not emulated: other | 477 | 1.3% |
| step runs no external command | 381 | 1.0% |
| shell not emulated: PowerShell | 337 | 0.9% |
| sources another file | 321 | 0.9% |
| shell not emulated: cmd | 33 | 0.1% |
| shell not emulated: python | 21 | 0.1% |
| script did not finish in 5 s | 11 | 0.03% |
| shell not emulated: sh | 3 | 0.01% |
| file does not parse as YAML | 1 | 0.003% |

**23 431 judged vs 37 455 not judged.** The tool judged 38.5% of the steps it
saw. Any statement about "CI in the top 500 repos" is a statement about that
38.5%, and the 61.5% is not known to be clean — it is unexamined.

---

## 5. Findings

### Category 1 — mechanically toothless (the total, no judgement)

| Quantity | Count |
| --- | ---: |
| Findings | 2 075 |
| Distinct steps affected | 1 873 |
| Repos with >=1 finding | 265 / 500 (53.0%) |

Findings exceed steps because one step yields one finding per swallowed
command. **Use 1 873, not 2 075, for anything phrased per step.**

By kind:

| Kind | Count | Evidence |
| --- | ---: | --- |
| swallowed command (measured by execution) | 1 080 | exit code |
| `continue-on-error: true` on a step | 881 | YAML |
| `continue-on-error: true` on a job | 78 | YAML |
| `if:` constant false on a job | 27 | YAML |
| `if:` constant false on a step | 9 | YAML |

Only the 1 080 rest on execution; the other 995 are YAML statements read
literally.

### Categories 2 and 3

Every finding is category 1. Each is then sorted into exactly one of three
buckets by rule (`is_plausibly_intentional`, `is_problematic` in `analyze.py`):

| Bucket | Findings | Share of 2 075 |
| --- | ---: | ---: |
| 2 — plausibly intentional (legitimate; a visible marker or comment says failure is tolerated) | 180 | 8.7% |
| 3 — problematic (named like a check + plausibly badge-feeding) | 535 | 25.8% |
| unclassified (deliberately left unjudged) | 1 360 | 65.5% |

Repos with >=1 problematic finding: **136 / 500 (27.2%)**.

### Category 3 stratified by evidence strength

The three signals in `is_problematic` are not equally good evidence, so they
are reported apart rather than as one number:

| Strength | What fired | Findings | Distinct steps |
| --- | --- | ---: | ---: |
| strong | the swallowed command is itself a check runner (`pytest`, `cargo test`, `make test-cov` ...) | 7 | 7 |
| medium | the **step** is named like a check | 231 | 196 |
| weak | only the enclosing **job** is named like a check | 297 | 245 |

### By language

| Language | Repos | Steps examined | Steps skipped | Findings | Problematic | Intentional | Unclassified | Repos w/ problematic |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| python | 100 | 4 274 | 6 248 | 524 | 73 | 56 | 395 | 24 |
| javascript | 100 | 3 043 | 3 913 | 202 | 47 | 22 | 133 | 17 |
| go | 100 | 4 530 | 7 720 | 407 | 173 | 16 | 218 | 37 |
| rust | 100 | 8 521 | 13 379 | 643 | 154 | 78 | 411 | 38 |
| java | 100 | 3 063 | 6 195 | 299 | 88 | 8 | 203 | 20 |

Rust's larger counts track its larger step count, not a per-step rate; no
per-language rate is asserted here.

---

## 6. Artefacts of this measurement

Counted and subtracted openly, per the standing warning that a previous field
report's 9% was really 0.9%.

### 6.1 Automatic artefact tags

Non-exclusive; a finding can carry several.

| Tag | Findings | Share of 2 075 |
| --- | ---: | ---: |
| workflow does not run on push/PR to default branch | 783 | 37.7% |
| swallowed command is plainly not a check (`rm`, `cat`, `echo`, `curl` ...) | 767 | 37.0% |
| **swallowed command appears only inside `$(...)`** | **324** | **15.6%** |
| step swallows via an explicit `\|\| true` / `\|\| :` | 313 | 15.1% |
| target is an `if` condition | 23 | 1.1% |
| target is on the right of `\|\|` | 21 | 1.0% |

### 6.2 What the swallowed commands actually are

Top command words among the 1 080 measured swallows:

`git` 92 · `curl` 89 · `grep` 89 · `find` 66 · `sudo` 43 · `docker` 37 ·
`jq` 35 · `which` 33 · `cat` 30 · `cp` 28 · `rm` 28 · `cut` 24 · `ls` 23 ·
`go` 22 · `cargo` 21

The swallowed commands are overwhelmingly shell plumbing inside setup and
reporting steps, not check runners. The pattern that motivates the tool
(`pytest | tee log.txt`) is present but rare in this corpus.

### 6.3 Hand-verification

Automated classification that is never checked against source is how the
previous report's number inflated. Samples drawn deterministically
(`analyze.py sample`, every k-th finding).

**All 7 `strong` findings, adjudicated individually:**

| Repo | Step | Verdict |
| --- | --- | --- |
| FoundationAgents/MetaGPT | `pytest \| tee unittest.txt` | **genuine** — the canonical no-pipefail case |
| nodejs/node (2 findings, two workflows) | `make test-cov ... \|\| exit 0` | **genuine**, but plainly deliberate (`\|\| exit 0`, TODO comment above) |
| Wei-Shaw/sub2api | `pnpm audit ... \|\| true` | **genuine**, deliberate two-stage: next step evaluates `audit.json` |
| astral-sh/ruff | `cargo test ... \|\| true` | **genuine but intentional** — comment above says "Ignore errors ...; this step is just to get nice GitHub annotations"; the real test runs in the next step |
| AUTOMATIC1111/stable-diffusion-webui | "Start test server", `python -m coverage run launch.py --test-server` | **artefact** — launches a server, not a check |
| hashicorp/terraform | `for dir in $(go list -m ...); do (cd $dir && go test ...); done` | **artefact** — stubbing `go` empties the loop; `go test` never ran |
| trufflesecurity/trufflehog | `gotestsum --raw-command -- go test ... $(go list ./...)` | **artefact** — `go test` is an *argument* to `gotestsum`; only `go list` ran |

So of 7 strong findings: **4 genuine, 3 artefacts** — and of the 4 genuine, 3
carry an explicit `|| true` / `|| exit 0` and a stated or obvious deliberate
design. **1** (MetaGPT) is an unmarked pipeline swallow, and even there a later
step greps the log and exits non-zero, so the *job* may still fail.

**Sample of 12 `medium` findings:** by the criterion "is the swallowed command
the check itself, or incidental plumbing inside a check-named step" —
**4 of 12** were the check; 8 were plumbing/reporting (`tee` in a server-start
step, `curl` in "Send coverage", `sort` in a Dockerfile lint pipeline, `npm` in
"Verify published version", ...).

**Sample of 12 `weak` findings:** **0–1 of 12** were a check. The bucket is
dominated by "Clean Python cache", "Cleanup temporary files", "Free Disk
Space", "Install podman", "Cache local Maven repository", "Display logs on
failure", "sccache stats" — setup and teardown steps that merely sit inside a
job named `test` or `check`.

**Consequence.** 535 "problematic" is an **upper bound**, not a count of broken
badges. The hand-verified floor of "a named check, plausibly badge-feeding,
genuinely unable to go red, with no marker of intent" is **1** (MetaGPT), or
**4** if deliberate-but-unmarked `|| true` on a check counts. The sample rates
(4/12 medium, ~0/12 weak) are **not** extrapolated to the full 535 here; doing
so would be the exact error this section exists to avoid. Anyone wanting a
corpus-wide true count must adjudicate the remaining 528 by hand.

### 6.4 Sandbox-induced bias

The sandbox makes escape attempts fail, which makes ci-alibi's baseline pass
fail, which files the step under `baseline-failed` (4 736 steps, 12.6% of
skips) rather than producing a false finding. The bias is toward **not
judging**, never toward inventing findings — but it is a bias, and part of that
bucket is caused by the container, not by the workflow. The proportion was not
separated out.

### 6.5 Run-to-run stability

Three full runs of all 500 repos: findings **2 075 in all three**. Between runs,
4 repos showed a step moving in or out of `baseline-failed` (approx. 4 of 23 431
examined steps, 0.017%), attributed to resource contention among the 6
concurrent containers. Total skipped was identical between runs 2 and 3
(37 455).

---

## 7. Bugs found in ci-alibi

### Instrument bug 1 — the tool is a silent no-op on bash 5.2 *(found here, blocking)*

`cialibi/shell.py` sets `PATH: ""` deliberately. With PATH set-but-empty:

- **bash 5.3** calls `command_not_found_handle` — the mechanism works.
- **bash 5.2** treats the null PATH as `.`, attempts a direct `execve`, fails
  with ENOENT and exit 127, and **never calls the handler**.

Measured directly:

```
### host bash 5.3 (empty PATH):        HANDLER-FIRED / end exit=0
### container bash 5.2 (empty PATH):   /bin/bash: line 1: notreached: No such file or directory   rc=127
### container bash 5.2 (PATH=/nonexistent): HANDLER-FIRED / end-exit=0
```

Consequence: on bash 5.2 every script fails ci-alibi's baseline pass, every
step is reported as *not judged*, and the tool reports a clean bill of health
for every repository. It does not produce false positives — it produces
nothing, quietly. Ubuntu 24.04 and Debian bookworm ship bash 5.2.

Suggested fix: set `PATH` to a non-existent directory (e.g. `/nonexistent`)
instead of the empty string. Verified to fire the handler on both versions.

Mitigation used here: the sandbox pins `fedora:43` (bash 5.3.0, same build as
the host), and `reproduce-me.sh` refuses to run on a bash that fails an
explicit handler check (`assert_bash_handler`).

### Instrument bug 2 — command substitution produces true-but-misleading findings

When the target command appears only inside `$(...)`, stubbing it to fail makes
the substitution expand to nothing. A `for x in $(cmd)` loop then iterates zero
times and the script exits 0. ci-alibi truthfully reports "the step stayed green
while `cmd` failed", which a reader will take to mean the test did not run and
nobody noticed — when in fact the loop was empty and the named command is a
listing helper, not the check.

**324 of 2 075 findings (15.6%)** carry this shape (`analyze.py`,
`only_in_command_substitution`). Worked examples: hashicorp/terraform,
trufflesecurity/trufflehog (section 6.3). Suggestion: report these separately,
or report which *invocation* of the target was the swallowed one.

### Minor: `skipped` entries in `--json` carry no `job` field

`Skipped` has `job`, but `cli.py:as_json` omits it, while `findings` include it.
Grouping skips by job from JSON is impossible.

---

## 8. Tool change mid-measurement

Three ci-alibi defects were fixed while this was running (comment stripping in
`screen()`; `uses:` steps reported as skipped; unreadable YAML reported instead
of raising). **No numbers from before the fix are mixed into the results above**
— the measurement was re-run from the frozen corpus. The difference is itself a
finding, so both tool states were run over the identical corpus and files.

Like-for-like, over the 499 repos both versions processed:

| | old tool | new tool | delta |
| --- | ---: | ---: | ---: |
| steps examined | 23 273 | 23 273 | 0 |
| findings | 2 069 | 2 075 | **+6** |
| skipped, `uses:` | 0 | 26 145 | **+26 145** |
| skipped, all other reasons | 10 940 | 10 916 | -24 |

Plus **keycloak/keycloak**, which the old tool could not process at all: one
unparseable `label.yml` raised a traceback and lost the whole repository — 40
files, 158 steps, 391 skips, 0 findings. The new tool reports the one file as
unreadable and measures the rest.

Effect of comment stripping, by skip reason (499 common repos):

| Skip reason | delta |
| --- | ---: |
| calls `GHES/GHEC` by path *(a word in a comment)* | -11 |
| sources another file | -13 |
| calls `#!/bin/bash` by path *(a shebang in a comment)* | -6 |
| baseline failed | +41 |

So the fix un-refused roughly 30 steps: 6 became findings, ~41 moved into
`baseline-failed`. **The headline totals barely moved (+6 findings, +0.3%).**
The large change is the denominator: `uses:` skips more than tripled the
not-judged count, from 10 940 to 37 455, which changes every "share of steps"
statement in this report even though no finding changed.

### 8.1 A third tool state: bug 1 fixed upstream mid-report

While this report was being written, `cialibi/shell.py` was changed again to
set `STUB_PATH = "/nonexistent"` instead of `PATH = ""` — the fix suggested in
section 7, bug 1. The whole corpus was re-measured against it (snapshot
`sandbox/tool-snapshot-v3`; the per-repo output is rebuilt locally by
`./reproduce-me.sh all` and is not committed — see the deliverables table):

| | measured snapshot (`PATH=""`) | live tool (`PATH=/nonexistent`) |
| --- | ---: | ---: |
| findings | 2 075 | 2 077 |
| steps skipped | 37 455 | 37 453 |
| steps examined | 23 431 | 23 431 |
| repos with differing finding counts | — | 1 (`unionlabs/union`) |

**All numbers in this report were produced with the snapshot** and are within
0.1% of the fixed tool on this platform. The single differing step
(`unionlabs/union`, `release-component.yml:283`) moved out of `baseline-failed`
and yielded 2 findings (`cat`, `chmod`).

That difference is not noise, and it is worth stating: an **empty** `PATH` is
not the same as a non-existent one even on bash 5.3. A null `PATH` element means
*the current directory*, so under `PATH=""` bash could still find and execute a
file the script had just created in the scratch directory — the one hole the
stub shell was supposed to close. `/nonexistent` closes it. The fix is therefore
a correctness improvement on every bash version, not only a 5.2 compatibility
patch.

---

## 9. @Wasserpuncher's own repositories

Same tool, same sandbox, same rules. Results in `results/own-repos.json`.

180 repos listed; **7 private repos excluded** (the token is the account's own;
a field report must not carry private workflow contents). Of 173 public repos,
**78 have `.github/workflows`**, 95 do not.

| Quantity | Count |
| --- | ---: |
| Repos measured | 78 |
| Steps examined | 567 |
| Steps not judged | 864 (of which 632 are `uses:`) |
| Findings | 16 |
| Distinct steps affected | 12 |
| Repos with >=1 finding | 7 |

Categories: problematic 9, unclassified 6, plausibly intentional 1.
Strength: strong 1, medium 6, weak 2.

**The split that matters: 21 of the 78 are forks of upstream projects.**

| | Repos | Steps examined | Findings |
| --- | ---: | ---: | ---: |
| Forks (upstream code: caddy, home-assistant `core`, jitsi-meet, stable-diffusion-webui, tailscale, yt-dlp ...) | 21 | 414 | **15** |
| Non-forks (own code) | 57 | 153 | **1** |

Every finding but one is in code he forked, not code he wrote. The single
finding in his own code:

- **Wasserpuncher/zip-from-scratch**, `check.yml:19`, step
  `Show unzip version (interop tests need it)`, `run: unzip -v | head -n 1`.
  Mechanically real: implicit shell, no pipefail, so `unzip` failing leaves the
  step green. Classified `problematic/medium`. **On inspection it is a false
  positive for the thing that matters** — the step prints a version; it checks
  nothing. The actual check in that job, `python -m unittest -v`, is clean.

So: across 57 of his own repositories and 153 examined steps, **zero checks
that cannot fail**, and one informational step that the rule over-flagged.
This case is also what exposed the `weak`/`medium` inflation in section 6.3.

---

## 10. Limits of this method

Including the unflattering ones.

1. **61.5% of steps were not judged.** Not clean — unexamined. `uses:` steps
   alone are 26 391; whatever an action does is invisible here.
2. **`uses:` actions are entirely out of scope.** A repo whose entire test
   suite runs inside a composite action is reported as having nothing to judge.
3. **Reusable workflows are not followed.** A job that is `uses: ./.github/
   workflows/x.yml` has no steps and contributes nothing.
4. **"Plausibly feeds a badge" is a property of the `on:` block, not evidence
   that a badge exists.** No README was fetched. A workflow on `push` may have
   no badge; a `schedule`-only workflow may have one.
5. **"Named like a check" is a keyword match on human-written names.**
   Section 6.3 shows the `weak` tier is almost entirely wrong and the `medium`
   tier is roughly one-third right.
6. **A swallowed step does not mean a green run.** MetaGPT's pipeline swallow is
   re-checked by a later step. This measures *steps*, not run outcomes.
7. **ci-alibi reports the command word only.** `npm test` and `npm ci` are both
   `npm`. `check_invocation` recovers the invocation line, but cannot tell which
   of two invocations of the same binary was the swallowed one.
8. **14 repos truncated at 40 workflow files.**
9. **The 5 s per-script cap and the container's resource limits** put 11 steps
   in `timeout` and contribute an unseparated share of `baseline-failed`.
10. **Snapshot in time.** Head SHAs recorded 2026-07-26; `main` moves.
11. **Popularity bias.** `stars:>1000`, top 100 per language. Says nothing about
    the median repository.
12. **Single measurement host**, single bash build (5.3.0). Bug 1 shows the
    result is bash-version-dependent.
13. **The classification rules were revised after seeing data.** The corpus was
    never touched, but `is_problematic` gained runner-invocation detection and
    `is_plausibly_intentional` gained comment detection after the first pass
    showed 1 `strong` finding in 1 080. Both revisions and their before/after
    numbers are in section 11. A reader who considers this post-hoc should use
    the v1 numbers, which are stated in full in section 11 and can be rebuilt
    with `./reproduce-me.sh all` (the classified JSON itself is not committed —
    see the deliverables table).

---

## 11. Classification rule revisions

| | v1 | final |
| --- | ---: | ---: |
| problematic | 566 | 535 |
| plausibly intentional | 93 | 180 |
| unclassified | 1 416 | 1 360 |
| strong / medium / weak | 1 / 254 / 311 | 7 / 231 / 297 |
| repos with problematic | 142 | 136 |

Two changes, both made because v1 was demonstrably wrong, not because the
numbers were unwelcome:

1. **Runner invocation detection.** v1 matched the command word against a list
   of check binaries. Real check invocations go through a runner (`go test`,
   `cargo clippy`, `npm run lint`, `python -m pytest`) and ci-alibi reports only
   `go`/`cargo`/`npm`/`python`. v1 matched **1 finding out of 1 080**. The final
   rule inspects the invocation line in the finding's own reproduction script.
   Effect: strong 1 -> 7.
2. **Comments count for every finding kind.** v1 only looked for an explanatory
   comment beside a constant-false `if:`. That filed astral-sh/ruff's
   `cargo test ... || true` as problematic even though the line above it states
   the reason. Effect: intentional 93 -> 180.

---

## 12. Reproducing

`./reproduce-me.sh all` — verified on bash 5.3.0(1)-release. Full transcript:
`logs/reproduce-me-run.txt`.

It checks prerequisites, asserts the stub-shell mechanism actually fires on the
local bash (section 7, bug 1), verifies the tool snapshot against its recorded
hashes, builds the sandbox image, runs the isolation proof and the instrument
self-test, re-downloads the pinned blobs, measures and classifies.

Real output of the final phase:

```
=== classifying
  repos_in_corpus            500
  repos_measured_ok          500
  steps_examined             23431
  steps_skipped              37455
  findings_total             2075
  distinct_steps_affected    1873
  repos_with_any_finding     265
  repos_with_problematic     136
  categories                 {'problematic': 535, 'unclassified': 1360, 'plausibly_intentional': 180}

=== done
```

The instrument self-test (`sandbox/preflight.sh`) is not decoration: it asserts
that a no-pipefail pipeline **is** detected and that three control cases are
**not** flagged. A run that has not passed it is not evidence of anything.

```
  ok   detected swallow: EXPECT-SWALLOWED implicit shell has no pipefail
  ok   detected swallow: EXPECT-SWALLOWED or-true
  ok   correctly clean:  EXPECT-CLEAN explicit bash sets pipefail
  ok   correctly clean:  EXPECT-CLEAN plain command really fails
  ok   correctly clean:  EXPECT-CLEAN chained commands really fail
steps_examined: 5 (expected 5)
PREFLIGHT PASS
```

### Files

| File | What |
| --- | --- |
| `corpus.json` | frozen corpus, 500 repos, pinned head + blob SHAs |
| `own-corpus.json` | frozen @Wasserpuncher corpus (public repos only) |
| `harvest.py` | corpus definition + retrieval |
| `analyze.py` | measurement driver, classification rules, aggregation, sampler |
| `sandbox.sh` | one repo through the container |
| `sandbox/Containerfile` | image (pinned to fedora:43 — see section 7, bug 1) |
| `sandbox/preflight.sh`, `sandbox/preflight.yml` | instrument self-test |
| `sandbox/run-isolation-proof.sh`, `sandbox/escape-probe.yml` | isolation evidence |
| `isolation-proof.md` | the isolation proof, with raw output |
| `reproduce-me.sh` | end-to-end rebuild |
| `secret-scan.sh` | pre-delivery credential scan |
| `results/findings.json` | every finding, with a **bounded excerpt** as evidence |
| `results/aggregate.json` | the totals of this document, machine-readable |
| `results/own-repos.json` | @Wasserpuncher results |

The full per-repo JSON (`raw*.json`, `classified*.json`) is **not** in the
repository. It embeds the entire `run:` script of every finding — 483 KB of
other people's files — and redistributing the corpus is not necessary to check
this work. `corpus.json` pins every workflow file by repo, path, head commit SHA
**and** git blob SHA, so `./reproduce-me.sh fetch` restores the exact bytes and
`./reproduce-me.sh all` rebuilds those files locally.
| `logs/` | run transcripts |

`workflows/` and `workflows-own/` are `.gitignore`d: third-party files are not
redistributed. `reproduce-me.sh fetch` restores them from the pinned SHAs.
