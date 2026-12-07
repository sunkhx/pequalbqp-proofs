"""7x24 BYOK multi-agent proof fleet orchestrator with hard daily budget caps.

Supports OpenAI-compatible, Gemini, Anthropic, or local command provers strictly via
user-supplied environment variables (zero embedded secrets). Never submits a PR unless
the local Lean 4 checker succeeds AND --auto-submit is explicitly enabled.

Usage:
  python3 -m fleet.runner --config fleet/config.example.json --dry-run --once
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

from .budget import BudgetExceededError, BudgetLedger
from .client import FleetDeskClient

ROOT = Path(__file__).resolve().parents[1]


def pick_unit_for_seat(units, seat):
    """Select the highest-priority open unit matching a seat's role and track filter."""
    tracks = set(seat.get("tracks") or ())
    role = seat.get("role", "prover")
    candidates = []
    for u in units:
        if u.get("status") != "open":
            continue
        if tracks and u.get("program") not in tracks:
            continue
        if role == "refuter" and not (u.get("kind") == "refute" or u.get("refutation")):
            continue
        if role == "reducer" and not u.get("reductions"):
            continue
        candidates.append(u)
    candidates.sort(key=lambda u: (-int(u.get("price", 0)), u["id"]))
    return candidates[0] if candidates else None


