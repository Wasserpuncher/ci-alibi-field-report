"""Reading the workflow file, and the three things it can say out loud.

The shell emulator finds failures a *script* swallows. But a workflow can also
neutralise a check without any shell involved, by saying so in YAML:

    continue-on-error: true     the step may fail; the job stays green
    continue-on-error: true     (on a job) the job may fail; the run stays green
    if: false                   the step never runs at all

Those three need no proof by execution -- they are the workflow stating its own
toothlessness in the manifest, and GitHub's documented semantics do the rest.
They are here so that a repository cannot pass this tool by moving the lie one
layer up.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

LINE_KEY = "__line__"


class _LineLoader(yaml.SafeLoader):
    """A loader that remembers which line each mapping started on, so a finding
    can point at a line number instead of asking the reader to go and look."""


def _construct_mapping(loader: _LineLoader, node: yaml.MappingNode) -> dict[str, Any]:
    mapping = yaml.SafeLoader.construct_mapping(loader, node, deep=False)
    mapping[LINE_KEY] = node.start_mark.line + 1
    return mapping


_LineLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


@dataclass(frozen=True)
class Step:
    job: str
    index: int
    name: str
    line: int
    run: str | None
    shell: str | None
    continue_on_error: bool
    if_: Any

    @property
    def label(self) -> str:
        return self.name or f"step {self.index + 1}"


@dataclass(frozen=True)
class Job:
    name: str
    line: int
    continue_on_error: bool
    if_: Any
    steps: list[Step] = field(default_factory=list)


def _truthy_literal(value: Any) -> bool | None:
    """Is this `if:` a constant?

    `if: false` is a literal, and so is `if: ${{ false }}`. Anything that
    mentions a context (`github.`, `needs.`, an input) is not a constant and we
    say nothing about it -- guessing whether an expression can ever be true is
    exactly the kind of cleverness that produces a checker nobody trusts.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        for wrapper in ("${{", "}}"):
            stripped = stripped.replace(wrapper, "")
        stripped = stripped.strip().lower()
        if stripped in ("false", "true"):
            return stripped == "true"
    return None


def _shell_of(step: dict, job: dict, workflow: dict) -> str | None:
    """GitHub's precedence: step, then job defaults, then workflow defaults.

    Returning `None` means "no `shell:` anywhere", which is not the same as
    `"bash"` -- and the whole tool turns on that distinction.
    """
    for level in (step, job, workflow):
        if level is step:
            shell = level.get("shell")
        else:
            shell = (level.get("defaults") or {}).get("run", {}).get("shell")
        if shell:
            return str(shell)
    return None


class Unreadable(Exception):
    """The file is not YAML we can parse. Said out loud, never swallowed."""


def load(path: Path) -> list[Job]:
    """Parse one workflow file into jobs and steps.

    Raises `Unreadable` when the file will not parse. A checker that dies with a
    traceback on one bad file tells you nothing about the other twenty; one that
    skips it quietly tells you they were all fine.
    """
    try:
        raw = yaml.load(path.read_text(), Loader=_LineLoader)
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        detail = str(exc).split("\n", 1)[0]
        raise Unreadable(f"the file does not parse as YAML: {detail}") from exc
    if not isinstance(raw, dict):
        return []

    jobs = []
    for job_name, job in (raw.get("jobs") or {}).items():
        if job_name == LINE_KEY or not isinstance(job, dict):
            continue
        steps = []
        for i, step in enumerate(job.get("steps") or []):
            if not isinstance(step, dict):
                continue
            steps.append(
                Step(
                    job=str(job_name),
                    index=i,
                    name=str(step.get("name") or ""),
                    line=step.get(LINE_KEY, 0),
                    run=step.get("run"),
                    shell=_shell_of(step, job, raw),
                    continue_on_error=step.get("continue-on-error") is True,
                    if_=step.get("if"),
                )
            )
        jobs.append(
            Job(
                name=str(job_name),
                line=job.get(LINE_KEY, 0),
                continue_on_error=job.get("continue-on-error") is True,
                if_=job.get("if"),
                steps=steps,
            )
        )
    return jobs


def workflow_files(root: Path) -> list[Path]:
    """The workflow files under a path. A directory means `.github/workflows`."""
    if root.is_file():
        return [root]
    here = root / ".github" / "workflows" if (root / ".github").is_dir() else root
    return sorted(p for p in here.glob("*.y*ml") if p.suffix in (".yml", ".yaml"))
