"""7x24 BYOK multi-agent proof fleet orchestrator with hard daily budget caps.

Supports OpenAI-compatible, Gemini, Anthropic, or local command provers strictly via
user-supplied environment variables (zero embedded secrets). Never submits a PR unless
the local Lean 4 checker succeeds AND --auto-submit is explicitly enabled.

Usage:
  python3 -m fleet.runner --config fleet/config.example.json --dry-run --once
"""

import argparse
import codecs
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

from .budget import BudgetCorruptedError, BudgetExceededError, BudgetLedger
from .client import FleetDeskClient

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MAX_OUTPUT_TOKENS = 2048
MAX_COMMAND_STDOUT_CHARS = 32_768


class PreDispatchError(RuntimeError):
    """Raised before a provider request is dispatched (safe to refund reserved budget)."""


def _optional_nonneg_int(val):
    return val if type(val) is int and val >= 0 else None


def _estimate_input_tokens(prompt):
    """Conservative upper-bound input token estimate using UTF-8 byte length."""
    return max(512, len((prompt or "").encode("utf-8")))


def _uses_max_completion_tokens(model):
    """True for OpenAI reasoning/GPT-5 models that reject max_tokens and temperature."""
    m = (model or "").strip().lower().rsplit("/", 1)[-1]
    return (
        m in ("o1", "o3", "o4", "gpt-5")
        or m.startswith(("o1-", "o3-", "o4-", "gpt-5-"))
    )


def _group_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _kill_process_group(proc):
    """Terminate the entire child process group (including SIGTERM-ignoring descendants)."""
    pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except OSError:
        try:
            proc.terminate()
        except OSError:
            pass
    grace_end = time.monotonic() + 0.3
    while time.monotonic() < grace_end:
        proc.poll()
        if not _group_alive(pgid):
            break
        time.sleep(0.02)
    if _group_alive(pgid):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        kill_end = time.monotonic() + 1.0
        while time.monotonic() < kill_end:
            proc.poll()
            if not _group_alive(pgid):
                break
            time.sleep(0.02)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def _run_bounded_command(cmd, prompt, *, max_bytes, timeout_s=300.0):
    """Run a local prover command with non-blocking bounded stdout and process-group deadline."""
    prompt_bytes = prompt.encode("utf-8")
    with tempfile.TemporaryFile() as stdin_tmp:
        stdin_tmp.write(prompt_bytes)
        stdin_tmp.flush()
        stdin_tmp.seek(0)
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=stdin_tmp,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise PreDispatchError(f"failed to launch command provider: {exc}") from exc
    deadline = time.monotonic() + float(timeout_s)
    chunks = []
    total = 0
    truncated = False
    sel = selectors.DefaultSelector()
    try:
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        os.set_blocking(fd, False)
        sel.register(fd, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _kill_process_group(proc)
                raise subprocess.TimeoutExpired(cmd, timeout_s)
            events = sel.select(timeout=min(0.1, remaining))
            if not events:
                continue
            read_size = min(4096, max_bytes - total + 1)
            try:
                chunk = os.read(fd, read_size)
            except BlockingIOError:
                continue
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                truncated = True
                _kill_process_group(proc)
                break
    finally:
        sel.close()
        if proc.stdout is not None:
            proc.stdout.close()
    if not truncated:
        rem = deadline - time.monotonic()
        if rem <= 0:
            _kill_process_group(proc)
            raise subprocess.TimeoutExpired(cmd, timeout_s)
        try:
            rc = proc.wait(timeout=rem)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc)
            raise
        if rc != 0:
            raise subprocess.CalledProcessError(rc, cmd)
    raw = b"".join(chunks)[:max_bytes]
    # Incremental UTF-8 decode drops any incomplete trailing multibyte sequence at the cap
    # without emitting a 3-byte replacement char that would exceed max_bytes.
    dec = codecs.getincrementaldecoder("utf-8")("ignore")
    text = dec.decode(raw, final=False)
    return text, len(text.encode("utf-8"))


def _seat_max_output_tokens(seat):
    raw = seat.get("max_tokens")
    if raw is not None:
        return max(64, min(16384, int(raw)))
    provider = seat.get("provider", "none")
    if provider == "anthropic":
        return 4096
    return DEFAULT_MAX_OUTPUT_TOKENS


