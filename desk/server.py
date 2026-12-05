"""Proof desk WSGI application. Run python -m desk.server behind an HTTPS proxy."""

from hashlib import sha256
import hmac
from http import HTTPStatus
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server

from . import auth, public
from .ledger import DeskError, Ledger, PREFIX, required

ROOT = Path(__file__).resolve().parents[1]
MAX_BODY = 8192


def signed(body, env, key, now):
    stamp = env.get("HTTP_X_PBQP_TIMESTAMP", "")
    signature = env.get("HTTP_X_PBQP_SIGNATURE", "")
    if not re.fullmatch(r"[0-9]{1,12}", stamp) or abs(now - int(stamp)) > 300:
        raise DeskError(401, "missing or stale receipt signature")
    expected = hmac.new(key, stamp.encode() + b"." + body, sha256).hexdigest()
    if not re.fullmatch(r"sha256=[a-f0-9]{64}", signature) or not hmac.compare_digest(
        "sha256=" + expected, signature
    ):
        raise DeskError(401, "invalid receipt signature")


def post_body(env):
    if env.get("CONTENT_TYPE", "").partition(";")[0].lower() != "application/json":
        raise DeskError(415, "POST requires application/json")
    length = env.get("CONTENT_LENGTH", "")
    if not re.fullmatch(r"[0-9]{1,10}", length):
        raise DeskError(411, "Content-Length required")
    if int(length) > MAX_BODY:
        raise DeskError(413, "body too large")
    data = env["wsgi.input"].read(int(length))
    required(len(data) == int(length), "incomplete body")
    return data


def fields(raw):
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise DeskError(400, "invalid JSON") from None
    required(type(data) is dict, "expected a JSON object")
    return data


