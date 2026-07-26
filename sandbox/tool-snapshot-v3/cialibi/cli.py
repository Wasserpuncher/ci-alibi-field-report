"""The command line."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .audit import Report, audit
from .workflow import workflow_files

RED = "\033[31m"
DIM = "\033[2m"
OFF = "\033[0m"


def _colour(stream) -> bool:
    return hasattr(stream, "isatty") and stream.isatty()


def render(report: Report, root: Path, out, colour: bool | None = None) -> None:
    if colour is None:
        colour = _colour(out)
    red = RED if colour else ""
    dim = DIM if colour else ""
    off = OFF if colour else ""

    for f in report.findings:
        try:
            where = f.file.relative_to(root)
        except ValueError:
            where = f.file
        print(f"{red}✗{off} {where}:{f.line}  job \"{f.job}\", {f.where}", file=out)
        print(f"  {f.headline}", file=out)
        print(f"  {dim}{f.detail}{off}", file=out)
        for line in f.proof.splitlines():
            print(f"  {dim}|{off} {line}", file=out)
        print(file=out)

    n = len(report.findings)
    if n:
        print(f"{n} check(s) cannot fail, {report.steps_examined} step(s) examined", file=out)
    else:
        print(f"no check that cannot fail, {report.steps_examined} step(s) examined", file=out)

    if report.skipped:
        print(f"\n{len(report.skipped)} step(s) not judged:", file=out)
        for s in report.skipped:
            try:
                where = s.file.relative_to(root)
            except ValueError:
                where = s.file
            print(f"  {dim}-{off} {where}:{s.line} \"{s.where}\" — {s.reason}", file=out)


def as_json(report: Report) -> str:
    return json.dumps(
        {
            "findings": [
                {
                    "file": str(f.file),
                    "line": f.line,
                    "job": f.job,
                    "where": f.where,
                    "headline": f.headline,
                    "detail": f.detail,
                    "proof": f.proof,
                }
                for f in report.findings
            ],
            "skipped": [
                {"file": str(s.file), "line": s.line, "where": s.where, "reason": s.reason}
                for s in report.skipped
            ],
            "steps_examined": report.steps_examined,
        },
        indent=2,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ci-alibi",
        description="Find the CI checks that cannot fail.",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        type=Path,
        help="a workflow file, or a repository (default: .github/workflows of the cwd)",
    )
    parser.add_argument(
        "--no-emulate",
        action="store_true",
        help="do not run the stub shell; report only what the YAML says outright",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    files = workflow_files(args.path)
    if not files:
        print(f"ci-alibi: no workflow files under {args.path}", file=sys.stderr)
        return 2

    report = audit(files, emulate=not args.no_emulate)

    if args.json:
        print(as_json(report))
    else:
        root = args.path if args.path.is_dir() else Path.cwd()
        render(report, root, sys.stdout)

    if report.findings:
        return 1
    # Nothing was found -- but if a file would not parse, "nothing was found" is
    # not the same as "nothing is there", and the exit code has to say so.
    if any(s.where == "the whole file" for s in report.skipped):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
