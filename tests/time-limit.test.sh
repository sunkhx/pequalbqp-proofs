#!/usr/bin/env bash
# Regression test: every job in every workflow declares an explicit timeout-minutes ceiling.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
python3 - "$ROOT/.github/workflows" <<'PY'
import pathlib, re, sys
wf_dir = pathlib.Path(sys.argv[1])
bad = []
total_jobs = 0
for f in sorted(wf_dir.glob("*.yml")):
    lines = f.read_text(encoding="utf-8").splitlines()
    in_jobs = False
    cur_job = None
    has_timeout = False
    for line in lines:
        if re.match(r"^jobs:\s*$", line):
            in_jobs = True
            continue
        if in_jobs and re.match(r"^[A-Za-z0-9_-]+:", line):
            if cur_job and not has_timeout:
                bad.append(f"{f.name}: job '{cur_job}' missing timeout-minutes")
            in_jobs = False
            cur_job = None
            continue
        if in_jobs:
            m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
            if m:
                if cur_job and not has_timeout:
                    bad.append(f"{f.name}: job '{cur_job}' missing timeout-minutes")
                cur_job = m.group(1)
                has_timeout = False
                total_jobs += 1
            elif cur_job and re.match(r"^    timeout-minutes:\s*[1-9][0-9]*\s*$", line):
                has_timeout = True
    if cur_job and not has_timeout:
        bad.append(f"{f.name}: job '{cur_job}' missing timeout-minutes")
if bad:
    print("FAIL:\n" + "\n".join(bad), file=sys.stderr)
    sys.exit(1)
print(f"OK: verified timeout-minutes on all {total_jobs} workflow jobs")
PY
