"""Operator's proof queue. Preview by default. With --apply perform at most one GitHub action."""

import argparse
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from urllib.parse import quote

CONTEXT = "PEqualBQP / Lean kernel"
WORKFLOW = ".github/workflows/authoritative.yml"
PATH = re.compile(
    r"lean/PEqualBQP/Outside/(?:L_[a-z0-9_]+|R_[a-z0-9_]+_[1-9][0-9]{0,2})\.lean"
)


def api(path, *, pages=False, method=None, body=None):
    args = ["gh", "api", "--hostname", "github.com", path]
    if pages:
        args.extend(["--paginate", "--slurp"])
    if method:
        args.extend(["--method", method])
    if body is not None:
        args.extend(["--input", "-"])
    raw = subprocess.check_output(
        args, input=json.dumps(body).encode() if body is not None else None
    )
    data = json.loads(raw) if raw.strip() else None
    return [r for page in data for r in page] if pages else data


def candidate(c, gh, repo, branch, season_start, item):
    number = item["number"]
    root = f"repos/{repo}"
    pr = gh(f"{root}/pulls/{number}")
    if (
        pr["state"] != "open"
        or pr["draft"]
        or pr["changed_files"] != 1
        or pr["base"]["ref"] != branch
        or pr["base"]["repo"]["full_name"].lower() != repo.lower()
        or datetime.fromisoformat(pr["created_at"].replace("Z", "+00:00")).timestamp()
        < season_start
    ):
        return None
    head, base, actor = pr["head"]["sha"], pr["base"]["sha"], pr["user"]["id"]
    statuses = gh(f"{root}/commits/{head}/statuses?per_page=100", pages=True)
    status = next((s for s in statuses if s["context"] == CONTEXT), None)
    if not status or status["creator"]["login"] != "github-actions[bot]":
        return None
    url = re.fullmatch(
        re.escape(f"https://github.com/{repo}/actions/runs/") + r"([1-9][0-9]*)(?:/attempts/[1-9][0-9]*)?",
        status.get("target_url") or "",
    )
    if not url:
        return None
    run_id = int(url[1])
    if c.execute(
        "SELECT 1 FROM receipt_disputes WHERE pr=? AND (kind='merged' OR (head=? AND base=?))",
        (number, head, base),
    ).fetchone():
        return None
    if (
        status["state"] == "success"
        and pr.get("mergeable") is not False
        and pr.get("mergeable_state") in ("clean", "unstable")
    ):
        proof = c.execute(
            "SELECT payload FROM receipts WHERE pr=? AND head=? AND base=? AND kind='accepted'",
            (number, head, base),
        ).fetchone()
        if not proof:
            return None
        verified = json.loads(proof[0])
        if verified["actor_id"] != actor or not PATH.fullmatch(verified["path"]):
            return None
        if (
            verified["run_id"] != run_id
            and not c.execute(
                "SELECT 1 FROM acceptance_runs WHERE pr=? AND head=? AND base=? AND run_id=?",
                (number, head, base, run_id),
            ).fetchone()
        ):
            return None
        # GitHub performs the final head check in the merge request. Strict required checks
        # on the destination guard the interval between checking base and submitting the merge.
        protected = gh(f"{root}/branches/{quote(branch, safe='')}/protection")
        checks = protected.get("required_status_checks") or {}
        if not (
            checks.get("strict")
            and CONTEXT in checks.get("contexts", [])
            and (protected.get("enforce_admins") or {}).get("enabled")
        ):
            raise ValueError(
                "proof queue requires enforced, up-to-date kernel status on the default branch"
            )
        if gh(f"{root}/git/ref/heads/{branch}")["object"]["sha"] != base:
            return None
        return (
            "merge",
            number,
            run_id,
            "PUT",
            f"{root}/pulls/{number}/merge",
            {"sha": head, "merge_method": "merge"},
        )
    if status["state"] != "error" or not (status.get("description") or "").startswith(
        "FAULT"
    ):
        return None
    # Only retry runs independently witnessed for this PR/head. Never rerun a maintainer's
    # unrelated job because a status happens to link it. A repeat failure gets operator review.
    if not c.execute(
        "SELECT 1 FROM pr_activity WHERE pr=? AND head=? AND run_id=? AND kind='seen'",
        (number, head, run_id),
    ).fetchone():
        return None
    files = gh(f"{root}/pulls/{number}/files")
    if (
        len(files) != 1
        or files[0]["status"] != "added"
        or not PATH.fullmatch(files[0]["filename"])
    ):
        return None
    run = gh(f"{root}/actions/runs/{run_id}")
    if (
        run["path"] != WORKFLOW
        or run["event"] != "pull_request_target"
        or run["status"] != "completed"
        or run["conclusion"] != "failure"
        or run["run_attempt"] >= 3
    ):
        return None
    return (
        "retry",
        number,
        run_id,
        "POST",
        f"{root}/actions/runs/{run_id}/rerun-failed-jobs",
        None,
    )


def cycle(c, gh, apply):
    repo, started = c.execute("SELECT repo,starts_at FROM season WHERE id=1").fetchone()
    root = f"repos/{repo}"
    branch = gh(root)["default_branch"]
    items = gh(
        f"{root}/pulls?state=open&sort=created&direction=asc&per_page=100&base={quote(branch, safe='')}",
        pages=True,
    )
    for item in items:
        action = candidate(c, gh, repo, branch, started, item)
        if action:
            verb, number, run, method, path, body = action
            if apply:
                answer = gh(path, method=method, body=body)
                if verb == "merge" and (not answer or answer.get("merged") is not True):
                    raise ValueError("GitHub did not confirm the merge")
            return dict(action=verb, pr=number, run=run, applied=apply)
    return dict(action=None, applied=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    db = Path(os.environ["PBQP_DESK_DB"]).resolve(strict=True)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as c:
        print(json.dumps(cycle(c, api, args.apply)))


if __name__ == "__main__":
    main()
