"""Select and apply at most one verified proof PR action (merge or FAULT retry).

Runs inside the separate `.github/workflows/land-proof.yml` workflow so the kernel
checking workflow (`authoritative.yml`) remains strictly read-only. Never checks out
or executes contributor code. Standard library only.
"""

import argparse
import json
import os
import re
import sys
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

API_ORIGIN = "https://api.github.com"
USER_AGENT = "PEqualBQP-Land/1"
CONTEXT = "PEqualBQP / Lean kernel"
WORKFLOW_PATH = ".github/workflows/authoritative.yml"
BOT_LOGIN = "github-actions[bot]"
MAX_FAULT_ATTEMPTS = 3
MAX_PAGES = 20
MAX_BODY_BYTES = 2 * 1024 * 1024

PROOF_PATH_RE = re.compile(
    r"lean/PEqualBQP/Outside/(?:L_[a-z0-9_]+|R_[a-z0-9_]+_[1-9][0-9]{0,2})\.lean"
)
SHA_RE = re.compile(r"[0-9a-f]{40}")
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
BRANCH_RE = re.compile(r"[A-Za-z0-9._/-]{1,128}")
NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


class GitHubAPIError(RuntimeError):
    def __init__(self, status, path):
        self.status = status
        self.path = path
        super().__init__(f"GitHub API {path} answered HTTP {status}")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def make_client(token):
    if not token or not re.fullmatch(r"[A-Za-z0-9_.-]{10,4096}", token):
        raise ValueError("GH_TOKEN is missing or malformed")
    opener = build_opener(_NoRedirect())

    def call(path, *, method="GET", body=None, paginate=False, items_key=None):
        def fetch_one(url):
            headers = {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": USER_AGENT,
            }
            data = None
            if body is not None:
                data = json.dumps(body, separators=(",", ":")).encode("utf-8")
                headers["Content-Type"] = "application/json"
            req = Request(url, data=data, headers=headers, method=method)
            req.add_unredirected_header("Authorization", "Bearer " + token)
            try:
                try:
                    resp = opener.open(req, timeout=30)
                except HTTPError as exc:
                    resp = exc
                with resp:
                    status = resp.status
                    link = resp.headers.get("Link") or ""
                    raw = resp.read(MAX_BODY_BYTES + 1)
            except (OSError, URLError, HTTPException) as exc:
                raise RuntimeError(f"GitHub API request failed for {path}") from exc
            if len(raw) > MAX_BODY_BYTES:
                raise RuntimeError(f"GitHub API response exceeded limit for {path}")
            if not 200 <= status < 300:
                raise GitHubAPIError(status, path)
            parsed = json.loads(raw.decode("utf-8")) if raw.strip() else None
            return parsed, link

        url = f"{API_ORIGIN}/{path.lstrip('/')}"
        if not paginate:
            parsed, _ = fetch_one(url)
            return parsed

        collected = []
        for _ in range(MAX_PAGES):
            parsed, link = fetch_one(url)
            if items_key is not None:
                if not isinstance(parsed, dict) or not isinstance(parsed.get(items_key), list):
                    raise RuntimeError(f"unexpected paginated object for {path}")
                collected.extend(parsed[items_key])
            else:
                if not isinstance(parsed, list):
                    raise RuntimeError(f"unexpected paginated list for {path}")
                collected.extend(parsed)
            match = NEXT_LINK_RE.search(link)
            if not match:
                return collected
            next_url = match.group(1)
            if not next_url.startswith(API_ORIGIN + "/"):
                raise RuntimeError("refusing pagination link outside api.github.com")
            url = next_url
        raise RuntimeError(f"pagination limit exceeded for {path}")

    return call


def _valid_repo(repo):
    if not isinstance(repo, str) or not REPO_RE.fullmatch(repo):
        raise ValueError("GITHUB_REPOSITORY must be owner/name")
    return repo


def _valid_branch(branch):
    if not isinstance(branch, str) or not BRANCH_RE.fullmatch(branch) or ".." in branch:
        raise ValueError("invalid default branch name")
    return branch


def _valid_sha(value):
    return isinstance(value, str) and SHA_RE.fullmatch(value) is not None


