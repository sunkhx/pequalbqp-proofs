"""HMAC-signed HTTP client for Desk /desk/fleet/* endpoints (stdlib only)."""

from hashlib import sha256
import hmac
import json
import time
import urllib.request


USER_AGENT = "pbqp-fleet/1"


def sign_headers(key_bytes, body_bytes, *, now=None):
    stamp = str(int(time.time() if now is None else now))
    sig = hmac.new(key_bytes, stamp.encode() + b"." + body_bytes, sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "X-PBQP-Timestamp": stamp,
        "X-PBQP-Signature": f"sha256={sig}",
    }


class FleetDeskClient:
    def __init__(self, desk_url, fleet_key_bytes, *, timeout=15):
        self.base = desk_url.rstrip("/")
        self.key = fleet_key_bytes
        self.timeout = timeout

    def _post(self, path, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = sign_headers(self.key, body)
        req = urllib.request.Request(f"{self.base}{path}", data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_board(self, program=None):
        qs = f"?program={program}" if program else ""
        req = urllib.request.Request(
            f"{self.base}/desk/board{qs}",
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def heartbeat(
        self,
        seat_id,
        *,
        name=None,
        role="prover",
        model="unknown",
        status="active",
        sub_lead=False,
        current_unit=None,
        planned_work=None,
        note=None,
        ttl_s=600,
    ):
        payload = {
            "seat_id": seat_id,
            "name": name or seat_id,
            "role": role,
            "model": model,
            "status": status,
            "sub_lead": bool(sub_lead),
            "current_unit": current_unit,
            "planned_work": planned_work,
            "note": note,
            "ttl_s": int(ttl_s),
        }
        return self._post("/desk/fleet/heartbeat", payload)

    def message(self, from_seat, to_seat, text, *, kind="note", unit_id=None):
        payload = {
            "from_seat": from_seat,
            "to_seat": to_seat,
            "kind": kind,
            "unit_id": unit_id,
            "text": text[:500],
        }
        return self._post("/desk/fleet/message", payload)
