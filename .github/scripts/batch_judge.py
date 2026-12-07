"""Batch proof-PR scheduler & verdict aggregator (pbqp-batch-judge/1).

Selects FIFO disjoint single-file Outside/ proof PRs, runs an isolated judge
callback per PR so one rejection/fault never taints sibling PRs, and emits a
deterministic JSON manifest.
"""

import argparse
from collections import OrderedDict
import json
from pathlib import Path
import re
import sys

OUTSIDE_RE = re.compile(
    r"^lean/PEqualBQP/Outside/"
    r"(?:L_[a-z0-9]+(?:_[a-z0-9]+)+|R_[a-z0-9]+(?:_[a-z0-9]+)+_[1-9][0-9]{0,2})\.lean$"
)
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_BATCH_LIMIT = 32


def _unit_id_from_path(rel_path):
    stem = rel_path.rsplit("/", 1)[-1].removesuffix(".lean")
    if stem.startswith("L_"):
        return "L-" + stem[2:].replace("_", "-"), False
    if stem.startswith("R_"):
        body = stem[2:].rsplit("_", 1)[0]
        return "L-" + body.replace("_", "-"), True
    return None, False


def plan_batch(prs, *, max_batch=8, already_judged=()):
    """Order open proof PRs FIFO, filtering non-proofs and duplicates."""
    cap = max(1, min(MAX_BATCH_LIMIT, int(max_batch)))
    judged_set = {(int(p), str(h)) for p, h in already_judged}
    selected = []
    skipped = []
    seen_pairs = set()

    for pr in sorted(prs, key=lambda item: int(item.get("number", 0))):
        num = pr.get("number")
        head = pr.get("head_sha") or ""
        base = pr.get("base_sha") or ""
        files = list(pr.get("files") or ())
        if not isinstance(num, int) or num < 1:
            skipped.append({"pr": num, "reason": "INVALID_PR"})
            continue
        if not HEX40_RE.fullmatch(head) or not HEX40_RE.fullmatch(base):
            skipped.append({"pr": num, "reason": "INVALID_SHA"})
            continue
        if pr.get("draft"):
            skipped.append({"pr": num, "reason": "DRAFT"})
            continue
        if (num, head) in judged_set:
            skipped.append({"pr": num, "reason": "ALREADY_JUDGED"})
            continue
        if (num, head) in seen_pairs:
            skipped.append({"pr": num, "reason": "DUPLICATE"})
            continue
        if len(files) != 1 or not OUTSIDE_RE.fullmatch(files[0]):
            skipped.append({"pr": num, "reason": "NOT_SINGLE_OUTSIDE_FILE"})
            continue
        if len(selected) >= cap:
            skipped.append({"pr": num, "reason": "BATCH_FULL"})
            continue
        unit_id, is_cut = _unit_id_from_path(files[0])
        seen_pairs.add((num, head))
        selected.append(
            {
                "pr": num,
                "unit_id": unit_id,
                "reduction": is_cut,
                "path": files[0],
                "head_sha": head,
                "base_sha": base,
                "login": pr.get("login") or "",
            }
        )
    return {
        "schema": "pbqp-batch-judge/1",
        "max_batch": cap,
        "selected": selected,
        "skipped": skipped,
    }


def run_isolated_batch(plan, judge_fn):
    """Execute `judge_fn(item)` independently for every PR in the batch.

    A rejection or exception on one PR records its own isolated verdict and
    never prevents subsequent PRs from running.
    """
    results = []
    counts = OrderedDict([("ACCEPTED", 0), ("REJECTED", 0), ("FAULT", 0)])
    for item in plan["selected"]:
        try:
            verdict = judge_fn(item)
            status = verdict.get("verdict", "FAULT")
            if status not in counts:
                status = "FAULT"
            row = {
                "pr": item["pr"],
                "unit_id": item["unit_id"],
                "path": item["path"],
                "head_sha": item["head_sha"],
                "verdict": status,
                "reason": str(verdict.get("reason", ""))[:240],
                "elapsed_s": round(float(verdict.get("elapsed_s", 0.0)), 3),
            }
        except Exception as exc:
            status = "FAULT"
            row = {
                "pr": item["pr"],
                "unit_id": item["unit_id"],
                "path": item["path"],
                "head_sha": item["head_sha"],
                "verdict": "FAULT",
                "reason": f"{type(exc).__name__}: {exc}"[:240],
                "elapsed_s": 0.0,
            }
        counts[status] += 1
        results.append(row)
    return {
        "schema": "pbqp-batch-verdicts/1",
        "total": len(results),
        "counts": dict(counts),
        "results": results,
    }


def format_summary_markdown(report):
    c = report["counts"]
    lines = [
        "### Batch Judge Summary (`pbqp-batch-verdicts/1`)",
        f"- Total judged: **{report['total']}** "
        f"(ACCEPTED: `{c['ACCEPTED']}`, REJECTED: `{c['REJECTED']}`, FAULT: `{c['FAULT']}`)",
        "",
    ]
    if report["results"]:
        lines.append("| PR | Unit | Path | Verdict | Reason | Time |")
        lines.append("|---:|---|---|---|---|---:|")
        for r in report["results"]:
            lines.append(
                f"| #{r['pr']} | `{r['unit_id']}` | `{r['path'].rsplit('/', 1)[-1]}` "
                f"| **{r['verdict']}** | {r['reason'] or '—'} | {r['elapsed_s']:.2f}s |"
            )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Plan or format a PEqualBQP proof batch judge run.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="Select a FIFO batch from PR JSON on stdin or --input")
    p.add_argument("--input", default="-")
    p.add_argument("--max-batch", type=int, default=8)
    args = parser.parse_args(argv)
    if args.cmd == "plan":
        raw = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8")
        data = json.loads(raw or "{}")
        prs = data.get("prs", data) if isinstance(data, dict) else data
        judged = data.get("already_judged", ()) if isinstance(data, dict) else ()
        out = plan_batch(prs, max_batch=args.max_batch, already_judged=judged)
        print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
