"""Fast non-authoritative outside-file, numbered-reduction, and value-surplus guard.

Mirrors open-goat/pequalnp-proofs/.github/scripts/outside-guard.mjs for advisory PR
feedback. Never replaces the authoritative offline Lean 4 kernel check.
"""

import argparse
import json
from pathlib import Path
import re
import sys

DIRECT_RE = re.compile(r"^lean/PEqualBQP/Outside/L_([a-z0-9]+(?:_[a-z0-9]+)+)\.lean$")
CUT_RE = re.compile(r"^lean/PEqualBQP/Outside/R_([a-z0-9]+(?:_[a-z0-9]+)+)_([1-9][0-9]{0,2})\.lean$")
LEASE_LINE_RE = re.compile(r"^Lease:\s+([a-f0-9]{32})$")
CLAIM_RE = re.compile(
    r"^--\s*PBQP\s+(value\s+(?:0|[1-9][0-9]{0,3})|search\s+(?:exhausted|found\s+(?:0|[1-9][0-9]{0,3})))\s*$"
)
FORBIDDEN_WORDS = (
    "sorry",
    "admit",
    "axiom",
    "unsafe",
    "implemented_by",
    "extern",
    "#eval",
    "#print",
    "local macro",
    "syntax ",
    "elab ",
)
MAX_FILE_BYTES = 512 * 1024
MAX_REDUCTIONS_PER_PARENT = 3


def parse_outside_path(rel_path):
    m = DIRECT_RE.fullmatch(rel_path or "")
    if m:
        return {"kind": "direct", "unit_id": "L-" + m.group(1).replace("_", "-"), "number": None}
    m = CUT_RE.fullmatch(rel_path or "")
    if m:
        return {"kind": "reduction", "unit_id": "L-" + m.group(1).replace("_", "-"), "number": int(m.group(2))}
    return None


def parse_pbqp_claim(source_text):
    claims = []
    for lineno, line in enumerate(source_text.replace("\r\n", "\n").split("\n"), start=1):
        if line.strip().startswith("-- PBQP"):
            m = CLAIM_RE.fullmatch(line.strip())
            if not m:
                return None, f"line {lineno}: malformed -- PBQP claim header"
            claims.append(m.group(1))
    if len(claims) > 1:
        return None, "multiple -- PBQP claim headers are not allowed"
    if not claims:
        return None, None
    parts = claims[0].split()
    if parts[0] == "value":
        return {"kind": "value", "value": int(parts[1]), "raw": claims[0]}, None
    if parts[1] == "exhausted":
        return {"kind": "search", "outcome": "exhausted", "code": None, "raw": claims[0]}, None
    return {"kind": "search", "outcome": "found", "code": int(parts[2]), "raw": claims[0]}, None


def check_lease_body(pr_body):
    lines = [
        line.strip()
        for line in (pr_body or "").replace("\r\n", "\n").split("\n")
        if line.strip().startswith("Lease:")
    ]
    if not lines:
        return {"present": False, "lease_id": None, "error": None}
    if len(lines) > 1:
        return {"present": True, "lease_id": None, "error": "multiple Lease: lines found"}
    m = LEASE_LINE_RE.fullmatch(lines[0])
    if not m:
        return {"present": True, "lease_id": None, "error": "Lease line must be `Lease: <32 lowercase hex>`"}
    return {"present": True, "lease_id": m.group(1), "error": None}


