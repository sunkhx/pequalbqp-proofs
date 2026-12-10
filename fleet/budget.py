"""Persistent daily UTC budget guard preventing runaway LLM token or USD spend."""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import time


class BudgetExceededError(RuntimeError):
    """Raised before making a model call when a hard daily ceiling would be breached."""


class BudgetLedger:
    def __init__(
        self,
        state_path,
        *,
        max_usd_per_day=5.0,
        max_tokens_per_day=500_000,
        max_calls_per_day=120,
        input_usd_per_1m=1.25,
        output_usd_per_1m=5.0,
        clock=time.time,
    ):
        self.path = Path(state_path)
        self.max_usd_per_day = float(max_usd_per_day)
        self.max_tokens_per_day = int(max_tokens_per_day)
        self.max_calls_per_day = int(max_calls_per_day)
        self.input_usd_per_1m = float(input_usd_per_1m)
        self.output_usd_per_1m = float(output_usd_per_1m)
        self.clock = clock

    def _today(self):
        return datetime.fromtimestamp(int(self.clock()), timezone.utc).strftime("%Y-%m-%d")

    def load(self):
        day = self._today()
        history = {}
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if data.get("date") == day:
                    return data
                prev_day = data.get("date")
                prev_hist = data.get("history")
                if isinstance(prev_hist, dict):
                    history.update(prev_hist)
                if isinstance(prev_day, str) and prev_day:
                    history[prev_day] = {
                        "calls": int(data.get("calls", 0)),
                        "input_tokens": int(data.get("input_tokens", 0)),
                        "output_tokens": int(data.get("output_tokens", 0)),
                        "usd": float(data.get("usd", 0.0)),
                    }
                    # Retain at most the 7 most recent prior UTC days for cross-midnight reconciliation
                    for stale in sorted(history)[:-7]:
                        history.pop(stale, None)
            except (OSError, ValueError):
                pass
        res = {
            "date": day,
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "usd": 0.0,
            "rested_seats": [],
        }
        if history:
            res["history"] = history
        return res

    @contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(".lock")
        with lock_path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def estimate_usd(self, input_tokens, output_tokens):
        return (
            (int(input_tokens) / 1_000_000.0) * self.input_usd_per_1m
            + (int(output_tokens) / 1_000_000.0) * self.output_usd_per_1m
        )

    def _validate_limits(self, cur, estimated_input_tokens, estimated_output_tokens):
        if cur["calls"] + 1 > self.max_calls_per_day:
            raise BudgetExceededError(
                f"daily call ceiling reached ({cur['calls']}/{self.max_calls_per_day})"
            )
        next_tokens = (
            cur["input_tokens"]
            + cur["output_tokens"]
            + int(estimated_input_tokens)
            + int(estimated_output_tokens)
        )
        if next_tokens > self.max_tokens_per_day:
            raise BudgetExceededError(
                f"daily token ceiling reached ({next_tokens}/{self.max_tokens_per_day})"
            )
        next_usd = cur["usd"] + self.estimate_usd(estimated_input_tokens, estimated_output_tokens)
        if next_usd > self.max_usd_per_day:
            raise BudgetExceededError(
                f"daily USD ceiling reached (${next_usd:.4f}/${self.max_usd_per_day:.2f})"
            )

    def check_allowed(self, *, estimated_input_tokens=0, estimated_output_tokens=0):
        with self._locked():
            cur = self.load()
            self._validate_limits(cur, estimated_input_tokens, estimated_output_tokens)
            return cur

    def reserve(self, *, estimated_input_tokens=0, estimated_output_tokens=0):
        """Atomically reserve one call and worst-case token/USD budget under an exclusive file lock."""
        est_in = max(0, int(estimated_input_tokens))
        est_out = max(0, int(estimated_output_tokens))
        est_usd = round(self.estimate_usd(est_in, est_out), 6)
        with self._locked():
            cur = self.load()
            self._validate_limits(cur, est_in, est_out)
            cur["calls"] += 1
            cur["input_tokens"] += est_in
            cur["output_tokens"] += est_out
            cur["usd"] = round(cur["usd"] + est_usd, 6)
            self._save(cur)
            return {
                "date": cur["date"],
                "estimated_input_tokens": est_in,
                "estimated_output_tokens": est_out,
                "estimated_usd": est_usd,
            }

    def settle(self, reservation, actual_input_tokens=0, actual_output_tokens=0, *, succeeded=True):
        """Reconcile a prior reservation with actual usage (or release it if the call failed).

        Settlements that complete after UTC midnight are reconciled strictly against their
        reservation day's archived entry and NEVER increment or bypass the new day's ceiling.
        """
        act_in = max(0, int(actual_input_tokens)) if succeeded else 0
        act_out = max(0, int(actual_output_tokens)) if succeeded else 0
        act_usd = self.estimate_usd(act_in, act_out)
        with self._locked():
            cur = self.load()
            res_day = reservation.get("date")
            if cur["date"] != res_day:
                if isinstance(res_day, str) and res_day:
                    history = dict(cur.get("history") or {})
                    prior = dict(
                        history.get(res_day)
                        or {
                            "calls": 1,
                            "input_tokens": reservation["estimated_input_tokens"],
                            "output_tokens": reservation["estimated_output_tokens"],
                            "usd": reservation["estimated_usd"],
                        }
                    )
                    if not succeeded:
                        prior["calls"] = max(0, prior["calls"] - 1)
                    prior["input_tokens"] = max(
                        0, prior["input_tokens"] - reservation["estimated_input_tokens"] + act_in
                    )
                    prior["output_tokens"] = max(
                        0, prior["output_tokens"] - reservation["estimated_output_tokens"] + act_out
                    )
                    prior["usd"] = round(
                        max(0.0, prior["usd"] - reservation["estimated_usd"] + act_usd), 6
                    )
                    history[res_day] = prior
                    for stale in sorted(history)[:-7]:
                        history.pop(stale, None)
                    cur["history"] = history
                    self._save(cur)
                return cur
            if not succeeded:
                cur["calls"] = max(0, cur["calls"] - 1)
            cur["input_tokens"] = max(0, cur["input_tokens"] - reservation["estimated_input_tokens"] + act_in)
            cur["output_tokens"] = max(0, cur["output_tokens"] - reservation["estimated_output_tokens"] + act_out)
            cur["usd"] = round(max(0.0, cur["usd"] - reservation["estimated_usd"] + act_usd), 6)
            self._save(cur)
            return cur

    def record(self, input_tokens, output_tokens):
        with self._locked():
            cur = self.load()
            cur["calls"] += 1
            cur["input_tokens"] += int(input_tokens)
            cur["output_tokens"] += int(output_tokens)
            cur["usd"] = round(cur["usd"] + self.estimate_usd(input_tokens, output_tokens), 6)
            self._save(cur)
            return cur

    def mark_rested(self, seat_id):
        """Return True the first time `seat_id` reports resting on the current UTC day."""
        with self._locked():
            cur = self.load()
            rested = list(cur.get("rested_seats") or [])
            if seat_id in rested:
                return False
            rested.append(seat_id)
            cur["rested_seats"] = rested
            self._save(cur)
            return True
