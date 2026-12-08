"""Persistent daily UTC budget guard preventing runaway LLM token or USD spend."""

from datetime import datetime, timezone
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
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if data.get("date") == day:
                    return data
            except (OSError, ValueError):
                pass
        return {
            "date": day,
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "usd": 0.0,
            "rested_seats": [],
        }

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

    def check_allowed(self, *, estimated_input_tokens=0, estimated_output_tokens=0):
        cur = self.load()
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
        return cur

    def record(self, input_tokens, output_tokens):
        cur = self.load()
        cur["calls"] += 1
        cur["input_tokens"] += int(input_tokens)
        cur["output_tokens"] += int(output_tokens)
        cur["usd"] = round(cur["usd"] + self.estimate_usd(input_tokens, output_tokens), 6)
        self._save(cur)
        return cur

    def mark_rested(self, seat_id):
        """Return True the first time `seat_id` reports resting on the current UTC day."""
        cur = self.load()
        rested = list(cur.get("rested_seats") or [])
        if seat_id in rested:
            return False
        rested.append(seat_id)
        cur["rested_seats"] = rested
        self._save(cur)
        return True
