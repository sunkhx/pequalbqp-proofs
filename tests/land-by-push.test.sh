#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
node .github/scripts/land-by-push.mjs check-policy single 1
for pair in 'chain 1' 'octopus 1' 'single 2'; do
  read -r mode cap <<< "$pair"
  if node .github/scripts/land-by-push.mjs check-policy "$mode" "$cap" 2>/dev/null; then
    exit 1
  fi
done
wf=.github/workflows/land-by-push.yml
grep -Fq 'check-policy "$LAND_MODE" "$MAX_BATCH"' "$wf"
grep -Fq 'land_proof.py select --github-output' "$wf"
grep -Fq 'land_proof.py apply' "$wf"
python3 -B .github/scripts/test_land_proof.py LandProofTests.test_unbound_or_mismatched_ticket_is_rejected LandProofTests.test_shared_head_is_bound_to_one_pr_even_with_empty_run_pr_list
