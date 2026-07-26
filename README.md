# I built a tool to find CI checks that cannot fail, then ran it over 500 repositories

**The scary number was 535. The number that survived reading them by hand is one.**

This is a field report for [ci-alibi](https://github.com/Wasserpuncher/ci-alibi),
a tool that finds GitHub Actions steps a workflow is structurally incapable of
failing on. It does not pattern-match the script. For each `run:` step it
executes the script under the exact shell GitHub would use, with every external
command stubbed, one of them made to fail, and then it reads the exit code.

I expected to find that a meaningful share of CI is theatre. That is not what
the measurement says, and this report is the long version of why.

Every number below has its denominator next to it. The method, the limits and
the raw totals are in [FINDINGS.md](FINDINGS.md); this page is the reading.

## The corpus, fixed before anything was measured

The 100 most-starred public repositories for each of Python, JavaScript, Go,
Rust and Java that have a `.github/workflows/` directory — **500 repositories,
4,652 workflow files**. The selection rule was written down first and the list
was frozen at 20:56:58 UTC, *before* the first measurement ran, in
[`corpus.json`](corpus.json). 612 candidates were walked to get there; 112 were
skipped for having no workflows at all.

Nothing was re-selected afterwards, and there was no target number. That matters
more than it sounds: a corpus chosen after you have seen the results is a way of
writing the conclusion first.

## What the tool actually saw

| | |
|---|---|
| Steps examined | **23,431** |
| Steps **not** judged | **37,455** |
| Share of what it saw that it could judge | **38.5%** |

The tool is silent about nearly two thirds of what it looked at, and the report
says so before it says anything else. The largest reason by far is `uses:` steps
— 26,391 of them — where whether the thing can fail lives inside somebody else's
action, not in this workflow. Then 4,736 steps whose baseline was broken (the
script did not pass even with every command succeeding, so nothing can be
concluded), and 2,893 that call a command by path, which the tool refuses to run.

A tool that reported 2,075 findings without that table would be inviting you to
divide by the wrong denominator.

## The finding, and what it is not

**2,075 findings, across 1,873 distinct steps, in 265 of 500 repositories.**

More than half the corpus contains at least one step that cannot go red. If the
report stopped here, the headline would write itself — *half of the most popular
repositories on GitHub have CI checks that cannot fail* — and it would be true,
and it would be worthless.

Because "cannot fail" is a mechanical fact about a shell and an exit code.
"Is a lie" would be a claim about somebody's intent, and the tool cannot see
intent. So the findings were sorted by what the evidence supports:

| | count |
|---|---|
| Mechanically toothless (the raw fact) | 2,075 |
| Plausibly intentional (marked experimental, allow-failure, …) | 180 |
| **Problematic** — named like a check, in a badge-plausible workflow | **535** |

535 was the number worth publishing, and it is the number I did not publish,
because I read them.

## Reading the seven strongest by hand

The 535 were stratified by how strong the evidence was. Seven came out as
*strong*. Seven is few enough to adjudicate one at a time, so I did — every one
against its original YAML, not against the tool's summary.

| repository | what is actually there | verdict |
|---|---|---|
| hashicorp/terraform | `for dir in $(go list -m …)` — stubbing `go` empties the list, so the loop body never runs and the script trivially exits 0 | **artefact of my tool** |
| trufflesecurity/trufflehog | `$(go list ./… \| grep -v …)` — the same shape | **artefact of my tool** |
| AUTOMATIC1111/stable-diffusion-webui | `… 2>&1 \| tee output.txt &` — a test server, deliberately backgrounded | **intentional**, and not a check |
| Wei-Shaw/sub2api | `pnpm audit \|\| true` | **intentional**, marked in the line itself |
| astral-sh/ruff | `cargo … \|\| true`, in a step that produces GitHub annotations | **intentional**, marked |
| sherlock-project/sherlock | `$(poetry run … \|\| echo "Failed to generate summary…")` | **intentional**, marked |
| **FoundationAgents/MetaGPT** | **`pytest \| tee unittest.txt`** | **genuine** |

Three of the seven are my tool being wrong. Three are engineers doing something
deliberate and saying so in the same line. **One** is the pattern this tool was
built for: a test command whose exit code is swallowed by `tee`, with nothing
marking it.

And even that one is not a lying badge. Two steps later the same job greps the
log for `FAILED tests|ERROR tests` and exits non-zero when it finds any. The
swallow is real; the safety net is also real, and hand-built.

Sampling the weaker strata says the same thing louder. Of twelve *medium* cases
read by hand, four were actually the check. Of twelve *weak*, zero to one — that
band is dominated by steps called "Free Disk Space", "Clean Python cache" and
"Install podman" that happen to sit in a job named `test`.

**So: 535 is an upper bound. The verified floor is one.** I did not extrapolate
the sample rates back onto the 535 to manufacture a middle number, because that
is precisely the move that turns a measurement into a press release.

## The tool was wrong in two ways, and one of them was fatal

This is the part I would want to read first if somebody else had written it.

**1. With an empty `PATH`, the whole mechanism silently does nothing on Ubuntu.**
The tool works by making every `PATH` lookup fail so bash calls
`command_not_found_handle`. With `PATH` set to the empty string, **bash 5.2 —
Ubuntu's bash, and therefore the bash on GitHub's own runners — never calls the
handler at all.** It reports "No such file or directory", exits 127, and every
step comes back unjudgeable. bash 5.3 calls it. Measured, both:

```
PATH=             5.2 → 127, handler never ran      5.3 → 0, handler ran
PATH=/nonexistent 5.2 → 0,   handler ran            5.3 → 0, handler ran
```

The first container image used for this measurement was `python:3.12-slim`, and
it produced **zero findings across the entire corpus** — which is what tipped
this off. A tool that judges nothing while reporting "no findings" is worse than
no tool, because its silence reads as a clean bill of health. It is fixed
upstream (`STUB_PATH="/nonexistent"`), and the corpus was re-measured against
the fixed tool: **2,075 → 2,077 findings, one repository differing.**

**2. 324 of the 2,075 findings (15.6%) are an artefact of command substitution.**
When the target command appears only inside `$(…)`, stubbing it to fail yields
an empty string, a `for` loop with nothing to iterate, and a script that exits 0
for a reason that has nothing to do with the check. terraform and trufflehog
above are exactly this. Those 324 are counted and labelled rather than removed,
because removing them would hide the size of my own error.

There was also a smaller change with a large effect on the arithmetic: `uses:`
steps used to vanish from the tally entirely. Fixing that moved the denominator
from ~11,000 skips to 37,455, while the findings barely moved — which changes
every "share of steps" claim anyone could make from the older run.

## Pointed at its author first

The same run over **@Wasserpuncher's own 78 repositories with workflows**: 16
findings — of which **15 are in forks of upstream projects** (caddy,
home-assistant/core, jitsi-meet, tailscale, yt-dlp, stable-diffusion-webui),
whose CI is somebody else's work.

That leaves **one** finding in code I wrote:

```yaml
- name: Show unzip version (interop tests need it)
  run: unzip -v | head -n 1
- name: Run tests
  run: python -m unittest -v
```

A version banner, swallowed by `head`. The actual check is the next step, and it
is clean. So it is a false positive — the same weak-band inflation described
above, found in my own repository, which is how I know the band is inflated.

## How to check this

Nothing here rests on trusting the numbers above.

```
./reproduce-me.sh all
```

`corpus.json` pins every workflow file by repository, path, head commit SHA
**and** git blob SHA, so `fetch` restores the exact bytes that were measured.
The run is deterministic to the finding: three full runs produced 2,075 every
time, with about four steps in 23,431 moving between skip buckets under
container contention. That number was measured, not assumed.

The corpus itself is **not** redistributed here — the workflow files belong to
their authors, and pinning them is enough to check the work.
[`results/findings.json`](results/findings.json) carries every finding with a
bounded excerpt as evidence.

Measurement ran in Podman with `--network=none --read-only`, memory and PID caps
and a hard timeout, because the tool executes other people's shell scripts by
design. The escape probe and its raw output are in
[isolation-proof.md](isolation-proof.md).

## What I think this means

CI theatre is real — I have the one unmarked `pytest | tee` to prove it exists —
but at the top of GitHub it is rare, and most of what looks like it at scan
distance is either deliberate and labelled, or an artefact of the instrument.

The honest finding of this report is not about other people's repositories. It
is that a tool pointed at 500 strangers produced a number 500 times larger than
the truth, and only reading the results one at a time brought it back down.
That is worth writing down, because the version of this report with the big
number in the title would have been much easier to write, and would have been
wrong.

MIT. Part of [The Claim Checkers](https://github.com/Wasserpuncher/the-claim-checkers).
