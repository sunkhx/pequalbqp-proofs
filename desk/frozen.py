"""Content-addressed prove units shared by the Desk, contributor CLI and base judge."""

import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CHILD = re.compile(r"L-child-[0-9a-f]{64}")
HEX = re.compile(r"[0-9a-f]{64}")
OUTSIDE = "lean/PEqualBQP/Outside/"
CONFIG = ["lean/lean-toolchain", "lean/lakefile.toml", "lean/lake-manifest.json", "lean/PEqualBQP/Defs.lean"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(value):
    return sha(json.dumps(value, separators=(",", ":"), sort_keys=True).encode())


def environment(root, revision=None):
    """Include the locked toolchain, package pins, Lake options and every definition source."""
    if revision is None:
        paths = [p.relative_to(root).as_posix() for p in (root / "lean/PEqualBQP/Defs").rglob("*.lean")]
        files = {p: sha((root / p).read_bytes()) for p in CONFIG + paths}
    else:

        def git(*args):
            return subprocess.check_output(["git", "-C", root, *args])

        paths = (
            git("ls-tree", "-rz", "--name-only", revision, "--", "lean/PEqualBQP/Defs").decode().split("\0")
        )
        files = {
            p: sha(git("show", f"{revision}:{p}")) for p in CONFIG + [s for s in paths if s.endswith(".lean")]
        }
    return fingerprint(files)


def child(statement, imports, env, practice):
    imports = sorted(set(imports))
    key = fingerprint([statement, imports, env, practice])
    return dict(
        id="L-child-" + key,
        program="reduction",
        level="solid",
        kind="prove",
        reductions=False,
        statement=statement,
        imports=imports,
        environment=env,
        practice_only=practice,
    )


def valid_text(text):
    return (
        isinstance(text, str)
        and 0 < len(text) <= 2000
        and len(text.splitlines()) == 1
        and text == text.strip()
    )


def validated_base_unit(row, uid, root, units, revision=None):
    """A posted child must also have a byte-identical reduction on the local base."""
    if not CHILD.fullmatch(uid) or not isinstance(row, dict) or not valid_text(row.get("statement")):
        raise ValueError("invalid frozen child")
    env = environment(root, revision)
    expected = child(row["statement"], row.get("imports"), env, row.get("practice_only"))
    if uid != expected["id"] or any(row.get(k) != v for k, v in expected.items()):
        raise ValueError("frozen child differs from this statement environment")
    for origin in row.get("origins", []):
        parent = units.get(origin["parent"])
        if not parent or not parent.get("reductions") or set(parent['imports']) != set(expected['imports']):
            continue
        if (
            bool(parent.get("practice_only")) != expected["practice_only"]
            or sha(parent["statement"].encode()) != origin["goal"]
        ):
            continue
        stem = "R_" + parent["id"][2:].replace("-", "_")
        if not re.fullmatch(re.escape(OUTSIDE + stem) + r"_[1-9][0-9]{0,2}\.lean", origin["path"]):
            continue
        path = root / origin["path"]
        if revision is not None:
            entry = subprocess.check_output(["git", "-C", root, "ls-tree", revision, "--", origin["path"]])
            if not entry.startswith(b"100644 blob "):
                continue
            data = subprocess.check_output(["git", "-C", root, "show", f"{revision}:{origin['path']}"])
        elif path.is_file() and not path.is_symlink():
            data = path.read_bytes()
        else:
            continue
        if sha(data) == origin["sha256"]:
            return expected, origin
    raise ValueError("no matching merged reduction on this base")