class Application:
    def __init__(self, ledger, client_id, key, clock=time.time):
        if not client_id or len(key) < 32:
            raise ValueError(
                "configure a GitHub OAuth client ID and a receipt secret of at least 32 bytes"
            )
        self.ledger, self.client_id, self.key, self.clock = (
            ledger,
            client_id,
            key,
            clock,
        )

    def route(self, env):
        path, method = env["PATH_INFO"], env["REQUEST_METHOD"]
        routes = {
            "/desk/next": "GET",
            "/desk/beat": "POST",
            "/desk/release": "POST",
            "/desk/lease": "GET",
            "/desk/receipts": "POST",
            **public.ROUTES,
            "/desk/login/start": "POST",
            "/desk/login/finish": "POST",
        }
        if path not in routes:
            raise DeskError(404, "unknown desk endpoint")
        if method != routes[path]:
            raise DeskError(405, "use " + routes[path])
        try:
            query = parse_qs(
                env.get("QUERY_STRING", ""), max_num_fields=12, keep_blank_values=True
            )
        except ValueError:
            raise DeskError(400, "too many query fields") from None
        required(method == "GET" or not query, "POST options must be in the JSON body")
        required(all(len(v) == 1 for v in query.values()), "duplicate query option")
        args = {k: v[0] for k, v in query.items()}
        if path in public.ROUTES:
            return public.public_read(self.ledger, path, args, int(self.clock()))
        raw = post_body(env) if method == "POST" else None
        if path == "/desk/receipts":
            signed(raw, env, self.key, int(self.clock()))
            event = fields(raw)
            with self.ledger.tx() as c:
                result = self.ledger.receipt(c, event)
            if result["state"] == "conflict":
                raise DeskError(409, "conflicting receipt", **result)
            return result
        if raw is not None:
            body = fields(raw)
            required(not (args.keys() & body.keys()), "option in both body and URL")
            args.update(body)
        if path == "/desk/login/start":
            return auth.start(self.client_id)
        if path == "/desk/login/finish":
            code = args.get("device_code")
            required(
                isinstance(code, str) and 1 <= len(code) <= 512, "invalid device code"
            )
            identity = auth.finish(self.client_id, code)
            with self.ledger.tx() as c:
                return {
                    "token": auth.mint(c, identity, int(self.clock())),
                    "login": identity["login"],
                }
        header = env.get("HTTP_AUTHORIZATION", "")
        if not header.startswith("Bearer ") or len(header) > 512:
            raise DeskError(401, "a desk session is required")
        with self.ledger.tx() as c:
            # Reading the body and waiting for the writer lock can outlast a lease.
            now = int(self.clock())
            actor = auth.identify(c, header[7:], now)
            if not actor:
                raise DeskError(401, "unknown or expired desk session")
            if path == "/desk/next":
                required(
                    set(args)
                    <= {
                        "model",
                        "level",
                        "unit",
                        "program",
                        "kind",
                        "mode",
                        "another",
                        "handle",
                    },
                    "unknown next option",
                )
                if (
                    "handle" in args
                    and args["handle"].lower() != actor["login"].lower()
                ):
                    raise DeskError(
                        403, "handle must match the signed-in GitHub account"
                    )
                required(
                    args.get("another", "0") in ("0", "1"), "another must be 0 or 1"
                )
                return self.ledger.next(
                    c,
                    actor,
                    now,
                    model=args.get("model", "unknown"),
                    unit=args.get("unit"),
                    program=args.get("program"),
                    level=args.get("level"),
                    kind=args.get("kind"),
                    mode=args.get("mode"),
                    another=args.get("another") == "1",
                )
            lid = args.get("id" if path == "/desk/lease" else "lease")
            required(
                isinstance(lid, str) and re.fullmatch(r"[a-f0-9]{32}", lid),
                "invalid lease ID",
            )
            if path == "/desk/lease":
                return self.ledger.lease(c, lid, actor, now)
            reason = args.get("reason") if path == "/desk/release" else None
            if path == "/desk/release":
                required(isinstance(reason, str), "release reason is required")
            return self.ledger.update(c, actor, now, lid, reason)

    def __call__(self, env, start_response):
        try:
            status, result = 200, self.route(env)
        except DeskError as exc:
            status, result = exc.status, {"error": str(exc), **exc.details}
        except auth.AuthError as exc:
            status, result = exc.status, {"error": exc.code}
        except sqlite3.OperationalError:
            logging.exception("desk storage unavailable")
            status, result = 503, {"error": "storage unavailable; retry later"}
        except Exception:
            logging.exception("desk request failed")
            status, result = 500, {"error": "desk unavailable"}
        plain = isinstance(result, str)
        out = (
            result if plain else json.dumps(result, ensure_ascii=False, allow_nan=False)
        ).encode()
        headers = [
            (
                "Content-Type",
                ("text/plain" if plain else "application/json") + "; charset=utf-8",
            ),
            ("Content-Length", str(len(out))),
            ("Cache-Control", "no-store"),
        ]
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [out]


def configured():
    db = Path(os.environ["PBQP_DESK_DB"])
    if not db.is_absolute() or not db.parent.is_dir():
        raise ValueError(
            "PBQP_DESK_DB must name a database in an existing absolute, persistent directory"
        )

    # Only committed files count as already landed; stray local proofs never close units.
    def git(*args):
        return subprocess.check_output(["git", "-C", ROOT, *args])

    rev = git("rev-parse", "HEAD").decode().strip()
    catalog = json.loads(git("show", rev + ":units/season-1.json"))
    landed = (
        git("ls-tree", "-rz", "--name-only", rev, "--", PREFIX).decode().split("\0")
    )
    repo = os.environ.get("PBQP_DESK_REPO", "xi-zhao/pequalbqp-proofs")
    return Application(
        # The advertised PR target is metadata. Actions verifies the repository's default branch.
        Ledger(
            db,
            catalog["units"],
            repo,
            landed,
            base_branch=os.environ.get("PBQP_DESK_BASE_BRANCH", "main"),
        ),
        os.environ["PBQP_GITHUB_CLIENT_ID"],
        os.environ["PBQP_DESK_RECEIPT_KEY"].encode(),
    )


if __name__ == "__main__":
    os.umask(0o077)
    with make_server(
        "127.0.0.1", int(os.environ.get("PORT", "8099")), configured()
    ) as server:
        server.serve_forever()