def _run_id_from_url(repo, target_url):
    pattern = re.escape(f"https://github.com/{repo}/actions/runs/") + r"([1-9][0-9]{0,18})"
    match = re.fullmatch(pattern, target_url or "")
    return int(match.group(1)) if match else None


def _single_added_proof_path(files):
    if not isinstance(files, list) or len(files) != 1:
        return None
    entry = files[0]
    if not isinstance(entry, dict) or entry.get("status") != "added":
        return None
    filename = entry.get("filename")
    if not isinstance(filename, str) or not PROOF_PATH_RE.fullmatch(filename):
        return None
    return filename


def _latest_kernel_status(statuses):
    if not isinstance(statuses, list):
        return None
    return next((s for s in statuses if isinstance(s, dict) and s.get("context") == CONTEXT), None)


def _job_succeeded(jobs, name):
    return any(
        isinstance(j, dict)
        and j.get("name") == name
        and j.get("status") == "completed"
        and j.get("conclusion") == "success"
        for j in jobs
    )


def evaluate_pr(gh, repo, branch, base_tip, number, *, desk_enabled):
    """Return a single validated action dict for PR `number`, or None."""
    root = f"repos/{repo}"
    pr = gh(f"{root}/pulls/{number}")
    if not isinstance(pr, dict):
        return None
    base_info = pr.get("base") or {}
    head_info = pr.get("head") or {}
    base_repo = (base_info.get("repo") or {}).get("full_name") or ""
    base_sha = base_info.get("sha")
    head_sha = head_info.get("sha")
    if (
        pr.get("state") != "open"
        or pr.get("draft") is not False
        or pr.get("changed_files") != 1
        or base_info.get("ref") != branch
        or base_repo.lower() != repo.lower()
        or not _valid_sha(base_sha)
        or not _valid_sha(head_sha)
    ):
        return None

    files = gh(f"{root}/pulls/{number}/files?per_page=100", paginate=True)
    proof_path = _single_added_proof_path(files)
    if proof_path is None:
        return None

    statuses = gh(f"{root}/commits/{head_sha}/statuses?per_page=100", paginate=True)
    status = _latest_kernel_status(statuses)
    if not status or (status.get("creator") or {}).get("login") != BOT_LOGIN:
        return None
    run_id = _run_id_from_url(repo, status.get("target_url"))
    if run_id is None:
        return None

    run = gh(f"{root}/actions/runs/{run_id}")
    if (
        not isinstance(run, dict)
        or run.get("path") != WORKFLOW_PATH
        or run.get("event") != "pull_request_target"
        or run.get("status") != "completed"
    ):
        return None

    state = status.get("state")
    if (
        state == "success"
        and run.get("conclusion") == "success"
        and pr.get("mergeable_state") == "clean"
        and base_sha == base_tip
    ):
        jobs = gh(f"{root}/actions/runs/{run_id}/jobs?per_page=100", paginate=True, items_key="jobs")
        if not (_job_succeeded(jobs, "judge") and _job_succeeded(jobs, "report")):
            return None
        if desk_enabled and not _job_succeeded(jobs, "desk-accepted"):
            return None
        comparison = gh(f"{root}/compare/{base_sha}...{head_sha}")
        if (
            not isinstance(comparison, dict)
            or comparison.get("status") != "ahead"
            or _single_added_proof_path(comparison.get("files")) != proof_path
        ):
            return None
        return {
            "action": "merge",
            "pr": number,
            "head": head_sha,
            "base": base_sha,
            "run_id": run_id,
            "path": proof_path,
        }

    description = status.get("description") or ""
    attempt = run.get("run_attempt")
    if (
        state == "error"
        and description.startswith("FAULT")
        and run.get("conclusion") == "failure"
        and type(attempt) is int
        and 1 <= attempt < MAX_FAULT_ATTEMPTS
    ):
        jobs = gh(f"{root}/actions/runs/{run_id}/jobs?per_page=100", paginate=True, items_key="jobs")
        if not _job_succeeded(jobs, "pending"):
            return None
        return {
            "action": "retry",
            "pr": number,
            "head": head_sha,
            "base": base_sha,
            "run_id": run_id,
            "path": proof_path,
            "attempt": attempt,
        }

    return None


