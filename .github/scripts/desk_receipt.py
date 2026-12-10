"""Sign GitHub head observations, kernel acceptances and verified Git merge ranges."""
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


def git(*args):
    return subprocess.check_output(["git", *args])


def commit(oid):
    if not re.fullmatch(r"[0-9a-f]{40}", oid):
        raise ValueError("invalid commit ID")
    tree, *parents = git("show", "-s", "--no-show-signature", "--format=%T %P", oid, "--").decode().split()
    return tree, parents


def proof_change(parent, tip):
    diff = git("diff-tree", "--raw", "--no-abbrev", "--no-renames", "--ignore-submodules=none",
               "-r", "-z", parent, tip, "--")
    return re.fullmatch(rb":(?:000000|100644) 100644 [0-9a-f]{40} (?P<blob>[0-9a-f]{40}) (?P<op>[AM])\0"
                        rb"(?P<path>lean/PEqualBQP/Outside/(?:L_[a-z0-9_]+|R_[a-z0-9_]+_[1-9][0-9]{0,2})\.lean)\0", diff)


def proof_range(head):
    """Walk back to the addition. Every subsequent commit must edit just that regular proof."""
    trees = []
    tip = head
    path = None
    while True:
        tree, parents = commit(tip)
        if len(parents) != 1:
            return None
        parent, = parents
        change = proof_change(parent, tip)
        if not change or (path is not None and change['path'] != path):
            return None
        path = change['path']
        trees.append(tree)
        if change['op'] == b'A':
            return parent, trees
        tip = parent


def final_proof(base, tip):
    change = proof_change(base, tip)
    if not change or change['op'] != b'A' or int(git('cat-file', '-s', change['blob'])) > 512 * 1024:
        return None
    return dict(base=base, path=change['path'].decode(),
                sha256=hashlib.sha256(git('cat-file', 'blob', change['blob'])).hexdigest())


def verify_intake(base, head, proof):
    expected = dict(path=proof['path'], sha256=proof['sha256'])
    if final_proof(base, head) != dict(base=base, **expected):
        raise ValueError('Git proof disagrees with the kernel intake')
    tip, target = head, base
    depth = 0
    while len(parents := commit(tip)[1]) == 2:
        # The standalone close-event sender never imports the source tree. Only
        # this acceptance job reads a helper, from its trusted base checkout.
        if depth == 0:
            sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
            from desk.base_refresh import MAX_REFRESHES, only_other_additions
        previous, new_base = parents
        depth += 1
        if depth > MAX_REFRESHES or target != new_base:
            raise ValueError('invalid proof refresh parents or depth')
        prior_parents = commit(previous)[1]
        if len(prior_parents) == 2:
            prior_base = prior_parents[1]
        else:
            span = proof_range(previous)
            if not span:
                raise ValueError('refresh must preserve an original linear proof submission')
            prior_base = span[0]
        if (final_proof(prior_base, previous) != dict(base=prior_base, **expected)
                or not only_other_additions(git, prior_base, new_base, proof['path'])):
            raise ValueError('refresh changed proof bytes or a frozen base input')
        tip, target = previous, prior_base
    span = proof_range(tip)
    if not span or span[0] != target:
        raise ValueError('Desk requires a linear proof addition and edits directly on the verified base')
    return dict(head=tip, base=target) if depth else None


def needs_range(merge):
    _, parents = commit(merge)
    if len(parents) != 1:
        return False
    change = proof_change(parents[0], merge)
    return bool(change and change['op'] == b'M')


def merged_proof(merge, head):
    """GitHub identifies both tips. Derive the pre-merge base from objects, never the close payload."""
    _, parents = commit(merge)
    if len(parents) == 2 and parents[1] == head:
        # Record what landed even if conflict resolution changed the kernel-checked bytes.
        return final_proof(parents[0], merge)
    if len(parents) != 1:
        return None
    single = final_proof(parents[0], merge)
    if single or not needs_range(merge):  # Squash or unrelated maintenance needs only the first parent.
        return single
    span = proof_range(head)
    if not span:
        return None
    base, trees = span
    tip = merge
    for index, expected in enumerate(trees):
        tree, parents = commit(tip)
        if len(parents) != 1 or (index > 0 and tree != expected):
            return None
        tip, = parents
    if tip != base:
        return None
    # All intermediate trees match. Inspect the full landed delta, including the final edit.
    # A different final digest/path is signed as observed so the ledger can retain the conflict.
    return final_proof(base, merge)


def epoch(value):
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())


def lease_id(pr):
    leases = re.findall(r"^Lease: ([0-9a-f]{32})$", (pr['body'] or '').replace('\r\n', '\n'), re.M)
    return leases[0] if len(leases) == 1 else None


def pending(pr):
    lease = lease_id(pr)
    if lease is None:
        return None
    try:
        base, head = pr['base']['sha'], pr['head']['sha']
        if subprocess.run(['git', 'merge-base', '--is-ancestor', base, head]).returncode != 0:
            return None
        change = proof_change(base, head)
    except subprocess.CalledProcessError:
        print('Optional proof trees unavailable; sending the head witness alone.', file=sys.stderr)
        return None
    if change and change['op'] == b'A' and change['path'].split(b'/')[-1].startswith(b'L_'):
        return dict(path=change['path'].decode(), lease_id=lease, opened_at=epoch(pr['created_at']))
    return None