def evaluate_pr(
    changed_files,
    *,
    source_bytes=None,
    pr_body="",
    existing_files=(),
    catalog_by_id=None,
    landed_values=None,
):
    """Run all fast advisory checks. Returns structured findings + status."""
    errors = []
    warnings = []
    info = {}

    if len(changed_files) != 1:
        return {
            "schema": "pbqp-advisory/1",
            "status": "SKIP_NON_PROOF",
            "errors": [],
            "warnings": [f"PR touches {len(changed_files)} files (not a single-file proof PR)."],
            "info": {},
        }

    rel_path = changed_files[0]
    parsed = parse_outside_path(rel_path)
    if parsed is None:
        return {
            "schema": "pbqp-advisory/1",
            "status": "SKIP_NON_PROOF",
            "errors": [],
            "warnings": [f"Path `{rel_path}` is outside lean/PEqualBQP/Outside/{{L,R}}_*.lean."],
            "info": {},
        }

    info.update(parsed)
    existing_set = set(existing_files)
    if rel_path in existing_set:
        errors.append(f"file `{rel_path}` already exists on target branch")

    if parsed["kind"] == "reduction":
        slug = parsed["unit_id"][2:].replace("-", "_")
        prefix = f"lean/PEqualBQP/Outside/R_{slug}_"
        existing_cuts = sorted(p for p in existing_set if p.startswith(prefix) and p.endswith(".lean"))
        if len(existing_cuts) >= MAX_REDUCTIONS_PER_PARENT:
            errors.append(
                f"unit {parsed['unit_id']} already has {len(existing_cuts)} merged reductions (limit {MAX_REDUCTIONS_PER_PARENT})"
            )

    lease_chk = check_lease_body(pr_body)
    info["lease_present"] = lease_chk["present"]
    if lease_chk["error"]:
        errors.append(lease_chk["error"])
    elif not lease_chk["present"]:
        warnings.append("No `Lease: <32-hex>` line in PR body — this proof will be treated as unleased (0 proof points).")

    unit_meta = (catalog_by_id or {}).get(parsed["unit_id"])
    if catalog_by_id is not None and unit_meta is None:
        warnings.append(f"Unit `{parsed['unit_id']}` not in static catalog (may be a reduction child unit).")

    if source_bytes is not None:
        if len(source_bytes) > MAX_FILE_BYTES:
            errors.append(f"file size {len(source_bytes)} exceeds 512 KiB limit")
        if b"\x00" in source_bytes:
            errors.append("file contains NUL byte")
        try:
            text = source_bytes.decode("utf-8")
        except UnicodeDecodeError:
            errors.append("file is not valid UTF-8")
            text = ""
        if text:
            for lineno, line in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
                for tok in FORBIDDEN_WORDS:
                    if re.search(rf"(?<![A-Za-z0-9_]){re.escape(tok)}(?![A-Za-z0-9_])", line):
                        errors.append(f"line {lineno}: forbidden token `{tok}`")
                if '"' in line:
                    errors.append(f"line {lineno}: string literal `\"` is disallowed in proof files")

            claim, claim_err = parse_pbqp_claim(text)
            if claim_err:
                errors.append(claim_err)
            elif claim:
                info["claim"] = claim
                if unit_meta and unit_meta.get("kind") != claim["kind"]:
                    errors.append(
                        f"claim kind `{claim['kind']}` does not match unit kind `{unit_meta.get('kind')}`"
                    )
                # Value-surplus check: flag when a landed exact value already equals or beats this claim.
                if claim["kind"] == "value" and landed_values and parsed["unit_id"] in landed_values:
                    settled_val = landed_values[parsed["unit_id"]]
                    if claim["value"] >= settled_val:
                        warnings.append(
                            f"value_surplus: unit {parsed['unit_id']} already landed exact value {settled_val} (claim {claim['value']})."
                        )
                        info["value_surplus"] = True
            elif unit_meta and unit_meta.get("kind") in ("value", "search") and parsed["kind"] == "direct":
                errors.append(f"unit {parsed['unit_id']} requires a `-- PBQP {unit_meta['kind']} ...` claim header")

    status = "FAIL" if errors else ("WARN" if warnings else "PASS")
    return {
        "schema": "pbqp-advisory/1",
        "status": status,
        "errors": errors,
        "warnings": warnings,
        "info": info,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Advisory check for a single-file proof PR.")
    parser.add_argument("--file", action="append", dest="files", default=[])
    parser.add_argument("--body-file", default="")
    parser.add_argument("--catalog", default="units/season-1.json")
    parser.add_argument("--existing-list", default="")
    parser.add_argument("--source", default="")
    args = parser.parse_args(argv)
    cat = None
    if args.catalog and Path(args.catalog).is_file():
        cat = {u["id"]: u for u in json.loads(Path(args.catalog).read_text(encoding="utf-8")).get("units", [])}
    existing = ()
    if args.existing_list and Path(args.existing_list).is_file():
        existing = tuple(line.strip() for line in Path(args.existing_list).read_text(encoding="utf-8").splitlines() if line.strip())
    body = Path(args.body_file).read_text(encoding="utf-8") if (args.body_file and Path(args.body_file).is_file()) else ""
    src = Path(args.source).read_bytes() if (args.source and Path(args.source).is_file()) else None
    res = evaluate_pr(args.files, source_bytes=src, pr_body=body, existing_files=existing, catalog_by_id=cat)
    print(json.dumps(res, indent=2))
    if res["status"] == "FAIL":
        sys.exit(1)


if __name__ == "__main__":
    main()
