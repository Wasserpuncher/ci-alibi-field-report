"""Turning a workflow into a list of things that cannot go red."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import shell as sh
from .workflow import Job, Step, Unreadable, load, _truthy_literal


@dataclass(frozen=True)
class Finding:
    """One check that is incapable of failing. Every one of these carries the
    evidence with it -- either a shell exit code we measured, or a line of YAML
    the reader can go and look at."""

    file: Path
    line: int
    job: str
    where: str
    headline: str
    detail: str
    proof: str = ""


@dataclass(frozen=True)
class Skipped:
    """A step we did not judge, and why. These are printed too. A tool that
    quietly ignores what it cannot handle is reporting a clean bill of health it
    did not earn."""

    file: Path
    line: int
    job: str
    where: str
    reason: str


@dataclass
class Report:
    findings: list[Finding]
    skipped: list[Skipped]
    steps_examined: int = 0

    @property
    def ok(self) -> bool:
        return not self.findings


def _yaml_repr(value: object) -> str:
    """`if: false`, not `if: False`. We are quoting the reader's file back at
    them; quoting it in Python's spelling would be a small lie about what it
    says."""
    return str(value).lower() if isinstance(value, bool) else str(value)


def _shell_label(shell: str | None) -> str:
    if shell is None:
        return "bash -e (GitHub's default: no pipefail)"
    return " ".join(sh.EMULATED[shell]) if shell in sh.EMULATED else str(shell)


def audit_step(path: Path, step: Step, report: Report, emulate: bool = True) -> None:
    if _truthy_literal(step.if_) is False:
        report.findings.append(
            Finding(
                file=path,
                line=step.line,
                job=step.job,
                where=step.label,
                headline="this step never runs",
                detail="`if:` is a constant false, so the step is skipped on every run. "
                "It has never checked anything and it never will.",
                proof=f"if: {_yaml_repr(step.if_)}",
            )
        )
        return

    if step.continue_on_error:
        report.findings.append(
            Finding(
                file=path,
                line=step.line,
                job=step.job,
                where=step.label,
                headline="this step cannot fail the job",
                detail="`continue-on-error: true` means the job goes green even when this "
                "step goes red. Whatever it checks, nothing depends on the answer.",
                proof="continue-on-error: true",
            )
        )
        return

    if not step.run:
        # A `uses:` step. Whether `actions/foo@v3` can fail is inside that
        # action, not in this workflow -- but saying nothing would let a
        # workflow made entirely of `uses:` steps come back clean while nothing
        # looked at it. It is reported as unread, never as clean.
        report.skipped.append(
            Skipped(
                file=path,
                line=step.line,
                job=step.job,
                where=step.label,
                reason="runs an action (`uses:`), not a script; what it can do is inside "
                "that action",
            )
        )
        return

    if not emulate:
        return

    report.steps_examined += 1
    try:
        results = sh.emulate(step.run, step.shell)
    except sh.Unemulatable as exc:
        report.skipped.append(
            Skipped(file=path, line=step.line, job=step.job, where=step.label, reason=str(exc))
        )
        return

    for result in results:
        if not result.swallowed:
            continue
        report.findings.append(
            Finding(
                file=path,
                line=step.line,
                job=step.job,
                where=step.label,
                headline=f"if `{result.target}` fails, this step still succeeds",
                detail=f"shell: {_shell_label(step.shell)}",
                proof=sh.repro(step.run, step.shell, result.target),
            )
        )


def audit_job(path: Path, job: Job, report: Report, emulate: bool = True) -> None:
    if _truthy_literal(job.if_) is False:
        report.findings.append(
            Finding(
                file=path,
                line=job.line,
                job=job.name,
                where="the whole job",
                headline="this job never runs",
                detail="`if:` is a constant false. The job is skipped on every run, and a "
                "skipped job does not make a run red.",
                proof=f"if: {_yaml_repr(job.if_)}",
            )
        )
        return

    if job.continue_on_error:
        report.findings.append(
            Finding(
                file=path,
                line=job.line,
                job=job.name,
                where="the whole job",
                headline="this job cannot fail the run",
                detail="`continue-on-error: true` on a job means the workflow run is green "
                "even when the job is red. The badge will not notice.",
                proof="continue-on-error: true",
            )
        )
        return

    for step in job.steps:
        audit_step(path, step, report, emulate=emulate)


def audit(paths: list[Path], emulate: bool = True) -> Report:
    report = Report(findings=[], skipped=[])
    for path in paths:
        try:
            jobs = load(path)
        except Unreadable as exc:
            report.skipped.append(
                Skipped(file=path, line=0, job="", where="the whole file", reason=str(exc))
            )
            continue
        for job in jobs:
            audit_job(path, job, report, emulate=emulate)
    return report