def receipt(kind, event, env):
    pr = event["pull_request"]
    if pr["base"]["ref"] != event["repository"]["default_branch"]:
        raise ValueError("not the default branch")
    common = dict(kind=kind, repo=event["repository"]["full_name"], pr=event["number"], head=pr["head"]["sha"],
                  actor_id=pr["user"]["id"], login=pr["user"]["login"], run_id=int(env["GITHUB_RUN_ID"]))
    action = event['action']
    if kind == 'seen' and action in ('opened', 'synchronize'):
        data = dict(common, seen_at=epoch(pr['created_at'] if action == 'opened' else pr['updated_at']))
        if lid := lease_id(pr):
            # GitHub supplied the immutable refs and PR author; user text alone
            # cannot establish a submission, its time, or its base.
            data['submission'] = dict(lease_id=lid, base=pr['base']['sha'], opened_at=epoch(pr['created_at']))
        if env.get('SEEN_OBJECTS') == 'true':
            evidence = pending(pr)
            if evidence:
                data['pending'] = evidence
        return data
    if kind == 'closed' and action == 'closed' and pr['merged'] is False:
        return dict(common, closed_at=epoch(pr['closed_at']))
    if kind == "accepted" and action in ('opened', 'synchronize', 'edited', 'ready_for_review', 'reopened'):
        proof = dict(unit=env["UNIT"], path=env["PROOF_PATH"], sha256=env["PROOF_SHA256"],
                     statement_sha256=env["STATEMENT_SHA256"])
        if not all(proof.values()) or not all(re.fullmatch(r"[0-9a-f]{64}", proof[k]) for k in ("sha256", "statement_sha256")):
            raise ValueError("missing or invalid intake metadata")
        if vm := env.get('VERDICT_MODE'):
            if vm not in ('prove', 'refute', 'reduce'):
                raise ValueError('invalid VERDICT_MODE')
            proof['verdict_mode'] = vm
        if env.get('PROOF_ENVIRONMENT'):
            proof['environment'] = env['PROOF_ENVIRONMENT']
        if env.get('ANSWER_JSON'):
            answer = json.loads(env['ANSWER_JSON'])
            lines = git('show', pr['head']['sha'] + ':' + proof['path']).splitlines()
            if not lines or lines[0] != ('-- PBQP ' + answer['claim']).encode('ascii'):
                raise ValueError('kernel claim header differs from Git proof bytes')
            proof['answer'] = answer
        if env.get('REDUCTION_JSON'):
            proof['reduction'] = json.loads(env['REDUCTION_JSON'])
        elif env.get('REQUIRE_REDUCTION') == 'true' and Path(proof['path']).name.startswith('R_'):
            raise ValueError('missing kernel reduction evidence')
        if anchor := verify_intake(pr['base']['sha'], pr['head']['sha'], proof):
            proof['refresh_of'] = anchor
        return dict(common, base=pr["base"]["sha"], head_seen_at=epoch(pr["updated_at"]), **proof)
    if kind != "merged" or event["action"] != "closed" or pr["merged"] is not True:
        raise ValueError("unexpected event for Desk receipt")
    proof = merged_proof(pr["merge_commit_sha"], pr["head"]["sha"])
    if proof is None:
        return None
    return dict(common, **proof, merge_sha=pr["merge_commit_sha"], opened_at=epoch(pr["created_at"]),
                merged_at=epoch(pr["merged_at"]), lease_id=lease_id(pr))


def deliver(url, key, payload):
    dest = urlsplit(url)
    if dest.scheme != "https" or not dest.hostname or dest.username is not None or dest.query or dest.fragment:
        raise ValueError("PBQP_DESK_URL must be an HTTPS base URL without userinfo, query or fragment")
    if not key:
        raise ValueError("PBQP_DESK_RECEIPT_KEY is missing")
    root = dest.path.rstrip('/')
    endpoint = (root if root.endswith('/desk') else root + '/desk') + '/receipts'
    acknowledgments = {'seen': ('witnessed',), 'closed': ('closed',), 'composed': ('recorded',),
                       'accepted': ('awaiting_merge', 'settled', 'surplus', 'preseason'),
                       'merged': ('awaiting_accepted', 'settled', 'surplus', 'preseason')}
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    for attempt in range(3):
        timestamp = str(int(time.time()))
        signature = hmac.digest(key.encode(), timestamp.encode("ascii") + b"." + body, "sha256").hex()
        conn = http.client.HTTPSConnection(dest.hostname, dest.port, timeout=10)
        try:
            # http.client never follows redirects. Do not log headers, body, or response text.
            conn.request("POST", endpoint, body, {"Content-Type": "application/json",
                                                  "User-Agent": "PEqualBQP-Receipt/1",
                                                  "X-PBQP-Timestamp": timestamp,
                                                  "X-PBQP-Signature": "sha256=" + signature})
            response = conn.getresponse()
            status = response.status
            if status == 200:
                raw = response.read(8193)
                try:
                    ack = json.loads(raw) if len(raw) <= 8192 else None
                except ValueError:
                    ack = None
                if isinstance(ack, dict) and ack.get('state') in acknowledgments[payload['kind']]:
                    return
                raise RuntimeError('Desk did not confirm persistence; rerun after recovery')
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
    if sys.argv[1] == 'composed':
        evidence = json.loads(Path(sys.argv[2]).read_bytes())
        data = dict(kind='composed', repo=os.environ['GITHUB_REPOSITORY'], revision=os.environ['GITHUB_SHA'],
                    run_id=int(os.environ['GITHUB_RUN_ID']), plan=evidence['plan'], proof_sha256=evidence['proof_sha256'])
    else:
        data = receipt(sys.argv[1], json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes()), os.environ)
    if data is None:
        print("Not a single-proof merge; no receipt due.")
        return
    deliver(url, key, data)
    print(f"Desk acknowledged the {data['kind']} receipt.")


if __name__ == "__main__":
    if sys.argv[1:] == ['needs-range']:
        print('true' if needs_range(os.environ['MERGE_SHA']) else 'false')
    else:
        main()
