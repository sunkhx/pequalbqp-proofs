#!/usr/bin/env bash
# Regression test: every GitHub Actions workflow uses explicit top-level permissions,
# SHA-pinned third-party actions, and pinned ubuntu runners.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
python3 - "$ROOT/.github/workflows" <<'PY'
import pathlib, re, sys
wf_dir = pathlib.Path(sys.argv[1])
files = sorted(wf_dir.glob("*.yml"))
assert len(files) >= 12, f"expected >= 12 workflows, got {len(files)}"
bad = []
for f in files:
    txt = f.read_text(encoding="utf-8")
    if not re.search(r"^permissions:", txt, re.M):
        bad.append(f"{f.name}: missing top-level permissions:")
    for m in re.finditer(r"uses:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)@([^\s#]+)", txt):
        action, ref = m.group(1), m.group(2)
        if not re.fullmatch(r"[0-9a-f]{40}", ref):
            bad.append(f"{f.name}: unpinned action {action}@{ref}")
    for m in re.finditer(r"runs-on:\s*(\S+)", txt):
        runner = m.group(1)
        if runner == "ubuntu-latest":
            bad.append(f"{f.name}: floating runner ubuntu-latest")
if bad:
    print("FAIL:\n" + "\n".join(bad), file=sys.stderr)
    sys.exit(1)
print(f"OK: verified {len(files)} workflows (permissions, SHA-pinned actions, pinned runners)")
PY
