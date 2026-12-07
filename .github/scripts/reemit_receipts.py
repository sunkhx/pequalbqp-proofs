"""Build deterministic JSONL re-emit rosters of landed Outside/ proofs."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys

OUTSIDE_RE = re.compile(
    r"^lean/PEqualBQP/Outside/"
    r"(?:L_[a-z0-9]+(?:_[a-z0-9]+)+|R_[a-z0-9]+(?:_[a-z0-9]+)+_[1-9][0-9]{0,2})\.lean$"
)


def scan_landed_files(root):
    root = Path(root)
    outside = root / "lean" / "PEqualBQP" / "Outside"
    if not outside.is_dir():
        return []
    rows = []
    for path in sorted(outside.glob("*.lean")):
        rel = path.relative_to(root).as_posix()
        if not OUTSIDE_RE.fullmatch(rel):
            continue
        stem = path.stem
        if stem.startswith("L_"):
            unit_id = "L-" + stem[2:].replace("_", "-")
            kind = "proof"
        else:
            unit_id = "L-" + stem[2:].rsplit("_", 1)[0].replace("_", "-")
            kind = "reduction"
        raw = path.read_bytes()
        commit = ""
        try:
            commit = subprocess.check_output(
                ["git", "-C", str(root), "log", "-n", "1", "--format=%H", "--", rel],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except Exception:
            commit = ""
        rows.append(
            {
                "unit_id": unit_id,
                "kind": kind,
                "path": rel,
                "sha256": sha256(raw).hexdigest(),
                "bytes": len(raw),
                "last_commit": commit or None,
            }
        )
    return rows


def format_jsonl(rows):
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)


def validate_roster_jsonl(text):
    rows = []
    seen = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        s = line.strip()
        if not s:
            continue
        obj = json.loads(s)
        for key in ("unit_id", "kind", "path", "sha256"):
            if key not in obj:
                raise ValueError(f"line {lineno}: missing required key {key}")
        if not OUTSIDE_RE.fullmatch(obj["path"]):
            raise ValueError(f"line {lineno}: invalid path {obj['path']}")
        if not re.fullmatch(r"[0-9a-f]{64}", obj["sha256"]):
            raise ValueError(f"line {lineno}: invalid sha256")
        if obj["path"] in seen:
            raise ValueError(f"line {lineno}: duplicate path {obj['path']}")
        seen.add(obj["path"])
        rows.append(obj)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build or validate PEqualBQP reemit JSONL roster.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--root", default=".")
    b.add_argument("--out", default="-")
    v = sub.add_parser("validate")
    v.add_argument("roster")
    args = parser.parse_args(argv)
    if args.cmd == "build":
        txt = format_jsonl(scan_landed_files(args.root))
        if args.out == "-":
            sys.stdout.write(txt)
        else:
            Path(args.out).write_text(txt, encoding="utf-8")
    else:
        rows = validate_roster_jsonl(Path(args.roster).read_text(encoding="utf-8"))
        print(json.dumps({"valid": True, "count": len(rows)}))


if __name__ == "__main__":
    main()