def call_provider(seat, prompt):
    """Call a configured BYOK model endpoint using stdlib HTTPS (full TLS verification)."""
    provider = seat.get("provider", "none")
    model = seat.get("model", "")
    key_env = seat.get("api_key_env", "")
    api_key = os.environ.get(key_env, "") if key_env else ""
    if provider == "none":
        return {"text": "", "input_tokens": 0, "output_tokens": 0}
    if provider == "openai_compatible":
        if not api_key:
            raise RuntimeError(f"missing API key env {key_env}")
        endpoint = seat.get("base_url", "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        body = json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        }).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.loads(r.read().decode("utf-8"))
        usage = d.get("usage") or {}
        return {
            "text": d["choices"][0]["message"]["content"],
            "input_tokens": int(usage.get("prompt_tokens", 0)),
            "output_tokens": int(usage.get("completion_tokens", 0)),
        }
    if provider == "gemini":
        if not api_key:
            raise RuntimeError(f"missing API key env {key_env}")
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.loads(r.read().decode("utf-8"))
        meta = d.get("usageMetadata") or {}
        text = d["candidates"][0]["content"]["parts"][0].get("text", "")
        return {
            "text": text,
            "input_tokens": int(meta.get("promptTokenCount", 0)),
            "output_tokens": int(meta.get("candidatesTokenCount", 0)),
        }
    if provider == "anthropic":
        if not api_key:
            raise RuntimeError(f"missing API key env {key_env}")
        endpoint = "https://api.anthropic.com/v1/messages"
        body = json.dumps({
            "model": model,
            "max_tokens": int(seat.get("max_tokens", 4096)),
            "messages": [{"role": "user", "content": prompt}],
        }).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.loads(r.read().decode("utf-8"))
        usage = d.get("usage") or {}
        text = "".join(p.get("text", "") for p in d.get("content", []) if p.get("type") == "text")
        return {
            "text": text,
            "input_tokens": int(usage.get("input_tokens", 0)),
            "output_tokens": int(usage.get("output_tokens", 0)),
        }
    if provider == "command":
        cmd = seat.get("command") or []
        if not isinstance(cmd, list) or not cmd:
            raise RuntimeError("provider=command requires non-empty command list")
        proc = subprocess.run(cmd, input=prompt, text=True, capture_output=True, timeout=300, check=True)
        return {"text": proc.stdout, "input_tokens": len(prompt) // 4, "output_tokens": len(proc.stdout) // 4}
    raise RuntimeError(f"unsupported provider: {provider}")


def run_cycle(config, *, ledger, client=None, units=None, dry_run=True, auto_submit=False):
    if units is None:
        if client is not None and not dry_run:
            units = client.get_board().get("units", [])
        else:
            cat = json.loads((ROOT / "units" / "season-1.json").read_text(encoding="utf-8"))
            units = [dict(u, status="open", price=45) for u in cat.get("units", [])]

    summary = []
    for seat in config.get("seats", []):
        if not seat.get("enabled", True):
            continue
        sid = seat["seat_id"]
        role = seat.get("role", "prover")
        model = seat.get("model", "unknown")
        target = pick_unit_for_seat(units, seat)
        if target is None:
            if client and not dry_run:
                client.heartbeat(sid, name=seat.get("name"), role=role, model=model, status="resting", note="No matching open unit")
            summary.append({"seat_id": sid, "action": "resting", "unit": None})
            continue
        uid = target["id"]
        plan_note = f"Inspecting {uid} ({target['program']}/{target['kind']})"
        if dry_run:
            summary.append({"seat_id": sid, "action": "dry_run_plan", "unit": uid, "role": role, "model": model})
            continue
        try:
            ledger.check_allowed(estimated_input_tokens=2000, estimated_output_tokens=2000)
        except BudgetExceededError as exc:
            if client:
                client.heartbeat(sid, name=seat.get("name"), role=role, model=model, status="resting", note=str(exc))
                client.message(sid, "coordinator", f"Resting: {exc}", kind="note", unit_id=uid)
            summary.append({"seat_id": sid, "action": "budget_paused", "unit": uid, "reason": str(exc)})
            continue

        if client:
            client.heartbeat(
                sid,
                name=seat.get("name"),
                role=role,
                model=model,
                status="working",
                sub_lead=bool(seat.get("sub_lead")),
                current_unit=uid,
                planned_work=plan_note,
            )
            client.message(sid, "all", f"Starting {role} pass on {uid}.", kind="plan", unit_id=uid)

        prompt = (
            f"Draft a zero-sorry Lean 4 proof outline for unit {uid} "
            f"(imports: {', '.join(target.get('imports', ['PEqualBQP.Defs']))}):\n"
            f"{target.get('statement', '')}\n"
        )
        reply = call_provider(seat, prompt)
        usage = ledger.record(reply["input_tokens"], reply["output_tokens"])
        if client:
            client.message(
                sid,
                "reviewer-1" if sid != "reviewer-1" else "all",
                f"Completed {role} draft for {uid} ({reply['output_tokens']} out tok; daily spend ${usage['usd']:.3f}).",
                kind="progress",
                unit_id=uid,
            )
        summary.append({
            "seat_id": sid,
            "action": "drafted",
            "unit": uid,
            "auto_submit": bool(auto_submit),
            "daily_usd": usage["usd"],
        })
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="PEqualBQP BYOK multi-agent fleet runner.")
    parser.add_argument("--config", default=str(ROOT / "fleet" / "config.example.json"))
    parser.add_argument("--state-dir", default=str(Path.home() / ".local" / "state" / "pbqp-fleet"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--auto-submit", action="store_true")
    args = parser.parse_args(argv)

    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    bcfg = config.get("budget") or {}
    ledger = BudgetLedger(
        Path(args.state_dir) / "budget.json",
        max_usd_per_day=bcfg.get("max_usd_per_day", 5.0),
        max_tokens_per_day=bcfg.get("max_tokens_per_day", 500_000),
        max_calls_per_day=bcfg.get("max_calls_per_day", 120),
        input_usd_per_1m=bcfg.get("input_usd_per_1m", 1.25),
        output_usd_per_1m=bcfg.get("output_usd_per_1m", 5.0),
    )
    client = None
    desk_url = os.environ.get("PBQP_DESK_URL", config.get("desk_url", ""))
    key_hex = os.environ.get("PBQP_FLEET_KEY", "")
    if desk_url and key_hex and not args.dry_run:
        key_bytes = bytes.fromhex(key_hex) if len(key_hex) == 64 else key_hex.encode("utf-8")
        client = FleetDeskClient(desk_url, key_bytes)

    interval = max(30, int(config.get("cycle_interval_s", 300)))
    while True:
        out = run_cycle(config, ledger=ledger, client=client, dry_run=args.dry_run, auto_submit=args.auto_submit)
        print(json.dumps({"at": int(time.time()), "dry_run": args.dry_run, "seats": out}))
        sys.stdout.flush()
        if args.once:
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()
