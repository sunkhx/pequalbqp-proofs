#!/usr/bin/env python3
"""Validate units/season-1.json DAG integrity and optionally type-check every statement in Lean."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VALID_LEVELS = {"warmup", "solid", "hard", "open"}
VALID_KINDS = {"prove", "refute", "value", "search"}


def check_structure(catalog: dict) -> list[dict]:
    programs = set(catalog.get("programs", {}).keys())
    units = catalog.get("units", [])
    if not isinstance(units, list) or not units:
        raise ValueError("catalog has no units")
    by_id: dict[str, dict] = {}
    for u in units:
        uid = u.get("id")
        if not isinstance(uid, str) or not uid.startswith("L-"):
            raise ValueError(f"invalid unit id: {uid!r}")
        if uid in by_id:
            raise ValueError(f"duplicate unit id: {uid}")
        if u.get("program") not in programs:
            raise ValueError(f"{uid}: unknown program {u.get('program')!r}")
        if u.get("level") not in VALID_LEVELS:
            raise ValueError(f"{uid}: unknown level {u.get('level')!r}")
        if u.get("kind") not in VALID_KINDS:
            raise ValueError(f"{uid}: unknown kind {u.get('kind')!r}")
        if not isinstance(u.get("statement"), str) or not u["statement"].strip():
            raise ValueError(f"{uid}: empty statement")
        if u.get("imports") != ["PEqualBQP.Defs"]:
            raise ValueError(f"{uid}: unexpected imports {u.get('imports')!r}")
        by_id[uid] = u

    # Check depends_on references exist and form a strict DAG (no cycles)
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done

    def dfs(uid: str) -> None:
        st = state.get(uid, 0)
        if st == 1:
            raise ValueError(f"cycle detected in depends_on involving {uid}")
        if st == 2:
            return
        state[uid] = 1
        for dep in by_id[uid].get("depends_on", []):
            if dep not in by_id:
                raise ValueError(f"{uid}: depends_on unknown unit {dep!r}")
            dfs(dep)
        state[uid] = 2

    for uid in by_id:
        dfs(uid)
    return units


def check_lean_types(units: list[dict]) -> None:
    lines = ["import PEqualBQP.Defs", ""]
    for idx, u in enumerate(units):
        stmt = u["statement"]
        kind = u["kind"]
        if kind in {"prove", "refute"}:
            lines.append(f"noncomputable def _catalogCheck_{idx} : Prop := {stmt}")
        elif kind in {"value", "search"}:
            lines.append(f"noncomputable def _catalogCheck_{idx} : ℕ → Prop := {stmt}")
        else:
            raise ValueError(f"unsupported kind for Lean check: {kind}")
    code = "\n".join(lines) + "\n"
    with tempfile.NamedTemporaryFile("w", suffix=".lean", encoding="utf-8", delete=False) as tf:
        tf.write(code)
        tmp_path = Path(tf.name)
    try:
        res = subprocess.run(
            ["lake", "env", "lean", str(tmp_path)],
            cwd=ROOT / "lean",
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Lean statement elaboration failed:\n{res.stdout}\n{res.stderr}")
    finally:
        tmp_path.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lean", action="store_true", help="type-check every unit statement in Lean")
    args = parser.parse_args()
    catalog = json.loads((ROOT / "units/season-1.json").read_text(encoding="utf-8"))
    units = check_structure(catalog)
    if args.lean:
        check_lean_types(units)
        print(f"OK: validated {len(units)} units (DAG + Lean 4 type check)")
    else:
        print(f"OK: validated {len(units)} units (DAG structure)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
