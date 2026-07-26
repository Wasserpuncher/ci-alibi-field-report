#!/usr/bin/env python3
"""Measure the corpus with ci-alibi, then classify every finding by rule.

Two subcommands, kept apart so that measuring and judging never happen in the
same pass:

    analyze.py measure  --corpus corpus.json --workflows workflows \
                        --out results/raw.json [--tool <snapshot>]
    analyze.py classify --raw results/raw.json --workflows workflows \
                        --out results/classified.json

The classification rules are the functions `is_plausibly_intentional` and
`is_problematic` below. They are the whole editorial line, they are the only
place a judgement is made, and they take no arguments that are not derivable
from the workflow file itself. Nothing in this file looks at a repository's
popularity, owner, or reputation.

The distinction the categories rest on:

    "cannot go red" is a mechanical fact, measured by running the script.
    "is a lie"      is a claim about intent, and is not measured here at all.

Category 1 is the mechanical fact and is simply the total. Categories 2 and 3
partition that total into "carries a visible marker of deliberate tolerance",
"looks like a check and plausibly feeds a badge", and the remainder, which is
left unjudged on purpose.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
SANDBOX = ROOT / "sandbox.sh"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(f"[{now()}] {msg}", file=sys.stderr, flush=True)


def slug(full_name: str) -> str:
    return full_name.replace("/", "__")


# ===========================================================================
# Measurement
# ===========================================================================


def measure_one(repo: dict, wf_root: Path, out_dir: Path, tool: Path | None) -> dict:
    full = repo["full_name"]
    wf_dir = wf_root / slug(full)
    rec: dict = {"full_name": full, "language": repo.get("language"),
                 "stars": repo.get("stars"), "head_sha": repo.get("head_sha")}
    if not wf_dir.is_dir() or not any(wf_dir.iterdir()):
        rec["status"] = "no-files-on-disk"
        return rec

    out_json = out_dir / f"{slug(full)}.json"
    env = {"CIALIBI_TOOL": str(tool)} if tool else {}
    cmd = ["bash", str(SANDBOX), str(wf_dir), str(out_json)]
    import os
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          env={**os.environ, **env}, timeout=900)
    rc = proc.returncode
    if rc == 4:
        rec["status"] = "no-workflow-files-parsed"
        return rec
    if rc != 0:
        rec["status"] = "sandbox-failed"
        rec["stderr"] = (proc.stderr or "")[-600:]
        return rec
    try:
        rec["report"] = json.loads(out_json.read_text())
        rec["status"] = "ok"
    except Exception as exc:
        rec["status"] = "unparseable-output"
        rec["stderr"] = str(exc)[:300]
    return rec


def cmd_measure(args) -> int:
    corpus = json.loads(Path(args.corpus).read_text())
    wf_root = Path(args.workflows)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    per_repo = out.parent / (out.stem + "-per-repo")
    per_repo.mkdir(parents=True, exist_ok=True)
    tool = Path(args.tool).resolve() if args.tool else None

    repos = corpus["repos"]
    log(f"measuring {len(repos)} repos, {args.jobs} workers, tool={tool or 'default'}")
    results: list[dict] = []
    done = 0
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(measure_one, r, wf_root, per_repo, tool): r for r in repos}
        for fut in futures:
            pass
        for fut, repo in futures.items():
            try:
                results.append(fut.result())
            except Exception as exc:
                results.append({"full_name": repo["full_name"],
                                "language": repo.get("language"),
                                "status": "harness-exception", "stderr": str(exc)[:300]})
            done += 1
            if done % 25 == 0:
                log(f"  measured {done}/{len(repos)}")
    results.sort(key=lambda r: r["full_name"])
    doc = {
        "measured_at": now(),
        "tool_snapshot": str(tool) if tool else "default",
        "corpus": str(args.corpus),
        "repo_count": len(results),
        "results": results,
    }
    out.write_text(json.dumps(doc, indent=2) + "\n")
    counts = Counter(r["status"] for r in results)
    log(f"wrote {out}: {dict(counts)}")
    return 0


# ===========================================================================
# Reading the workflow file back, for context the tool's JSON does not carry
# ===========================================================================

#: `on:` in YAML 1.1 is the boolean True. This bites everyone once.
ON_KEYS = ("on", True, "on ")


def _triggers(doc: dict) -> list[str]:
    if not isinstance(doc, dict):
        return []
    raw = None
    for key in ON_KEYS:
        if key in doc:
            raw = doc[key]
            break
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, dict):
        return [str(k) for k in raw.keys() if k != "__line__"]
    return []


def _branch_filter(doc: dict, trigger: str) -> list[str] | None:
    """The `branches:` list for one trigger, or None when unfiltered."""
    for key in ON_KEYS:
        if key in doc and isinstance(doc[key], dict):
            spec = doc[key].get(trigger)
            if isinstance(spec, dict):
                b = spec.get("branches")
                if isinstance(b, list):
                    return [str(x) for x in b]
                if isinstance(b, str):
                    return [b]
            return None
    return None


def workflow_context(path: Path, default_branch: str) -> dict:
    """Everything the classifier needs from one workflow file."""
    ctx: dict = {"ok": False, "triggers": [], "badge_plausible": False,
                 "lines": [], "jobs": {}}
    try:
        text = path.read_text(errors="replace")
        doc = yaml.safe_load(text)
    except Exception:
        return ctx
    ctx["lines"] = text.splitlines()
    if not isinstance(doc, dict):
        return ctx
    ctx["ok"] = True
    trig = _triggers(doc)
    ctx["triggers"] = trig

    # "Plausibly feeds a status badge": GitHub's badge shows the latest run of
    # the workflow on the default branch. A workflow that only ever runs on
    # workflow_dispatch or schedule can still have a badge, but a badge on a
    # push/pull_request workflow is the case the report is about, and it is the
    # one the brief names. Branch filters that exclude the default branch
    # disqualify it.
    badge = False
    for t in ("push", "pull_request", "pull_request_target"):
        if t not in trig:
            continue
        branches = _branch_filter(doc, t)
        if branches is None:
            badge = True
        else:
            pats = [b.lstrip("!") for b in branches if not b.startswith("!")]
            if any(b in (default_branch, "*", "**", "main", "master") for b in pats):
                badge = True
    ctx["badge_plausible"] = badge

    jobs = doc.get("jobs") if isinstance(doc.get("jobs"), dict) else {}
    for jid, job in (jobs or {}).items():
        if not isinstance(job, dict):
            continue
        ctx["jobs"][str(jid)] = {
            "name": str(job.get("name") or ""),
            "matrix_text": yaml.safe_dump(job.get("strategy") or {}, default_flow_style=True),
        }
    return ctx


# ===========================================================================
# THE CLASSIFICATION RULES
# ===========================================================================

FINDING_KINDS = {
    "this step never runs": "if_false_step",
    "this job never runs": "if_false_job",
    "this step cannot fail the job": "continue_on_error_step",
    "this job cannot fail the run": "continue_on_error_job",
}


def finding_kind(headline: str) -> str:
    if headline in FINDING_KINDS:
        return FINDING_KINDS[headline]
    if headline.startswith("if `"):
        return "swallowed_command"
    return "unknown"


def swallowed_target(headline: str) -> str | None:
    m = re.match(r"^if `([^`]+)` fails", headline)
    return m.group(1) if m else None


#: Words that mark a step, job or matrix leg as knowingly allowed to fail.
#: Deliberately generous: over-marking pushes findings OUT of "problematic",
#: which is the direction that costs us headline and buys us honesty.
INTENT_MARKERS = re.compile(
    r"""\b(
        experimental|experiment|allow[-_ ]?fail(ure|ing)?|allowed[-_ ]?to[-_ ]?fail
        |optional|non[-_ ]?blocking|not[-_ ]?blocking|best[-_ ]?effort|advisory
        |informational|informative|soft[-_ ]?fail|continue[-_ ]?on[-_ ]?error
        |nightly|unstable|flaky|known[-_ ]?fail|expected[-_ ]?fail|xfail
        |wip|draft|beta|canary|preview|nightly|tolerate|may[-_ ]?fail
        |ignore[-_ ]?fail|no[-_ ]?fail|warn[-_ ]?only|report[-_ ]?only
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)

