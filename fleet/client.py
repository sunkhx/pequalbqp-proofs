"""HMAC-signed HTTP client for Desk /desk/fleet/* endpoints (stdlib only)."""

from hashlib import sha256
import hmac
import json
import time
import urllib.error
import urllib.request
import uuid


USER_AGENT = "pbqp-fleet/1"
RETRYABLE_HTTP_CODES = frozenset({408, 429, 500, 502, 503, 504})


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
    def __init__(self, desk_url, fleet_key_bytes, *, timeout=15, retries=3, backoff_s=0.5, sleeper=time.sleep):
        self.base = desk_url.rstrip("/")
        self.key = fleet_key_bytes
        self.timeout = timeout
        self.retries = max(1, int(retries))
        self.backoff_s = float(backoff_s)
        self.sleeper = sleeper
        self._last_seq = 0

    def _next_seq(self):
        seq = time.time_ns()
        if seq <= self._last_seq:
            seq = self._last_seq + 1
        self._last_seq = seq
        return seq

    def _request_with_retry(self, build_request):
        last_exc = None
        for attempt in range(self.retries):
            req = build_request()
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code not in RETRYABLE_HTTP_CODES or attempt + 1 >= self.retries:
                    raise
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                last_exc = exc
                if attempt + 1 >= self.retries:
                    raise
            self.sleeper(self.backoff_s * (2 ** attempt))
        raise last_exc  # pragma: no cover

    def _post(self, path, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        def make_req():
            headers = sign_headers(self.key, body)
            return urllib.request.Request(f"{self.base}{path}", data=body, headers=headers, method="POST")

        return self._request_with_retry(make_req)

    def get_board(self, program=None):
        qs = f"?program={program}" if program else ""
        url = f"{self.base}/desk/board{qs}"

        def make_req():
            return urllib.request.Request(
                url,
                headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            )

        return self._request_with_retry(make_req)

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
        sent_at=None,
        sent_seq=None,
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
            "sent_at": int(time.time() if sent_at is None else sent_at),
            "sent_seq": int(self._next_seq() if sent_seq is None else sent_seq),
        }
        return self._post("/desk/fleet/heartbeat", payload)

    def message(self, from_seat, to_seat, text, *, kind="note", unit_id=None, event_id=None):
        payload = {
            "from_seat": from_seat,
            "to_seat": to_seat,
            "kind": kind,
            "unit_id": unit_id,
            "text": text[:500],
            "event_id": event_id or f"evt-{uuid.uuid4().hex}",
        }
        return self._post("/desk/fleet/message", payload)