def pick_unit_for_seat(units, seat):
    """Select the preferred or highest-priority open unit matching a seat's role and track filter."""
    preferred = seat.get("unit_id")
    if preferred:
        for u in units:
            if u.get("id") == preferred and u.get("status") == "open":
                return u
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


def _compact_excerpt(text, limit=340):
    """Collapse whitespace/markdown fences into a concise single-line research summary."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip() and not ln.strip().startswith("```")]
    joined = " ".join(lines)
    joined = " ".join(joined.split())
    if len(joined) <= limit:
        return joined
    return joined[: limit - 1].rstrip() + "…"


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
            raise PreDispatchError(f"missing API key env {key_env}")
        endpoint = seat.get("base_url", "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        max_out = _seat_max_output_tokens(seat)
        req_payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
        }
        if _uses_max_completion_tokens(model):
            req_payload["max_completion_tokens"] = max_out
        else:
            req_payload["max_tokens"] = max_out
            req_payload["temperature"] = 0.2
        body = json.dumps(req_payload).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.loads(r.read().decode("utf-8"))
        usage = d.get("usage") if isinstance(d.get("usage"), dict) else {}
        return {
            "text": d["choices"][0]["message"]["content"],
            "input_tokens": _optional_nonneg_int(usage.get("prompt_tokens")),
            "output_tokens": _optional_nonneg_int(usage.get("completion_tokens")),
        }
    if provider == "gemini":
        if not api_key:
            raise PreDispatchError(f"missing API key env {key_env}")
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        max_out = _seat_max_output_tokens(seat)
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": max_out},
        }).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.loads(r.read().decode("utf-8"))
        meta = d.get("usageMetadata") if isinstance(d.get("usageMetadata"), dict) else {}
        text = d["candidates"][0]["content"]["parts"][0].get("text", "")
        return {
            "text": text,
            "input_tokens": _optional_nonneg_int(meta.get("promptTokenCount")),
            "output_tokens": _optional_nonneg_int(meta.get("candidatesTokenCount")),
        }
    if provider == "anthropic":
        if not api_key:
            raise PreDispatchError(f"missing API key env {key_env}")
        endpoint = "https://api.anthropic.com/v1/messages"
        max_out = _seat_max_output_tokens(seat)
        body = json.dumps({
            "model": model,
            "max_tokens": max_out,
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
        usage = d.get("usage") if isinstance(d.get("usage"), dict) else {}
        text = "".join(p.get("text", "") for p in d.get("content", []) if p.get("type") == "text")
        return {
            "text": text,
            "input_tokens": _optional_nonneg_int(usage.get("input_tokens")),
            "output_tokens": _optional_nonneg_int(usage.get("output_tokens")),
        }
    if provider == "command":
        cmd = seat.get("command") or []
        if not isinstance(cmd, list) or not cmd:
            raise PreDispatchError("provider=command requires non-empty command list")
        max_out = _seat_max_output_tokens(seat)
        max_bytes = min(MAX_COMMAND_STDOUT_CHARS, max_out * 4)
        cmd_timeout = max(0.1, min(300.0, float(seat.get("command_timeout_s", 300.0))))
        bounded, nbytes = _run_bounded_command(cmd, prompt, max_bytes=max_bytes, timeout_s=cmd_timeout)
        in_tok = max(1, len(prompt.encode("utf-8")) // 3)
        out_tok = min(max_out, (nbytes + 3) // 4)
        return {"text": bounded, "input_tokens": in_tok, "output_tokens": out_tok}
    raise PreDispatchError(f"unsupported provider: {provider}")


def run_cycle(config, *, ledger, client=None, units=None, dry_run=True, auto_submit=False):
    if units is None:
        if client is not None and not dry_run:
            try:
                units = client.get_board().get("units", [])
            except Exception as exc:
                return [{"seat_id": "_cycle", "action": "board_error", "error": f"{type(exc).__name__}: {exc}"}]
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
        try:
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
            ttl_s = max(60, min(1800, int(seat.get("ttl_s", 1200))))
            prompt = (
                f"You are the {role} seat ({sid}) on the PEqualBQP Lean 4 proof desk. "
                f"Write a concise, plain-text 2-sentence Lean 4 proof strategy (no markdown headers, "
                f"no code fences, under 300 characters) for open unit {uid} "
                f"(kind={target.get('kind')}, imports: {', '.join(target.get('imports', ['PEqualBQP.Defs']))}):\n"
                f"Statement: {target.get('statement', '')}\n"
                f"Context: {target.get('context', '')}\n"
            )
            est_in = _estimate_input_tokens(prompt)
            max_out = _seat_max_output_tokens(seat)

            def _pause_for_budget(exc):
                notified = False
                corrupted = isinstance(exc, BudgetCorruptedError)
                if client:
                    client.heartbeat(
                        sid,
                        name=seat.get("name"),
                        role=role,
                        model=model,
                        status="resting",
                        sub_lead=bool(seat.get("sub_lead")),
                        current_unit=uid,
                        note=str(exc),
                        ttl_s=ttl_s,
                    )
                    if not corrupted:
                        try:
                            if ledger.mark_rested(sid):
                                notified = True
                                client.message(sid, "coordinator", f"Resting: {exc}", kind="note", unit_id=uid)
                        except BudgetCorruptedError:
                            corrupted = True
                entry = {
                    "seat_id": sid,
                    "action": "budget_paused",
                    "unit": uid,
                    "reason": str(exc),
                    "notified": notified,
                }
                if corrupted:
                    entry["corrupted"] = True
                summary.append(entry)

            try:
                ledger.check_allowed(estimated_input_tokens=est_in, estimated_output_tokens=max_out)
            except BudgetExceededError as exc:
                _pause_for_budget(exc)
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
                    ttl_s=ttl_s,
                )
                client.message(
                    sid,
                    seat.get("plan_to", "all"),
                    f"Starting {role} pass on {uid} ({target.get('program')}/{target.get('kind')}, {target.get('price', 0)} pts).",
                    kind="plan",
                    unit_id=uid,
                )

            try:
                reservation = ledger.reserve(estimated_input_tokens=est_in, estimated_output_tokens=max_out)
            except BudgetExceededError as exc:
                _pause_for_budget(exc)
                continue

            try:
                reply = call_provider(seat, prompt)
            except PreDispatchError:
                ledger.settle(reservation, 0, 0, succeeded=False)
                raise
            # Post-dispatch errors (socket drop, timeout, malformed reply) have unknown
            # remote billing outcome: retain the conservative reservation instead of refunding.
            # Likewise, if a paid provider reply omits a usage field (None), retain the
            # conservative reserved estimate for that component instead of settling as zero.
            in_tok = reply.get("input_tokens")
            out_tok = reply.get("output_tokens")
            if seat.get("provider", "none") != "none":
                if in_tok is None:
                    in_tok = est_in
                if out_tok is None:
                    out_tok = max_out
            else:
                in_tok = 0 if in_tok is None else in_tok
                out_tok = 0 if out_tok is None else out_tok
            usage = ledger.settle(reservation, in_tok, out_tok, succeeded=True)
            excerpt = _compact_excerpt(reply.get("text", ""), limit=340)
            msg_to = seat.get("report_to") or ("reviewer-1" if sid != "reviewer-1" else "all")
            msg_kind = seat.get("report_kind") or (
                "counterexample" if role == "refuter" else "review" if role == "reviewer" else "lemma" if role == "reducer" else "progress"
            )
            delivery_error = None
            if client:
                body = (
                    f"[{uid}] {excerpt}"
                    if excerpt
                    else f"Completed {role} pass for {uid} ({out_tok} out tok; daily spend ${usage['usd']:.3f})."
                )
                try:
                    client.message(sid, msg_to, body, kind=msg_kind, unit_id=uid)
                    client.heartbeat(
                        sid,
                        name=seat.get("name"),
                        role=role,
                        model=model,
                        status="active",
                        sub_lead=bool(seat.get("sub_lead")),
                        current_unit=uid,
                        planned_work=plan_note,
                        note=(excerpt[:220] if excerpt else None),
                        ttl_s=ttl_s,
                    )
                except Exception as exc:
                    delivery_error = f"{type(exc).__name__}: {exc}"
            entry = {
                "seat_id": sid,
                "action": "drafted",
                "unit": uid,
                "auto_submit": bool(auto_submit),
                "daily_usd": usage["usd"],
                "excerpt": excerpt[:120],
            }
            if delivery_error:
                entry["delivery_error"] = delivery_error
            summary.append(entry)
        except Exception as exc:
            summary.append({"seat_id": sid, "action": "error", "error": f"{type(exc).__name__}: {exc}"})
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
