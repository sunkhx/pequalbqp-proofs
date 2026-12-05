"""Sign a base-verified verdict or a first-parent merge observation, never PR instructions."""
from datetime import datetime
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit


def merged_proof(merge):
    """Inspect Git objects only. No checkout, text conversion, or execution of merged files."""
    if not re.fullmatch(r"[0-9a-f]{40}", merge):
        raise ValueError("invalid merge commit")
    def git(*args):
        return subprocess.check_output(["git", *args])

    base = git("rev-parse", "--verify", merge + "^1").decode().strip()
    diff = git("diff-tree", "--raw", "--no-abbrev", "--no-renames", "-r", "-z", base, merge, "--")
    # Exactly one added/modified ordinary proof blob; reject mode changes, links and other paths.
    match = re.fullmatch(rb":(?:000000|100644) 100644 [0-9a-f]{40} ([0-9a-f]{40}) [AM]\0"
                         rb"(lean/PEqualBQP/Outside/(?:L_[a-z0-9_]+|R_[a-z0-9_]+_[1-9][0-9]{0,2})\.lean)\0", diff)
    if not match or int(git("cat-file", "-s", match[1])) > 512 * 1024:
        return None
    return dict(base=base, path=match[2].decode(), sha256=hashlib.sha256(git("cat-file", "blob", match[1])).hexdigest())


def epoch(value):
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())


def receipt(kind, event, env):
    pr = event["pull_request"]
    if pr["base"]["ref"] != event["repository"]["default_branch"]:
        raise ValueError("not the default branch")
    common = dict(kind=kind, repo=event["repository"]["full_name"], pr=event["number"], head=pr["head"]["sha"],
                  actor_id=pr["user"]["id"], login=pr["user"]["login"], run_id=int(env["GITHUB_RUN_ID"]))
    if kind == "accepted" and event["action"] != "closed":
        proof = dict(unit=env["UNIT"], path=env["PROOF_PATH"], sha256=env["PROOF_SHA256"],
                     statement_sha256=env["STATEMENT_SHA256"])
        if not all(proof.values()) or not all(re.fullmatch(r"[0-9a-f]{64}", proof[k]) for k in ("sha256", "statement_sha256")):
            raise ValueError("missing or invalid intake metadata")
        return dict(common, base=pr["base"]["sha"], head_seen_at=epoch(pr["updated_at"]), **proof)
    if kind != "merged" or event["action"] != "closed" or pr["merged"] is not True:
        raise ValueError("unexpected event for Desk receipt")
    proof = merged_proof(pr["merge_commit_sha"])
    if proof is None:
        return None
    leases = re.findall(r"^Lease: ([0-9a-f]{32})$", (pr["body"] or "").replace("\r\n", "\n"), re.M)
    return dict(common, **proof, merge_sha=pr["merge_commit_sha"], opened_at=epoch(pr["created_at"]),
                merged_at=epoch(pr["merged_at"]), lease_id=leases[0] if len(leases) == 1 else None)


def deliver(url, key, payload):
    dest = urlsplit(url)
    if dest.scheme != "https" or not dest.hostname or dest.username is not None or dest.query or dest.fragment:
        raise ValueError("PBQP_DESK_URL must be an HTTPS base URL without userinfo, query or fragment")
    if not key:
        raise ValueError("PBQP_DESK_RECEIPT_KEY is missing")
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    for attempt in range(3):
        timestamp = str(int(time.time()))
        signature = hmac.digest(key.encode(), timestamp.encode("ascii") + b"." + body, "sha256").hex()
        conn = http.client.HTTPSConnection(dest.hostname, dest.port, timeout=10)
        try:
            # http.client never follows redirects. Do not log headers, body, or response text.
            conn.request("POST", dest.path.rstrip("/") + "/desk/receipts", body,
                         {"Content-Type": "application/json", "X-PBQP-Timestamp": timestamp,
                          "X-PBQP-Signature": "sha256=" + signature})
            status = conn.getresponse().status
            if 200 <= status < 300:
                return
            reason = f"HTTP {status}"
            retry = status in (408, 429) or 500 <= status < 600
        except (OSError, http.client.HTTPException) as exc:
            reason, retry = type(exc).__name__, True
        finally:
            conn.close()
        if not retry or attempt == 2:
            raise RuntimeError(f"Desk receipt failed ({reason}); rerun this job after recovery")
        print(f"Desk receipt failed ({reason}); retrying", file=sys.stderr)
        time.sleep(2 ** attempt)


def main():
    url = os.environ.get("PBQP_DESK_URL")
    if not url:
        return
    key = os.environ.pop("PBQP_DESK_RECEIPT_KEY", "")  # Do not pass the key to Git subprocesses.
    data = receipt(sys.argv[1], json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes()), os.environ)
    if data is None:
        print("Not a single-proof merge; no receipt due.")
        return
    deliver(url, key, data)
    print(f"Desk acknowledged the {data['kind']} receipt for PR #{data['pr']}.")


if __name__ == "__main__":
    main()