def select_action(gh, repo, *, desk_enabled, target_pr=None):
    """Inspect open proof PRs in creation order and pick at most one action."""
    repo = _valid_repo(repo)
    root = f"repos/{repo}"
    branch = _valid_branch(gh(root).get("default_branch"))
    ref_obj = gh(f"{root}/git/ref/heads/{quote(branch, safe='')}")
    base_tip = (ref_obj.get("object") or {}).get("sha")
    if not _valid_sha(base_tip):
        raise ValueError("invalid default branch tip SHA")

    if target_pr is not None:
        numbers = [target_pr]
    else:
        items = gh(
            f"{root}/pulls?state=open&sort=created&direction=asc&per_page=100&base={quote(branch, safe='')}",
            paginate=True,
        )
        numbers = [
            item["number"]
            for item in items
            if isinstance(item, dict) and type(item.get("number")) is int and item["number"] > 0
        ]

    for number in numbers:
        plan = evaluate_pr(gh, repo, branch, base_tip, number, desk_enabled=desk_enabled)
        if plan is not None:
            return plan
    return {"action": "none"}


def validate_plan(plan):
    if not isinstance(plan, dict):
        raise ValueError("plan must be an object")
    action = plan.get("action")
    if action not in ("merge", "retry"):
        raise ValueError("unsupported action")
    pr = plan.get("pr")
    run_id = plan.get("run_id")
    head = plan.get("head")
    base = plan.get("base")
    path = plan.get("path")
    if type(pr) is not int or pr <= 0:
        raise ValueError("invalid pr number")
    if type(run_id) is not int or run_id <= 0:
        raise ValueError("invalid run_id")
    if not _valid_sha(head) or not _valid_sha(base):
        raise ValueError("invalid commit SHA in plan")
    if not isinstance(path, str) or not PROOF_PATH_RE.fullmatch(path):
        raise ValueError("invalid proof path in plan")
    validated = {
        "action": action,
        "pr": pr,
        "head": head,
        "base": base,
        "run_id": run_id,
        "path": path,
    }
    if action == "retry" and "attempt" in plan:
        attempt = plan["attempt"]
        if type(attempt) is not int or not (1 <= attempt < MAX_FAULT_ATTEMPTS):
            raise ValueError("invalid attempt number in plan")
        validated["attempt"] = attempt
    return validated


def _require_strict_protection(protected):
    checks = (protected or {}).get("required_status_checks") or {}
    contexts = checks.get("contexts") or []
    enforce_admins = ((protected or {}).get("enforce_admins") or {}).get("enabled")
    if not (checks.get("strict") is True and CONTEXT in contexts and enforce_admins is True):
        raise ValueError(
            "auto-land requires strict, admin-enforced 'PEqualBQP / Lean kernel' status protection"
        )


