"""Persistent daily UTC budget guard preventing runaway LLM token or USD spend."""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import time

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class BudgetExceededError(RuntimeError):
    """Raised before making a model call when a hard daily ceiling would be breached."""


class BudgetCorruptedError(BudgetExceededError):
    """Raised when an existing budget ledger file is unreadable or malformed (fail-closed)."""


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

    @staticmethod
    def _validate_utc_date(date_val, label):
        if not isinstance(date_val, str) or not _DATE_RE.fullmatch(date_val):
            raise ValueError(f"budget ledger invalid YYYY-MM-DD {label}")
        try:
            parsed = datetime.strptime(date_val, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(f"budget ledger invalid calendar date {label}: {date_val!r}") from exc
        if parsed.strftime("%Y-%m-%d") != date_val:
            raise ValueError(f"budget ledger non-canonical calendar date {label}: {date_val!r}")

    @staticmethod
    def _validate_counters(entry, label):
        if not isinstance(entry, dict):
            raise ValueError(f"{label} must be a JSON object")
        for key in ("calls", "input_tokens", "output_tokens"):
            val = entry.get(key)
            if type(val) is not int or val < 0:
                raise ValueError(f"{label} field '{key}' must be a non-negative integer")
        usd = entry.get("usd")
        if not isinstance(usd, (int, float)) or type(usd) is bool:
            raise ValueError(f"{label} field 'usd' must be a finite non-negative number")
        try:
            usd_f = float(usd)
        except (OverflowError, ValueError) as exc:
            raise ValueError(f"{label} field 'usd' is out of float range") from exc
        if not math.isfinite(usd_f) or usd_f < 0.0:
            raise ValueError(f"{label} field 'usd' must be a finite non-negative number")

    @classmethod
    def _validate_loaded_ledger(cls, data):
        cls._validate_counters(data, "budget ledger")
        cls._validate_utc_date(data.get("date"), "'date'")
        rested = data.get("rested_seats", [])
        if not isinstance(rested, list) or not all(isinstance(s, str) for s in rested):
            raise ValueError("budget ledger field 'rested_seats' must be a list of strings")
        hist = data.get("history")
        if hist is not None:
            if not isinstance(hist, dict):
                raise ValueError("budget ledger field 'history' must be an object when present")
            for hday, entry in hist.items():
                cls._validate_utc_date(hday, f"history key {hday!r}")
                cls._validate_counters(entry, f"budget ledger history[{hday!r}]")

    def load(self):
        day = self._today()
        history = {}
        if os.path.lexists(self.path):
            try:
                raw = self.path.read_text(encoding="utf-8")
                data = json.loads(raw)
                self._validate_loaded_ledger(data)
            except (OSError, ValueError, TypeError, OverflowError) as exc:
                raise BudgetCorruptedError(
                    f"budget ledger {self.path} is corrupted or unreadable ({type(exc).__name__}: {exc}); "
                    "pausing paid calls without overwriting existing ledger"
                ) from exc
            if data["date"] == day:
                return data
            prev_day = data["date"]
            prev_hist = data.get("history")
            if isinstance(prev_hist, dict):
                history.update(prev_hist)
            history[prev_day] = {
                "calls": data["calls"],
                "input_tokens": data["input_tokens"],
                "output_tokens": data["output_tokens"],
                "usd": float(data["usd"]),
            }
            # Retain at most the 7 most recent prior UTC days for cross-midnight reconciliation
            for stale in sorted(history)[:-7]:
                history.pop(stale, None)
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
