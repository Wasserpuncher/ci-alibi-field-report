"""The part that does not guess.

A `run:` step in a workflow is a shell script. The question this module answers
is narrow and mechanical:

    If the command `pytest` inside this step failed, would the step go red?

You cannot answer that by reading the script. `set -e` has exceptions the size
of a barn door, `||` swallows, `if cmd; then` swallows, and a pipeline reports
the exit code of its *last* command unless `pipefail` is set -- which, on
GitHub's implicit default shell, it is not.

So this module does not read the script. It *runs* it, under the exact shell
GitHub would use, with every external command replaced by a stub. One stub
returns 1. The rest return 0. Then it looks at the exit code of the script.

There is no heuristic anywhere in this file. There is a shell, and there is an
exit code.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------------------
# GitHub's shell table.
#
# Source: docs.github.com, "Workflow syntax for GitHub Actions",
# jobs.<job_id>.steps[*].shell. Quoted verbatim there:
#
#   default (non-Windows, no `shell:` key)  ->  bash -e {0}
#   shell: bash                             ->  bash --noprofile --norc -eo pipefail {0}
#
# Those two lines are not the same shell, and the difference is `pipefail`.
# The docs say so explicitly ("Note that this runs a different command to when
# `bash` is specified explicitly"), and almost nobody believes it -- see
# actions/runner-images#4459, where the confusion is reported as a bug.
#
# It is not a bug. It is the reason `pytest | tee log.txt` is green.
# ---------------------------------------------------------------------------

IMPLICIT_BASH = ("bash", "-e")
EXPLICIT_BASH = ("bash", "--noprofile", "--norc", "-eo", "pipefail")

#: Shells this module can emulate, keyed by the value of `shell:`.
#: `None` is the key for "no `shell:` given" -- deliberately a different entry
#: from `"bash"`, because GitHub treats them differently and so must we.
EMULATED: dict[str | None, tuple[str, ...]] = {
    None: IMPLICIT_BASH,
    "bash": EXPLICIT_BASH,
}

#: Everything else. We say so instead of pretending.
NOT_EMULATED_REASON = {
    "sh": "sh has no command_not_found_handle; the stub shell cannot be built",
    "pwsh": "PowerShell is not emulated",
    "powershell": "PowerShell is not emulated",
    "python": "not a shell script",
    "cmd": "cmd is not emulated",
}


# ---------------------------------------------------------------------------
# The stub shell.
#
# PATH points at one directory that does not exist, so no external command can
# be found by a PATH search. When a search fails, bash calls
# `command_not_found_handle` with the command word as $1, and -- this is the
# whole trick -- *the handler's return status becomes the command's exit
# status*. So the handler is a programmable stub for every binary in the world,
# and the script never learns the difference.
#
# It must be a non-existent directory and NOT the empty string, which is what
# this used to be. With `PATH=`, bash 5.2 -- the bash on Ubuntu, which is the
# bash on GitHub's own runners -- reports "No such file or directory" and exits
# 127 *without ever calling the handler*; bash 5.3 calls it. Measured, both:
#
#     $ PATH=  bash -c 'command_not_found_handle() { return 0; }; pytest'
#     5.2 -> 127, handler never ran      5.3 -> 0, handler ran
#     $ PATH=/nonexistent bash -c '...'
#     5.2 -> 0, handler ran              5.3 -> 0, handler ran
#
# Under the empty PATH every step came back "the baseline is broken, nothing can
# be concluded" on exactly the platform this tool exists to look at. A tool that
# silently judges nothing is worse than no tool, because its silence reads as a
# clean bill of health.
# ---------------------------------------------------------------------------

#: A directory that does not exist. See above -- this may not be "".
STUB_PATH = "/nonexistent"

PRELUDE = """\
command_not_found_handle() {
  printf '%s\\n' "$1" >> "$CIALIBI_LOG"
  if [ "$1" = "$CIALIBI_TARGET" ]; then return 1; fi
  return 0
}
"""


class Unemulatable(Exception):
    """The step will not be emulated, and the reason will be printed."""


# ---------------------------------------------------------------------------
# The safety screen.
#
# The stub shell is airtight against one thing only: commands found on PATH,
# because PATH is empty. It is *not* airtight against a command word that
# contains a slash -- `./gradlew`, `/usr/bin/env` -- because bash executes those
# directly, without a PATH search, and so without ever calling the handler. Such
# a command would run for real.
#
# So a script that contains one is not emulated at all. Nor is one that
# redirects to somewhere outside the scratch directory. This costs us findings
# in real workflows (`./gradlew test` is common) and that is the correct trade:
# a checker that occasionally executes your deploy script is not a checker.
# ---------------------------------------------------------------------------

#: A command word: start of line, or just after a separator, optionally preceded
#: by `VAR=value` assignments. Group 1 is the word itself.
_COMMAND_WORD = re.compile(
    r"""(?:^|[\n;&|(`]|\|\||&&|\$\()   # a place a command can begin
        \s*
        (?:\w+=\S*\s+)*                # VAR=1 FOO=bar cmd
        (?:(?:then|else|do|!)\s+)*     # `if ! cmd`, `then cmd`
        ([^\s;&|<>()`'"]+)             # the command word
    """,
    re.VERBOSE,
)

#: A redirection whose target is not plainly relative: `> /etc/x`, `>> ~/x`.
_ESCAPING_REDIRECT = re.compile(r"(?:^|[^0-9<>&])>{1,2}\s*[~/]|>\s*\$")


def strip_comments(script: str) -> str:
    """Blank out `#` comments, leaving the line structure intact.

    A word in a comment is not a command. Without this, a script whose comment
    happens to mention `HTML/JS` or `and/or` looks like it calls a command by
    path, and the whole step is refused for something bash would never execute.
    That is a refusal the reader cannot act on, and it hides real findings.

    Bash starts a comment at an unquoted `#` that begins a word -- so `a#b` and
    `"# not a comment"` are not comments. Quote tracking here is deliberately
    simple; it only ever has to decide whether a `#` is inside quotes.
    """
    out: list[str] = []
    quote: str | None = None
    in_comment = False
    prev = ""
    for char in script:
        if in_comment:
            # The newline ends the comment and must survive: it is a place a
            # command can begin, and the pattern above looks for exactly that.
            out.append("\n" if char == "\n" else " ")
            in_comment = char != "\n"
        elif quote:
            out.append(char)
            if char == quote and prev != "\\":
                quote = None
        elif char in ("'", '"'):
            quote = char
            out.append(char)
        elif char == "#" and prev in ("", " ", "\t", "\n", ";", "&", "|", "("):
            in_comment = True
            out.append(" ")
        else:
            out.append(char)
        prev = char
    return "".join(out)


def screen(script: str) -> None:
    """Raise `Unemulatable` if running this script under the stub shell could
    touch anything real. Errs toward refusing."""
    script = strip_comments(script)
    for m in _COMMAND_WORD.finditer(script):
        word = m.group(1)
        if "/" in word:
            raise Unemulatable(
                f"calls `{word}` by path; a command with a slash in it bypasses "
                f"PATH and would really run"
            )
        if word in ("source", "."):
            raise Unemulatable("sources another file, which could be a real one")
    if _ESCAPING_REDIRECT.search(script):
        raise Unemulatable("redirects outside the scratch directory")


@dataclass(frozen=True)
class Emulation:
    """What the shell did when we made one command fail."""

    target: str
    exit_code: int
    reached: bool  # did the target actually run?

    @property
    def swallowed(self) -> bool:
        """The step stayed green although `target` failed -- and `target` really
        did run, so the green is not merely vacuous."""
        return self.exit_code == 0 and self.reached


def _run(script: str, argv: tuple[str, ...], target: str, timeout: float) -> tuple[int, list[str]]:
    """Run `script` under `argv`, with `target` stubbed to fail and every other
    external command stubbed to succeed. Returns (exit code, commands reached)."""
    with tempfile.TemporaryDirectory(prefix="cialibi-") as tmp:
        scratch = Path(tmp)
        log = scratch / "commands.log"
        log.touch()
        path = scratch / "step.sh"
        path.write_text(PRELUDE + script)

        env = {
            # A directory that does not exist. Not unset: an unset PATH makes
            # bash fall back to a compiled-in default that contains /usr/bin,
            # which would defeat the entire mechanism. Not empty either -- see
            # STUB_PATH above; bash 5.2 skips the handler entirely for that.
            "PATH": STUB_PATH,
            "HOME": str(scratch),
            "CIALIBI_LOG": str(log),
            "CIALIBI_TARGET": target,
            # bash reads this file at startup even non-interactively.
            "BASH_ENV": "",
            "ENV": "",
        }
        # The child's PATH points nowhere, so we must hand the kernel an
        # absolute path to bash itself -- resolved here, in the parent, where
        # PATH still exists. (The irony of the tool failing to find its own
        # shell because it broke the PATH is noted.)
        binary = shutil.which(argv[0])
        if binary is None:
            raise Unemulatable(f"`{argv[0]}` is not installed on this machine")

        try:
            proc = subprocess.run(
                [binary, *argv[1:], str(path)],
                cwd=scratch,
                env=env,
                capture_output=True,
                timeout=timeout,
            )
            code = proc.returncode
        except subprocess.TimeoutExpired:
            raise Unemulatable(f"the script did not finish in {timeout:g}s")

        reached = log.read_text().split()
        return code, reached


def emulate(script: str, shell: str | None, timeout: float = 5.0) -> list[Emulation]:
    """Find every command in `script` whose failure the step would swallow.

    Raises `Unemulatable` when we cannot honestly say -- which is a result, not
    an error, and the caller prints it.
    """
    argv = EMULATED.get(shell)
    if argv is None:
        raise Unemulatable(NOT_EMULATED_REASON.get(shell or "", f"shell `{shell}` is not emulated"))

    screen(script)

    # Pass 0: the baseline. Everything succeeds; nothing is targeted. The script
    # must end green -- otherwise the stubs have broken it (a script that reads
    # the output of a command it no longer really runs, say) and every later
    # conclusion would be drawn from a script that was already failing for a
    # reason of our own making. This is the check that kills the false
    # positives, and it is the reason the tool can be trusted at all.
    baseline, commands = _run(script, argv, target="", timeout=timeout)
    if baseline != 0:
        raise Unemulatable(
            f"the step does not pass even when every command succeeds "
            f"(exit {baseline}); the stubs changed its behaviour, so nothing can "
            f"be concluded"
        )
    if not commands:
        raise Unemulatable("the step runs no external command")

    # Pass 1..n: make one command fail, everything else succeed, look at the
    # exit code. Nothing here is inferred. The shell is asked and the shell
    # answers.
    out = []
    for target in sorted(set(commands)):
        code, reached = _run(script, argv, target=target, timeout=timeout)
        out.append(Emulation(target=target, exit_code=code, reached=target in reached))
    return out


def repro(script: str, shell: str | None, target: str) -> str:
    """The command a sceptic can paste into a terminal to check us.

    A heredoc, not a `-c` one-liner with the newlines squeezed out: a step may
    contain an `if` or a loop, and a reproduction command that only works for
    single-line scripts would be a claim this project exists to punish.

    And bash is named by its absolute path, because `PATH=… bash` does not work:
    the assignment takes effect *before* the command search, so the shell would
    fail to find the very shell it is being asked to run. The first version of
    this function printed `PATH= bash -e`, which is a transcript that has never
    been run by anybody -- the exact failure this project is about, committed by
    this project, in the line it offers as proof. It is now a test.

    The printed PATH is `STUB_PATH`, and it is the same string the emulator
    really uses. It was `PATH=` here for the same reason it was `PATH=` there,
    and pasting that into bash 5.2 would have produced a different exit code
    from the one being claimed -- a reproduction that disproves the finding.
    """
    argv = EMULATED[shell]
    binary = shutil.which(argv[0]) or argv[0]
    invocation = " ".join([binary, *argv[1:]])
    handler = f'command_not_found_handle() {{ [ "$1" = {target} ] && return 1; return 0; }}'
    return "\n".join(
        [
            f"PATH={STUB_PATH} {invocation} <<'EOF'; echo \"exit=$?\"",
            handler,
            script.strip(),
            "EOF",
        ]
    )