def apply_action(gh, repo, plan):
    """Re-verify safety invariants with the scoped Landing App token and execute one action."""
    repo = _valid_repo(repo)
    plan = validate_plan(plan)
    root = f"repos/{repo}"
    action = plan["action"]
    number = plan["pr"]
    run_id = plan["run_id"]

    if action == "merge":
        branch = _valid_branch(gh(root).get("default_branch"))
        protected = gh(f"{root}/branches/{quote(branch, safe='')}/protection")
        _require_strict_protection(protected)

        live_tip = (gh(f"{root}/git/ref/heads/{quote(branch, safe='')}").get("object") or {}).get("sha")
        if live_tip != plan["base"]:
            return {**plan, "applied": False, "reason": "base_moved"}

        pr = gh(f"{root}/pulls/{number}")
        base_info = (pr or {}).get("base") or {}
        head_info = (pr or {}).get("head") or {}
        if (
            not isinstance(pr, dict)
            or pr.get("state") != "open"
            or pr.get("draft") is not False
            or pr.get("changed_files") != 1
            or base_info.get("ref") != branch
            or base_info.get("sha") != plan["base"]
            or head_info.get("sha") != plan["head"]
            or pr.get("mergeable_state") != "clean"
        ):
            return {**plan, "applied": False, "reason": "pr_changed"}

        files = gh(f"{root}/pulls/{number}/files?per_page=100", paginate=True)
        if _single_added_proof_path(files) != plan["path"]:
            return {**plan, "applied": False, "reason": "files_changed"}

        statuses = gh(f"{root}/commits/{plan['head']}/statuses?per_page=100", paginate=True)
        status = _latest_kernel_status(statuses)
        if (
            not status
            or status.get("state") != "success"
            or (status.get("creator") or {}).get("login") != BOT_LOGIN
            or _run_id_from_url(repo, status.get("target_url")) != run_id
        ):
            return {**plan, "applied": False, "reason": "status_changed"}

        try:
            answer = gh(
                f"{root}/pulls/{number}/merge",
                method="PUT",
                body={"sha": plan["head"], "merge_method": "merge"},
            )
        except GitHubAPIError as exc:
            if exc.status in (405, 409):
                return {**plan, "applied": False, "reason": f"merge_conflict_http_{exc.status}"}
            raise
        if not isinstance(answer, dict) or answer.get("merged") is not True:
            raise RuntimeError("GitHub did not confirm merge")
        return {**plan, "applied": True, "merge_sha": answer.get("sha")}

    # action == "retry" (App token carries actions: write only)
    run = gh(f"{root}/actions/runs/{run_id}")
    attempt = (run or {}).get("run_attempt")
    if (
        not isinstance(run, dict)
        or run.get("path") != WORKFLOW_PATH
        or run.get("event") != "pull_request_target"
        or run.get("status") != "completed"
        or run.get("conclusion") != "failure"
        or type(attempt) is not int
        or not (1 <= attempt < MAX_FAULT_ATTEMPTS)
    ):
        return {**plan, "applied": False, "reason": "run_changed"}

    gh(f"{root}/actions/runs/{run_id}/rerun-failed-jobs", method="POST", body={})
    return {**plan, "applied": True, "attempt": attempt}


def _write_github_output(output_path, plan):
    fields = ["action", "pr", "head", "base", "run_id", "path", "attempt"]
    lines = []
    for key in fields:
        raw = "" if plan.get(key) is None else str(plan[key])
        if "\n" in raw or "\r" in raw:
            raise ValueError(f"unsafe newline in output field {key}")
        lines.append(f"{key}={raw}\n")
    with open(output_path, "a", encoding="ascii") as handle:
        handle.writelines(lines)


def _parse_optional_uint(raw, *, max_digits, label):
    text = (raw or "").strip()
    if not text:
        return None
    if not re.fullmatch(rf"[1-9][0-9]{{0,{max_digits - 1}}}", text):
        raise ValueError(f"{label} input must be a positive integer")
    return int(text)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sel = sub.add_parser("select", help="Read-only queue inspection")
    p_sel.add_argument("--pr", default=os.environ.get("LAND_PR", ""))
    p_sel.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT", ""))

    sub.add_parser("apply", help="Execute a previously validated single action from env")

    args = parser.parse_args(argv)
    repo = _valid_repo(os.environ.get("GITHUB_REPOSITORY", ""))
    gh = make_client(os.environ.get("GH_TOKEN", ""))

    if args.cmd == "select":
        desk_enabled = bool((os.environ.get("PBQP_DESK_URL") or "").strip())
        target_pr = _parse_optional_uint(args.pr, max_digits=9, label="pr")
        plan = select_action(gh, repo, desk_enabled=desk_enabled, target_pr=target_pr)
        if args.github_output:
            _write_github_output(args.github_output, plan)
        print(json.dumps(plan, sort_keys=True))
        return 0

    plan = {
        "action": os.environ.get("PLAN_ACTION", ""),
        "pr": _parse_optional_uint(os.environ.get("PLAN_PR", ""), max_digits=9, label="pr"),
        "head": os.environ.get("PLAN_HEAD", ""),
        "base": os.environ.get("PLAN_BASE", ""),
        "run_id": _parse_optional_uint(os.environ.get("PLAN_RUN_ID", ""), max_digits=19, label="run_id"),
        "path": os.environ.get("PLAN_PATH", ""),
    }
    if os.environ.get("PLAN_ATTEMPT", "").strip():
        plan["attempt"] = _parse_optional_uint(os.environ["PLAN_ATTEMPT"], max_digits=3, label="attempt")
    result = apply_action(gh, repo, plan)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
