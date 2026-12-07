"""Verify frozen Lean 4 base environment & compute deterministic cache digest."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from desk import frozen  # noqa: E402


def verify_base(root=ROOT, *, expected_env=None, require_oleans=False):
    root = Path(root)
    lean_dir = root / "lean"
    required_files = [
        lean_dir / "lean-toolchain",
        lean_dir / "lake-manifest.json",
        root / "units" / "season-1.json",
    ]
    missing = [str(p.relative_to(root)) for p in required_files if not p.is_file()]
    if missing:
        raise RuntimeError(f"missing frozen base files: {', '.join(missing)}")

    toolchain = (lean_dir / "lean-toolchain").read_text(encoding="utf-8").strip()
    manifest_sha = sha256((lean_dir / "lake-manifest.json").read_bytes()).hexdigest()
    catalog_sha = sha256((root / "units" / "season-1.json").read_bytes()).hexdigest()
    env_sha = frozen.environment(root)

    if expected_env and env_sha != expected_env:
        raise RuntimeError(f"environment SHA mismatch: got {env_sha}, expected {expected_env}")

    olean_files = [
        lean_dir / ".lake" / "build" / "lib" / "lean" / "PEqualBQP" / "Defs.olean",
        lean_dir / ".lake" / "build" / "bin" / "checklemma",
    ]
    oleans_present = all(p.is_file() for p in olean_files)
    if require_oleans and not oleans_present:
        absent = [str(p.relative_to(root)) for p in olean_files if not p.is_file()]
        raise RuntimeError(f"missing prepared Lean artifacts: {', '.join(absent)}")

    defs_files = sorted((lean_dir / "PEqualBQP" / "Defs").glob("*.lean"))
    return {
        "schema": "pbqp-base/1",
        "toolchain": toolchain,
        "environment_sha256": env_sha,
        "manifest_sha256": manifest_sha,
        "catalog_sha256": catalog_sha,
        "defs_count": len(defs_files),
        "oleans_present": oleans_present,
        "cache_key": f"pbqp-base-{env_sha[:16]}",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify frozen PEqualBQP Lean base.")
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--expected-env", default="")
    parser.add_argument("--require-oleans", action="store_true")
    parser.add_argument("--github-output", default="")
    args = parser.parse_args(argv)
    try:
        info = verify_base(
            args.root,
            expected_env=args.expected_env or None,
            require_oleans=args.require_oleans,
        )
    except Exception as exc:
        print(f"BASE_VERIFY_FAILED: {exc}", file=sys.stderr)
        sys.exit(3)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as fh:
            fh.write(f"environment_sha256={info['environment_sha256']}\n")
            fh.write(f"cache_key={info['cache_key']}\n")
            fh.write(f"toolchain={info['toolchain']}\n")
    print(json.dumps(info, indent=2))


if __name__ == "__main__":
    main()
