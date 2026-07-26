#!/usr/bin/env python3
"""Corpus definition and workflow-file retrieval for the ci-alibi field measurement.

Three phases, deliberately separate commands, because the rule of this
measurement is that the corpus is fixed before anything is measured:

    harvest.py corpus   define + freeze corpus.json      (search API)
    harvest.py fetch    download the workflow files      (contents API)
    harvest.py own      the same for @Wasserpuncher       (both)

`corpus.json` is written exactly once. If it already exists, `corpus` refuses
to run again; there is no code path in this file that edits it afterwards.

All GitHub access is read-only `gh api`. No clones.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CORPUS = ROOT / "corpus.json"
OWN_CORPUS = ROOT / "own-corpus.json"
WF_ROOT = ROOT / "workflows"
OWN_WF_ROOT = ROOT / "workflows-own"
LOG_DIR = ROOT / "logs"

LANGUAGES = ["python", "javascript", "go", "rust", "java"]
TARGET_PER_LANGUAGE = int(os.environ.get("CIALIBI_TARGET_PER_LANG", "100"))
#: How deep down the star ranking we are willing to walk to fill a language.
#: Recorded in the corpus so the reader can see the search was not open-ended.
MAX_CANDIDATES_PER_LANGUAGE = 300
#: Workflow files retrieved per repository. Repos above this are recorded as
#: truncated so the number is never silently hidden.
MAX_FILES_PER_REPO = 40

WF_DIR = ".github/workflows"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(f"[{now()}] {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# gh plumbing
# ---------------------------------------------------------------------------


class GhError(Exception):
    def __init__(self, status: int | None, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def gh(args: list[str], *, timeout: int = 60) -> str:
    proc = subprocess.run(
        ["gh", *args], capture_output=True, text=True, timeout=timeout
    )
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        status = None
        for code in (404, 403, 451, 409, 502, 500):
            if f"HTTP {code}" in err:
                status = code
                break
        raise GhError(status, err[:400])
    return proc.stdout


def gh_json(args: list[str], *, timeout: int = 60):
    return json.loads(gh(args, timeout=timeout))


def rate(resource: str) -> tuple[int, int]:
    """(remaining, reset_epoch) for a rate-limit resource. Costs nothing."""
    d = gh_json(["api", "rate_limit"])["resources"][resource]
    return d["remaining"], d["reset"]


def wait_for(resource: str, floor: int) -> None:
    """Block until `resource` has more than `floor` requests left."""
    remaining, reset = rate(resource)
    while remaining <= floor:
        nap = max(2, reset - int(time.time()) + 3)
        log(f"rate limit {resource}: {remaining} left, sleeping {nap}s")
        time.sleep(nap)
        remaining, reset = rate(resource)


# ---------------------------------------------------------------------------
# Phase 1 -- the corpus
# ---------------------------------------------------------------------------


def search_candidates(language: str) -> list[dict]:
    """Most-starred public repos for one language, in rank order."""
    out: list[dict] = []
    per_page = 100
    pages = (MAX_CANDIDATES_PER_LANGUAGE + per_page - 1) // per_page
    for page in range(1, pages + 1):
        wait_for("search", floor=2)
        data = gh_json(
            [
                "api", "-X", "GET", "search/repositories",
                "-f", f"q=language:{language} stars:>1000",
                "-f", "sort=stars", "-f", "order=desc",
                "-f", f"per_page={per_page}", "-f", f"page={page}",
            ]
        )
        items = data.get("items", [])
        out.extend(items)
        log(f"search {language} page {page}: {len(items)} items (total {len(out)})")
        if len(items) < per_page:
            break
        # The documented search budget is 30 requests/minute.
        time.sleep(2.5)
    return out


def list_workflow_files(full_name: str) -> list[dict] | None:
    """Entries of .github/workflows, or None when the directory does not exist."""
    try:
        entries = gh_json(["api", f"repos/{full_name}/contents/{WF_DIR}"])
    except GhError as e:
        if e.status in (404, 403, 451):
            return None
        raise
    if not isinstance(entries, list):
        return None
    files = [
        e for e in entries
        if e.get("type") == "file"
        and e.get("name", "").rsplit(".", 1)[-1].lower() in ("yml", "yaml")
    ]
    return files


def head_sha(full_name: str, branch: str) -> str | None:
    try:
        return gh_json(["api", f"repos/{full_name}/commits/{branch}"])["sha"]
    except (GhError, KeyError):
        return None


def build_corpus() -> None:
    if CORPUS.exists():
        sys.exit(f"refusing to overwrite a frozen corpus: {CORPUS}")

    started = now()
    repos: list[dict] = []
    audit: dict[str, dict] = {}

    for language in LANGUAGES:
        candidates = search_candidates(language)
        chosen: list[dict] = []
        examined = 0
        skipped_no_wf: list[str] = []
        skipped_error: list[dict] = []

        for cand in candidates:
            if len(chosen) >= TARGET_PER_LANGUAGE:
                break
            examined += 1
            full = cand["full_name"]
            wait_for("core", floor=200)
            try:
                files = list_workflow_files(full)
            except GhError as e:
                skipped_error.append({"repo": full, "status": e.status, "error": e.message})
                log(f"  {full}: ERROR {e.status}")
                continue
            if files is None:
                skipped_no_wf.append(full)
                continue
            if not files:
                # Directory exists but holds no YAML. Recorded separately: this
                # is not the same fact as "no .github/workflows".
                skipped_error.append({"repo": full, "status": "empty-workflow-dir", "error": ""})
                continue

            branch = cand.get("default_branch") or "HEAD"
            sha = head_sha(full, branch)
            truncated = len(files) > MAX_FILES_PER_REPO
            keep = sorted(files, key=lambda f: f["name"])[:MAX_FILES_PER_REPO]
            chosen.append(
                {
                    "full_name": full,
                    "stars": cand.get("stargazers_count"),
                    "language": language,
                    "rank": len(chosen) + 1,
                    "search_position": examined,
                    "default_branch": branch,
                    "head_sha": sha,
                    "workflow_files": [
                        {"name": f["name"], "path": f["path"], "blob_sha": f["sha"],
                         "size": f.get("size")}
                        for f in keep
                    ],
                    "workflow_files_total": len(files),
                    "workflow_files_truncated": truncated,
                }
            )
            if len(chosen) % 20 == 0:
                log(f"  {language}: {len(chosen)}/{TARGET_PER_LANGUAGE} "
                    f"(examined {examined})")

        repos.extend(chosen)
        audit[language] = {
            "target": TARGET_PER_LANGUAGE,
            "selected": len(chosen),
            "candidates_available": len(candidates),
            "candidates_examined": examined,
            "skipped_no_workflow_dir": len(skipped_no_wf),
            "skipped_no_workflow_dir_repos": skipped_no_wf,
            "skipped_other": len(skipped_error),
            "skipped_other_repos": skipped_error,
        }
        log(f"{language}: selected {len(chosen)}, examined {examined}, "
            f"skipped(no workflows) {len(skipped_no_wf)}, skipped(other) {len(skipped_error)}")

    doc = {
        "frozen_at": now(),
        "started_at": started,
        "query": "language:<lang> stars:>1000, sort=stars, order=desc",
        "languages": LANGUAGES,
        "target_per_language": TARGET_PER_LANGUAGE,
        "max_candidates_per_language": MAX_CANDIDATES_PER_LANGUAGE,
        "max_files_per_repo": MAX_FILES_PER_REPO,
        "selection_rule": (
            "Walk the star-ranked search results in order. Keep a repo if "
            f"{WF_DIR} exists and contains at least one .yml/.yaml file. "
            "Otherwise record it as skipped and take the next one. Stop at "
            "target_per_language."
        ),
        "selection_audit": audit,
        "repo_count": len(repos),
        "repos": repos,
    }
    CORPUS.write_text(json.dumps(doc, indent=2) + "\n")
    log(f"FROZEN {CORPUS}: {len(repos)} repos")


# ---------------------------------------------------------------------------
# Phase 2 -- retrieval
# ---------------------------------------------------------------------------


def slug(full_name: str) -> str:
    return full_name.replace("/", "__")


def fetch_file(full_name: str, path: str, ref: str, blob_sha: str | None = None) -> bytes | None:
    """One workflow file, pinned as tightly as the API allows.

    The blob SHA is the content-addressed identity of the exact bytes that were
    measured: it is stable even if the branch is force-pushed or the file is
    later edited, so a re-run either gets the same bytes or fails loudly. The
    path@ref form is only a fallback for blobs that have been garbage-collected.
    """
    if blob_sha:
        try:
            obj = gh_json(["api", f"repos/{full_name}/git/blobs/{blob_sha}"])
            if obj.get("encoding") == "base64":
                return base64.b64decode(obj["content"])
        except (GhError, KeyError, ValueError):
            pass
    try:
        obj = gh_json(["api", f"repos/{full_name}/contents/{path}?ref={ref}"])
    except GhError:
        return None
    if obj.get("encoding") != "base64" or "content" not in obj:
        return None
    try:
        return base64.b64decode(obj["content"])
    except Exception:
        return None


def _fetch_one_repo(repo: dict, dest_root: Path) -> dict:
    """All workflow files of one repository. Re-runnable: a file already on
    disk is not fetched again, so an interrupted harvest resumes."""
    full = repo["full_name"]
    ref = repo.get("head_sha") or repo.get("default_branch") or "HEAD"
    out_dir = dest_root / slug(full)
    out_dir.mkdir(parents=True, exist_ok=True)
    got, failed = [], []
    for wf in repo["workflow_files"]:
        target = out_dir / wf["name"]
        if target.exists() and target.stat().st_size > 0:
            got.append(wf["name"])
            continue
        blob = fetch_file(full, wf["path"], ref, wf.get("blob_sha"))
        if blob is None:
            failed.append(wf["name"])
            continue
        target.write_bytes(blob)
        target.chmod(0o644)
        got.append(wf["name"])
    # The container runs as a subuid that owns nothing here, so the mounted
    # directory has to be world-readable or it cannot be read at all.
    out_dir.chmod(0o755)
    return {"full_name": full, "ref": ref, "dir": str(out_dir.relative_to(ROOT)),
            "fetched": got, "failed": failed}


def fetch_corpus(corpus_path: Path, dest_root: Path, report_name: str,
                 workers: int = 8) -> None:
    """Retrieve every pinned workflow file.

    Parallel because the core limit is 5000 *per hour*, not per second: the
    serial version spent its time in `gh` process startup, not against the
    budget. Workers fetch whole repositories so the per-repo manifest stays
    coherent. The budget is checked between repositories rather than between
    files, which is why the floor is generous.
    """
    doc = json.loads(corpus_path.read_text())
    dest_root.mkdir(parents=True, exist_ok=True)
    repos = doc["repos"]
    manifest: list[dict] = []
    done = 0
    lock = threading.Lock()

    # How many files are actually missing? Without this the rate-limit guard
    # fires on a fully cached tree and blocks for a whole reset window to
    # reserve a budget it is never going to spend -- which is what
    # `reproduce-me.sh` does on a second run, and it made the script look hung.
    missing = 0
    for repo in repos:
        d = dest_root / slug(repo["full_name"])
        for wf in repo["workflow_files"]:
            t = d / wf["name"]
            if not (t.exists() and t.stat().st_size > 0):
                missing += 1
    log(f"{missing} file(s) missing of "
        f"{sum(len(r['workflow_files']) for r in repos)}; "
        f"{'fetching' if missing else 'nothing to fetch, verifying only'}")

    def task(repo: dict) -> dict:
        nonlocal done
        with lock:
            if missing and done % 40 == 0:
                rem, _ = rate("core")
                log(f"fetch {done}/{len(repos)} repos, core budget left {rem}")
                if rem < 300:
                    wait_for("core", floor=300)
        try:
            rec = _fetch_one_repo(repo, dest_root)
        except Exception as exc:
            rec = {"full_name": repo["full_name"], "ref": None, "dir": None,
                   "fetched": [], "failed": [f["name"] for f in repo["workflow_files"]],
                   "error": str(exc)[:200]}
        with lock:
            done += 1
        return rec

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for rec in pool.map(task, repos):
            manifest.append(rec)
    dest_root.chmod(0o755)
    LOG_DIR.mkdir(exist_ok=True)
    (LOG_DIR / report_name).write_text(json.dumps(manifest, indent=2) + "\n")
    total = sum(len(m["fetched"]) for m in manifest)
    bad = sum(len(m["failed"]) for m in manifest)
    log(f"fetched {total} files, {bad} failed, into {dest_root}")


# ---------------------------------------------------------------------------
# Phase 3 -- Kai's own repositories
# ---------------------------------------------------------------------------


def build_own_corpus() -> None:
    if OWN_CORPUS.exists():
        sys.exit(f"refusing to overwrite: {OWN_CORPUS}")
    rows = gh_json(
        ["repo", "list", "Wasserpuncher", "--limit", "200", "--json",
         "name,nameWithOwner,defaultBranchRef,isArchived,isFork,isPrivate,"
         "stargazerCount,primaryLanguage"]
    )
    log(f"@Wasserpuncher: {len(rows)} repositories listed")
    # The authenticated token is Wasserpuncher's own, so `gh repo list` also
    # returns private repositories. A field report must not carry private
    # workflow contents, so they are counted and then dropped.
    private = [r["nameWithOwner"] for r in rows if r.get("isPrivate")]
    rows = [r for r in rows if not r.get("isPrivate")]
    log(f"@Wasserpuncher: {len(private)} private repositories excluded, "
        f"{len(rows)} public remain")
    repos, no_wf, errors = [], [], []
    for r in rows:
        full = r["nameWithOwner"]
        branch = (r.get("defaultBranchRef") or {}).get("name") or "HEAD"
        wait_for("core", floor=100)
        try:
            files = list_workflow_files(full)
        except GhError as e:
            errors.append({"repo": full, "error": e.message})
            continue
        if not files:
            no_wf.append(full)
            continue
        sha = head_sha(full, branch)
        repos.append(
            {
                "full_name": full,
                "stars": r.get("stargazerCount"),
                "language": ((r.get("primaryLanguage") or {}) or {}).get("name"),
                "rank": len(repos) + 1,
                "default_branch": branch,
                "head_sha": sha,
                "archived": r.get("isArchived"),
                "fork": r.get("isFork"),
                "private": r.get("isPrivate"),
                "workflow_files": [
                    {"name": f["name"], "path": f["path"], "blob_sha": f["sha"],
                     "size": f.get("size")}
                    for f in sorted(files, key=lambda f: f["name"])[:MAX_FILES_PER_REPO]
                ],
                "workflow_files_total": len(files),
                "workflow_files_truncated": len(files) > MAX_FILES_PER_REPO,
            }
        )
    doc = {
        "frozen_at": now(),
        "source": "gh repo list Wasserpuncher --limit 200",
        "repos_listed": len(rows),
        "repos_with_workflows": len(repos),
        "repos_without_workflows": len(no_wf),
        "repos_without_workflows_names": no_wf,
        "errors": errors,
        "repo_count": len(repos),
        "repos": repos,
    }
    OWN_CORPUS.write_text(json.dumps(doc, indent=2) + "\n")
    log(f"FROZEN {OWN_CORPUS}: {len(repos)} repos with workflows "
        f"({len(no_wf)} without)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("phase", choices=["corpus", "fetch", "own", "own-fetch", "budget"])
    args = ap.parse_args()

    if args.phase == "budget":
        for res in ("core", "search"):
            rem, reset = rate(res)
            log(f"{res}: {rem} remaining, resets in {reset - int(time.time())}s")
    elif args.phase == "corpus":
        build_corpus()
    elif args.phase == "fetch":
        fetch_corpus(CORPUS, WF_ROOT, "fetch-manifest.json")
    elif args.phase == "own":
        build_own_corpus()
    elif args.phase == "own-fetch":
        fetch_corpus(OWN_CORPUS, OWN_WF_ROOT, "fetch-manifest-own.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