#: Comment words that explain a disabled step, next to an `if: false`.
DISABLED_COMMENT = re.compile(
    # NB: `#` must be written as `[#]` -- under re.VERBOSE a bare `#` starts a
    # regex comment and silently eats the rest of the pattern, closing paren
    # included.
    r"""(temporar|disabl|turned?[-_ ]off|switch(ed)?[-_ ]off|re[-_ ]?enable
        |todo|fixme|broken|for[-_ ]now|until\b|pending|skip|paused?|hold
        |flaky|unstable|see[-_ ][#]|issue[-_ ][#]|revert)""",
    re.IGNORECASE | re.VERBOSE,
)

#: A step or job whose NAME claims it is a check.
CHECK_NAME = re.compile(
    r"""\b(
        tests?|testing|pytest|jest|vitest|mocha|rspec|junit|unittest|spec
        |e2e|integration|smoke
        |lint(er|ing)?|eslint|flake8|ruff|pylint|rubocop|clippy|golangci|vet
        |typecheck|type[-_ ]?check|mypy|pyright|tsc
        |audit|security|sast|codeql|semgrep|bandit|trivy|gosec|snyk|vuln
        |coverage|codecov|covered
        |check|verify|validate|static[-_ ]analysis|quality
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)

#: A COMMAND whose failure is, by the plain meaning of its name, a failed check.
#: Matched against the stubbed command word ci-alibi reports.
CHECK_COMMAND = {
    "pytest", "py.test", "tox", "nox", "unittest", "nosetests",
    "mypy", "pyright", "pyre", "ruff", "flake8", "pylint", "black", "isort",
    "bandit", "safety", "pip-audit",
    "jest", "vitest", "mocha", "karma", "ava", "cypress", "playwright",
    "eslint", "tslint", "prettier", "tsc", "stylelint", "biome",
    "rspec", "rubocop", "minitest",
    "clippy", "cargo-clippy", "rustfmt",
    "golangci-lint", "staticcheck", "gosec", "govulncheck", "errcheck",
    "checkstyle", "spotbugs", "pmd",
    "semgrep", "codeql", "trivy", "snyk", "grype", "gitleaks", "trufflehog",
    "phpunit", "psalm", "phpstan",
    "shellcheck", "hadolint", "yamllint", "markdownlint", "codespell",
    "coverage", "codecov", "nyc", "lcov",
}

#: Command words that are plainly NOT a check, whatever the step is called.
#: Used only to label an artefact class, never to move a finding into
#: "problematic".
NON_CHECK_COMMAND = {
    "echo", "printf", "cat", "ls", "cd", "cp", "mv", "rm", "mkdir", "touch",
    "chmod", "chown", "ln", "sed", "awk", "grep", "cut", "tr", "sort", "uniq",
    "head", "tail", "tee", "wc", "date", "sleep", "env", "export", "which",
    "curl", "wget", "tar", "unzip", "gzip", "zip", "jq", "yq", "xargs", "find",
    "git", "gh", "docker", "podman", "apt-get", "apt", "yum", "dnf", "brew",
    "sudo", "install", "true", "false", "exit", "set", "source", "eval",
}


#: Real check invocations almost never use a check binary directly. They go
#: through a language runner -- `go test`, `cargo clippy`, `npm run lint`,
#: `python -m pytest` -- and ci-alibi reports only the *command word*, which is
#: `go`, `cargo`, `npm`, `python`. Matching CHECK_COMMAND against that word
#: alone therefore misses essentially every genuine case: in this corpus it
#: matched 1 finding out of 1080. This table recovers them by looking at the
#: invocation line in the finding's own reproduction script.
#:
#: Written as (runner, subcommand-regex). Both must match on one line.
RUNNER_CHECK = [
    (r"go", r"\btest\b|\bvet\b"),
    (r"cargo", r"\btest\b|\bclippy\b|\bfmt\b.*--check|\baudit\b|\bdeny\b|\bnextest\b"),
    (r"npm|yarn|pnpm|bun", r"\b(test|lint|audit|typecheck|type-check|check)\b"),
    (r"python[0-9.]*", r"-m\s+(pytest|unittest|mypy|flake8|ruff|coverage|tox|nox|black|isort|pylint|bandit)"),
    (r"mvn|mvnw", r"\b(test|verify|checkstyle|spotbugs)\b"),
    (r"gradle|gradlew", r"\b(test|check|lint|spotless)\b"),
    (r"dotnet", r"\btest\b|\bformat\b.*--verify"),
    (r"make", r"\b(test|lint|check|vet|typecheck|coverage)\b"),
    (r"bundle", r"\bexec\s+(rspec|rubocop|minitest)"),
    (r"composer", r"\b(test|lint|phpstan|psalm)\b"),
    (r"bazel", r"\btest\b"),
    (r"tox|nox|hatch|uv|poetry|pdm|rye", r"\b(test|run\s+(test|lint)|pytest|lint)\b"),
]


def check_invocation(target: str | None, proof: str) -> str | None:
    """Is the swallowed command, on the line where it is actually invoked, a
    check being run? Returns the matched invocation line, or None.

    Only the line carrying the target word is considered, so a script that runs
    `npm ci` on one line and `npm test` on another does not get credit for the
    wrong one -- though it cannot tell *which* of two invocations of the same
    binary on different lines was the one whose failure was swallowed. That
    limitation is recorded in FINDINGS.md.
    """
    if not target or not proof:
        return None
    for line in proof.splitlines():
        if "command_not_found_handle" in line or line.startswith("PATH="):
            continue
        if not re.search(rf"(?:^|[\s;&|(`$]){re.escape(target)}(?:\s|$)", line):
            continue
        for runner, sub in RUNNER_CHECK:
            if re.fullmatch(runner, target) and re.search(sub, line):
                return line.strip()[:160]
    return None


def _context_text(f: dict, ctx: dict) -> str:
    """Step name, job name, matrix block and nearby comments, as one blob."""
    parts = [f.get("where") or "", f.get("job") or ""]
    job = ctx.get("jobs", {}).get(f.get("job") or "")
    if job:
        parts.append(job["name"])
        parts.append(job["matrix_text"])
    return "\n".join(parts)


def _nearby_comments(f: dict, ctx: dict, span: int = 3) -> str:
    lines = ctx.get("lines") or []
    line = int(f.get("line") or 0)
    if not lines or line <= 0:
        return ""
    lo = max(0, line - 1 - span)
    hi = min(len(lines), line + span)
    out = []
    for raw in lines[lo:hi]:
        if "#" in raw:
            out.append(raw.split("#", 1)[1])
    return "\n".join(out)


def is_plausibly_intentional(f: dict, ctx: dict) -> tuple[bool, str]:
    """Category 2. A visible, human-readable marker that failure is tolerated
    on purpose. This is legitimate engineering, not deception, and the whole
    point of separating it out is that it must not be counted as one.

    Two independent triggers:
      (a) an intent marker in the step name, job id, job name or matrix block
          -- `continue-on-error` on a leg literally called `experimental`;
      (b) for a constant-false `if:`, an adjacent comment that explains it
          -- "temporarily disabled", "see #1234", "TODO re-enable".
    """
    blob = _context_text(f, ctx)
    m = INTENT_MARKERS.search(blob)
    if m:
        return True, f"intent marker {m.group(0)!r} in step/job/matrix name"

    # A comment next to the finding that explains the tolerated failure counts
    # for every kind, not only `if: false`. Restricting it to `if: false` was
    # an error in the first version of this rule: it filed astral-sh/ruff's
    # `cargo test ... || true` as "problematic" even though the line directly
    # above it says "Ignore errors if this step fails; we want to continue to
    # later steps in the workflow anyway." A stated reason is a stated reason.
    comments = _nearby_comments(f, ctx)
    c = DISABLED_COMMENT.search(comments)
    if c:
        return True, f"explanatory comment beside the step ({c.group(0)!r})"
    ignore = re.search(r"\b(ignore|tolerat|allow|continue|non[- ]critical|"
                       r"informational|do(es)?n.t (matter|block|fail))\w*\b",
                       comments, re.IGNORECASE)
    if ignore:
        return True, f"comment states the failure is tolerated ({ignore.group(0)!r})"
    return False, ""


def is_problematic(f: dict, ctx: dict) -> tuple[bool, str]:
    """Category 3. Three conditions, all required:

      (a) it is named like a check, or the command whose failure is swallowed
          is by its own name a check runner;
      (b) the workflow plausibly feeds a status badge -- it runs on push or
          pull_request, and no branch filter excludes the default branch;
      (c) it is not already category 2.

    Note what is deliberately NOT here: no judgement about whether the authors
    meant it, no reading of the README to see whether a badge is displayed, no
    weighting by stars. (b) is a property of the trigger block, nothing more.
    """
    if not ctx.get("badge_plausible"):
        return False, "workflow does not run on push/pull_request to the default branch"

    step_check = bool(CHECK_NAME.search(f.get("where") or ""))
    job_check = bool(CHECK_NAME.search(f.get("job") or ""))
    target = swallowed_target(f.get("headline", ""))
    command_check = bool(target) and (
        target in CHECK_COMMAND or target.rsplit("/", 1)[-1] in CHECK_COMMAND
    )
    invocation = check_invocation(target, f.get("proof", ""))
    command_check = command_check or bool(invocation)
    if not (step_check or job_check or command_check):
        return False, "neither the step/job name nor the command names a check"

    why = []
    if command_check:
        if invocation:
            why.append(f"command:`{target}` runs a check here -- {invocation!r}")
        else:
            why.append(f"command:`{target}` is a check runner")
    if step_check:
        why.append("step-name looks like a check")
    if job_check:
        why.append("job-name looks like a check")
    return True, "; ".join(why)


def problematic_strength(f: dict, cls: dict, ctx: dict) -> str:
    """How much weight one 'problematic' finding can carry.

    Measured, not felt. The three signals in `is_problematic` are not equally
    good evidence, and reporting one number over all of them would repeat the
    mistake this report exists to avoid:

      strong -- the swallowed command is itself a check runner (`pytest`,
                `eslint`, ...). The failure that is being discarded is the
                check's own verdict.
      medium -- the STEP is named like a check. The name is the author's own
                description of what the step is for.
      weak   -- only the enclosing JOB is named like a check. This catches
                every incidental step inside a job called `test`, including
                steps that plainly check nothing -- `unzip -v | head -n 1`
                inside job `test` is the worked example. Counting these as
                broken badges is exactly the inflation that produced the
                previous field report's 9%-that-was-really-0.9%.
    """
    reason = cls.get("reason") or ""
    if "command:" in reason:
        return "strong"
    if "step-name" in reason:
        return "medium"
    return "weak"


def classify_finding(f: dict, ctx: dict) -> dict:
    kind = finding_kind(f.get("headline", ""))
    target = swallowed_target(f.get("headline", ""))
    out = {
        "kind": kind,
        "target": target,
        "job": f.get("job"),
        "where": f.get("where"),
        "line": f.get("line"),
        "file": f.get("file"),
        "evidence": "yaml" if kind != "swallowed_command" else "emulated",
    }
    intentional, why2 = is_plausibly_intentional(f, ctx)
    if intentional:
        out["category"] = "plausibly_intentional"
        out["reason"] = why2
        return out
    problematic, why3 = is_problematic(f, ctx)
    out["category"] = "problematic" if problematic else "unclassified"
    out["reason"] = why3
    if problematic:
        out["strength"] = problematic_strength(f, out, ctx)
    return out


# ---------------------------------------------------------------------------
# Artefact detection: places where a finding is mechanically true but is an
# artefact of how this measurement was made rather than a fact about CI.
# ---------------------------------------------------------------------------


def _script_of(proof: str) -> str:
    """The workflow's own script, without ci-alibi's reproduction wrapper."""
    lines = proof.splitlines()
    keep = [ln for ln in lines
            if not ln.startswith("PATH=") and "command_not_found_handle" not in ln
            and ln.strip() != "EOF"]
    return "\n".join(keep)


_CMD_SUBST = re.compile(r"\$\([^()]*(?:\([^()]*\)[^()]*)*\)|`[^`]*`")


def only_in_command_substitution(target: str | None, proof: str) -> bool:
    """Does the target command appear ONLY inside `$(...)` / backticks?

    This is a distinct false-positive generator in ci-alibi, not a fact about
    CI. Stubbing the target to fail inside a command substitution makes the
    substitution expand to nothing; a `for x in $(cmd)` loop then iterates zero
    times and the script exits 0. ci-alibi correctly reports "the step stayed
    green while `cmd` failed" -- but the reader will read that as "the test did
    not run and nobody noticed", when in fact the *loop was empty*, and the
    command whose name is in the headline is a listing helper, not the check.

    Worked examples in this corpus: hashicorp/terraform
    (`for dir in $(go list -m ...); do (cd $dir && go test ...); done`) and
    trufflesecurity/trufflehog (`gotestsum -- go test $(go list ./...)`).
    """
    if not target:
        return False
    script = _script_of(proof)
    inside = "\n".join(m.group(0) for m in _CMD_SUBST.finditer(script))
    outside = _CMD_SUBST.sub(" ", script)
    word = re.compile(rf"(?:^|[\s;&|(`]){re.escape(target)}(?:\s|$)", re.M)
    return bool(word.search(inside)) and not word.search(outside)


def artefacts_of(f: dict, cls: dict, ctx: dict, proof: str) -> list[str]:
    tags = []
    target = cls.get("target")
    if only_in_command_substitution(target, proof):
        tags.append("target-only-in-command-substitution")
    if target and target in NON_CHECK_COMMAND:
        tags.append("target-is-not-a-check-command")
    if target and re.search(rf"\b{re.escape(target)}\b[^\n]*\|\|\s*(true|:)\b", proof or ""):
        tags.append("explicit-or-true")
    if target and re.search(rf"\|\|\s*[^\n]*\b{re.escape(target)}\b", proof or ""):
        tags.append("target-on-right-of-or")
    if re.search(r"\bif\s+(!\s*)?" + re.escape(target or "\x00") + r"\b", proof or ""):
        tags.append("target-is-an-if-condition")
    if not ctx.get("badge_plausible"):
        tags.append("workflow-not-badge-plausible")
    return tags


# ===========================================================================
# Aggregation
# ===========================================================================

SKIP_REASON_BUCKETS = [
    ("uses-action", re.compile(r"runs an action \(`uses:`\)")),
    ("shell-sh", re.compile(r"sh has no command_not_found_handle")),
    ("shell-powershell", re.compile(r"PowerShell is not emulated")),
    ("shell-python", re.compile(r"not a shell script")),
    ("shell-cmd", re.compile(r"cmd is not emulated")),
    ("shell-other", re.compile(r"shell `.*` is not emulated")),
    ("command-by-path", re.compile(r"calls `.*` by path")),
    ("sources-a-file", re.compile(r"sources another file")),
    ("escaping-redirect", re.compile(r"redirects outside the scratch directory")),
    ("timeout", re.compile(r"did not finish in")),
    ("baseline-failed", re.compile(r"does not pass even when every command succeeds")),
    ("no-external-command", re.compile(r"runs no external command")),
    ("unreadable-yaml", re.compile(r"does not parse as YAML")),
    ("bash-missing", re.compile(r"is not installed on this machine")),
]


def bucket_skip(reason: str) -> str:
    for name, rx in SKIP_REASON_BUCKETS:
        if rx.search(reason or ""):
            return name
    return "other"


def cmd_classify(args) -> int:
    raw = json.loads(Path(args.raw).read_text())
    corpus = json.loads(Path(args.corpus).read_text())
    branch_of = {r["full_name"]: (r.get("default_branch") or "main") for r in corpus["repos"]}
    wf_root = Path(args.workflows)

    repos_out = []
    agg = {
        "repos_in_corpus": len(corpus["repos"]),
        "repos_measured_ok": 0,
        "repos_sandbox_failed": 0,
        "repos_no_files": 0,
        "repos_with_no_judgeable_step": 0,
        "steps_examined": 0,
        "steps_skipped": 0,
        "skip_reasons": Counter(),
        "findings_total": 0,
        "finding_kinds": Counter(),
        "categories": Counter(),
        "distinct_steps_affected": 0,
        "repos_with_any_finding": 0,
        "repos_with_problematic": 0,
        "artefact_tags": Counter(),
        "problematic_strength": Counter(),
        "problematic_strength_steps": Counter(),
        "by_language": defaultdict(lambda: {
            "repos_ok": 0, "steps_examined": 0, "steps_skipped": 0,
            "findings": 0, "problematic": 0, "plausibly_intentional": 0,
            "unclassified": 0, "repos_with_problematic": 0,
        }),
    }

    for rec in raw["results"]:
        full = rec["full_name"]
        lang = rec.get("language") or "?"
        entry = {"full_name": full, "language": lang, "stars": rec.get("stars"),
                 "head_sha": rec.get("head_sha"), "status": rec["status"],
                 "findings": [], "skipped": [], "steps_examined": 0}
        if rec["status"] != "ok":
            if rec["status"] == "sandbox-failed":
                agg["repos_sandbox_failed"] += 1
            else:
                agg["repos_no_files"] += 1
            repos_out.append(entry)
            continue

        agg["repos_measured_ok"] += 1
        L = agg["by_language"][lang]
        L["repos_ok"] += 1
        rep = rec["report"]
        entry["steps_examined"] = rep.get("steps_examined", 0)
        agg["steps_examined"] += entry["steps_examined"]
        L["steps_examined"] += entry["steps_examined"]

        for s in rep.get("skipped", []):
            b = bucket_skip(s.get("reason", ""))
            agg["skip_reasons"][b] += 1
            agg["steps_skipped"] += 1
            L["steps_skipped"] += 1
            entry["skipped"].append({"where": s.get("where"), "bucket": b,
                                     "reason": s.get("reason")})

        if entry["steps_examined"] == 0 and not rep.get("findings"):
            agg["repos_with_no_judgeable_step"] += 1

        ctx_cache: dict[str, dict] = {}
        steps_seen: set = set()
        prob_steps: dict[str, set] = {}
        has_problem = False
        for f in rep.get("findings", []):
            fname = Path(f.get("file", "")).name
            if fname not in ctx_cache:
                ctx_cache[fname] = workflow_context(
                    wf_root / slug(full) / fname, branch_of.get(full, "main")
                )
            ctx = ctx_cache[fname]
            cls = classify_finding(f, ctx)
            cls["artefacts"] = artefacts_of(f, cls, ctx, f.get("proof", ""))
            cls["workflow_file"] = fname
            cls["triggers"] = ctx.get("triggers")
            entry["findings"].append(cls)

            agg["findings_total"] += 1
            agg["finding_kinds"][cls["kind"]] += 1
            agg["categories"][cls["category"]] += 1
            L["findings"] += 1
            L[cls["category"]] = L.get(cls["category"], 0) + 1
            for t in cls["artefacts"]:
                agg["artefact_tags"][t] += 1
            steps_seen.add((fname, f.get("job"), f.get("line")))
            if cls["category"] == "problematic":
                has_problem = True
                agg["problematic_strength"][cls.get("strength", "?")] += 1
                prob_steps.setdefault(cls.get("strength", "?"), set()).add(
                    (fname, f.get("job"), f.get("line"))
                )

        agg["distinct_steps_affected"] += len(steps_seen)
        for strength, steps in prob_steps.items():
            agg["problematic_strength_steps"][strength] += len(steps)
        if entry["findings"]:
            agg["repos_with_any_finding"] += 1
        if has_problem:
            agg["repos_with_problematic"] += 1
            L["repos_with_problematic"] += 1
        repos_out.append(entry)

    agg["skip_reasons"] = dict(agg["skip_reasons"])
    agg["finding_kinds"] = dict(agg["finding_kinds"])
    agg["categories"] = dict(agg["categories"])
    agg["artefact_tags"] = dict(agg["artefact_tags"])
    agg["problematic_strength"] = dict(agg["problematic_strength"])
    agg["problematic_strength_steps"] = dict(agg["problematic_strength_steps"])
    agg["by_language"] = {k: dict(v) for k, v in agg["by_language"].items()}

    doc = {"classified_at": now(), "raw": str(args.raw),
           "tool_snapshot": raw.get("tool_snapshot"),
           "aggregate": agg, "repos": repos_out}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(doc, indent=2) + "\n")
    json.dump(agg, sys.stdout, indent=2, default=str)
    print()
    return 0


def cmd_sample(args) -> int:
    """Print the raw evidence behind findings, for hand-verification.

    Every aggregate number in FINDINGS.md that carries a judgement has a sample
    drawn with this and adjudicated by eye. Automated classification that is
    never checked against the source is how a 0.9% result gets published as 9%.
    """
    doc = json.loads(Path(args.classified).read_text())
    wf_root = Path(args.workflows)
    rows = []
    for r in doc["repos"]:
        for f in r["findings"]:
            if args.category and f["category"] != args.category:
                continue
            if args.strength and f.get("strength") != args.strength:
                continue
            rows.append((r, f))
    # Deterministic sample: every k-th finding, so the selection cannot be
    # accused of being chosen after seeing the contents.
    step = max(1, len(rows) // args.n) if args.n else 1
    picked = rows[::step][: args.n] if args.n else rows
    print(f"# {len(rows)} findings match; showing {len(picked)} "
          f"(every {step}th, deterministic)\n")
    for r, f in picked:
        path = wf_root / slug(r["full_name"]) / f["workflow_file"]
        print("=" * 78)
        print(f"{r['full_name']}  [{r['language']}]  {f['workflow_file']}:{f['line']}")
        print(f"  kind={f['kind']} target={f['target']} category={f['category']} "
              f"strength={f.get('strength')}")
        print(f"  job={f['job']!r} step={f['where']!r} triggers={f['triggers']}")
        print(f"  reason={f['reason']}")
        print(f"  artefacts={f['artefacts']}")
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError:
            print("  (file not available locally)")
            continue
        lo = max(0, f["line"] - 4)
        hi = min(len(lines), f["line"] + 12)
        print("  --- source ---")
        for i in range(lo, hi):
            mark = ">>" if i == f["line"] - 1 else "  "
            print(f"  {mark} {i+1:4d} {lines[i]}")
        print()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("sample")
    s.add_argument("--classified", default=str(ROOT / "results" / "classified.json"))
    s.add_argument("--workflows", default=str(ROOT / "workflows"))
    s.add_argument("--category", default="problematic")
    s.add_argument("--strength", default=None)
    s.add_argument("--n", type=int, default=20)
    s.set_defaults(func=cmd_sample)

    m = sub.add_parser("measure")
    m.add_argument("--corpus", default=str(ROOT / "corpus.json"))
    m.add_argument("--workflows", default=str(ROOT / "workflows"))
    m.add_argument("--out", default=str(ROOT / "results" / "raw.json"))
    m.add_argument("--tool", default=None)
    m.add_argument("--jobs", type=int, default=6)
    m.set_defaults(func=cmd_measure)

    c = sub.add_parser("classify")
    c.add_argument("--raw", default=str(ROOT / "results" / "raw.json"))
    c.add_argument("--corpus", default=str(ROOT / "corpus.json"))
    c.add_argument("--workflows", default=str(ROOT / "workflows"))
    c.add_argument("--out", default=str(ROOT / "results" / "classified.json"))
    c.set_defaults(func=cmd_classify)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
