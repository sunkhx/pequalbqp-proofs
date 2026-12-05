"""Judge one added proof from an immutable PR head against a checked-out base."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
OUTSIDE = Path("lean/PEqualBQP/Outside")
LIMIT = 512 * 1024


class Refused(Exception):
    """The submission itself did not meet the rules."""


def oid(value):
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ValueError("invalid Git object ID")
    return value


def github(endpoint, *, diff=False):
    repo = os.environ["GITHUB_REPOSITORY"]
    accept = "application/vnd.github.diff" if diff else "application/vnd.github+json"
    data = subprocess.check_output(["gh", "api", "-H", f"Accept: {accept}", f"repos/{repo}/{endpoint}"])
    return data if diff else json.loads(data)


def select_unit(changes, units, root):
    if len(changes) != 1 or changes[0]["status"] != "added":
        raise Refused("a proof PR must add exactly one file")
    path = Path(changes[0]["filename"])
    if path.parent != OUTSIDE or path.as_posix() != changes[0]["filename"]:
        raise Refused("the added file must be in lean/PEqualBQP/Outside")
    match = re.fullmatch(r"(?:L_([a-z0-9_]+)|R_([a-z0-9_]+)_[1-9][0-9]{0,2})\.lean", path.name)
    if not match:
        raise Refused("unknown proof filename")
    slug = match[1] or match[2]
    uid = "L-" + slug.replace("_", "-")
    unit = next((u for u in units if u["id"] == uid), None)
    if unit is None:
        raise Refused("the unit is absent from the base catalog")
    if (root / path).exists() or (root / OUTSIDE / f"L_{slug}.lean").exists():
        raise Refused("the unit or this reduction slot has already landed on the base")
    if match[2]:
        if not unit["reductions"]:
            raise Refused("this unit does not accept reductions")
        modes = ["reduce"]
    elif unit["kind"] == "prove":
        modes = ["check", "refute"] if unit.get("refutation") else ["check"]
    elif unit["kind"] == "refute":
        modes = ["refute"]
    else:
        raise Refused("unsupported unit kind")
    return path, unit, modes


def proof_bytes(api, base, head, path, expected):
    # GitHub caps the Contents API's inline data at 1 MiB. Address the file by
    # its immutable commit; large Outside directories can have truncated trees.
    blob = api(f"contents/{path.as_posix()}?ref={head}")
    if not isinstance(blob, dict) or blob.get("type") != "file":
        raise Refused("proof must be a regular file")
    if blob["size"] > LIMIT:
        raise Refused("proof exceeds 512 KiB")
    # The contents response omits the mode and can follow a symlink. Only Git's
    # first two diff headers, for the one added path, establish the file mode.
    diff = api(f"compare/{base}...{head}", diff=True)
    headers = diff.split(b"\n", 2)
    if len(headers) < 2 or headers[0] != f"diff --git a/{path} b/{path}".encode():
        raise RuntimeError("Git diff did not describe the expected path")
    if headers[1] != b"new file mode 100644":
        raise Refused("proof must be a non-executable regular file")
    if blob["encoding"] != "base64" or blob["sha"] != oid(expected):
        raise RuntimeError("file response and Git comparison disagree about the blob")
    data = base64.b64decode("".join(blob["content"].splitlines()), validate=True)
    digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    if len(data) != blob["size"] or digest != expected:
        raise RuntimeError("downloaded bytes do not match the Git blob")
    return data


def prepare(work, base, head, api=github, root=ROOT):
    current = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    if current != oid(base):
        raise RuntimeError("the checkout differs from the event base")
    comparison = api(f"compare/{base}...{oid(head)}?per_page=1")
    catalog = json.loads((root / "units/season-1.json").read_text())
    path, unit, modes = select_unit(comparison["files"], catalog["units"], root)
    data = proof_bytes(api, base, head, path, comparison["files"][0]["sha"])
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as f:
        f.write(data)
    try:
        guard = subprocess.run([sys.executable, "-I", root / "tools/file-guard.py", target, *unit["imports"]],
                               capture_output=True, text=True, env={**os.environ, "PBQP_LIST_IMPORTS": "1"})
        if guard.returncode == 1 and "REFUSED:" in guard.stderr:
            raise Refused(guard.stderr.strip())
        guard.check_returncode()
        imports = guard.stdout.splitlines()
        for mod in imports:
            if mod not in unit["imports"] and not re.fullmatch(r"(?:Mathlib|QuantumInfo)(?:\.[A-Za-z][A-Za-z0-9_]*)*", mod):
                raise RuntimeError("unexpected import returned by the guard")
    finally:
        target.unlink()
    (work / "proof.lean").write_bytes(data)
    (work / "statement").write_text(unit["statement"], encoding="utf-8")
    (work / "input.json").write_text(json.dumps(dict(path=str(path), unit=unit["id"], modes=modes,
                                                       imports=imports, sha256=hashlib.sha256(data).hexdigest())))
    print(f"{unit['id']} · {path} · base {base} · head {head}", flush=True)


def prebuild(meta):
    lean = ROOT / "lean"
    packages = lean / ".lake/packages"
    # Initialize only the locked dependencies, while the outside source is absent.
    subprocess.run(["lake", "env", "true"], cwd=lean, check=True)
    imports = set(meta["imports"]) | {"PEqualBQP.Defs"}
    for mod in imports:
        prefix = mod.split(".")[0]
        source = {"Mathlib": packages / "mathlib", "QuantumInfo": packages / "Physlib", "PEqualBQP": lean}[prefix]
        if not (source / (mod.replace(".", "/") + ".lean")).is_file():
            raise Refused(f"module {mod} is absent from the pinned libraries")
    math = {m for m in imports if m.split(".")[0] == "Mathlib"}
    for source in (lean / "PEqualBQP/Defs").glob("*.lean"):
        math.update(re.findall(r"^import (Mathlib(?:\.\w+)+)$", source.read_text(), re.M))
    if any(m.split(".")[0] == "QuantumInfo" for m in imports):
        math = {"Mathlib"}  # Physlib's imports can span all of Mathlib.
    subprocess.run(["lake", "exe", "cache", "get", *sorted(math)], cwd=lean, check=True)
    subprocess.run(["lake", "build", "checklemma", *("+" + m for m in sorted(imports))], cwd=lean, check=True)


def judge(work, meta, root=ROOT):
    target = root / meta["path"]
    data = (work / "proof.lean").read_bytes()
    if hashlib.sha256(data).hexdigest() != meta["sha256"]:
        raise RuntimeError("proof changed after intake")
    with target.open("xb") as f:
        f.write(data)
    try:
        for mode in meta["modes"]:
            result = subprocess.run(["node", root / "tools/check-lean.mjs", target, work / "statement", mode],
                                    cwd=root, text=True, stdout=subprocess.PIPE)
            print(result.stdout, end="", flush=True)
            lines = result.stdout.strip().splitlines()
            module = ".".join(Path(meta["path"]).with_suffix("").parts[1:])
            if result.returncode == 0 and lines and lines[-1].startswith(f"ACCEPTED ({mode}): {module};"):
                manifest = json.loads(next(line[9:] for line in lines if line.startswith("MANIFEST ")))
                if {"module": module, "sha256": meta["sha256"]} not in manifest["rests_on"]:
                    raise RuntimeError("checker manifest does not bind the submitted bytes")
                return
            if result.returncode != 1 or not lines or not lines[-1].startswith("REJECTED ("):
                raise RuntimeError(f"kernel checker could not judge (exit {result.returncode})")
            if not lines[-1].startswith("REJECTED (statement)"):
                break
        raise Refused("proof did not pass the kernel check")
    finally:
        target.unlink()


def main():
    command, directory, *args = sys.argv[1:]
    work = Path(directory).resolve()
    if command == "prepare":
        prepare(work, *args)
    else:
        meta = json.loads((work / "input.json").read_text())
        if command == "prebuild":
            prebuild(meta)
        elif command == "judge":
            judge(work, meta)
        else:
            raise ValueError("unknown command")


if __name__ == "__main__":
    marker = secrets.token_hex(24)
    print(f"::stop-commands::{marker}", flush=True)
    try:
        main()
    except Refused as exc:
        print(f"REJECTED: {exc}", flush=True)
        sys.exit(1)
    except Exception as exc:
        print(f"FAULT: {exc}", flush=True)
        sys.exit(3)
    finally:
        print(f"::{marker}::", flush=True)
