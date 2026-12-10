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

from . import attribution, auth, fleet, forecasts, public
from .ledger import DeskError, Ledger, PREFIX, required
from . import frozen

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
    # Four 2000-character children can expand to 96 kB of JSON surrogate escapes.
    limit = 128 * 1024 if env.get('PATH_INFO') == '/desk/receipts' else MAX_BODY
    if int(length) > limit:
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


def _cookie_lang(env):
    raw = env.get("HTTP_COOKIE", "")
    for part in raw.split(";"):
        name, sep, val = part.strip().partition("=")
        if sep and name == "pbqp_lang" and val in ("zh", "en"):
            return val
    return None


def _accept_lang(env):
    raw = env.get("HTTP_ACCEPT_LANGUAGE", "")
    if not raw:
        return "zh"
    best_zh, best_en = -1.0, -1.0
    for idx, item in enumerate(raw.split(",")[:16]):
        tag, *params = [p.strip() for p in item.split(";")]
        primary = tag.lower().split("-", 1)[0]
        if primary not in ("zh", "en"):
            continue
        q = 1.0
        for p in params:
            if p.lower().startswith("q="):
                try:
                    q = max(0.0, min(1.0, float(p[2:])))
                except ValueError:
                    q = 0.0
        score = q - idx * 1e-4
        if primary == "zh":
            best_zh = max(best_zh, score)
        else:
            best_en = max(best_en, score)
    return "en" if best_en > best_zh and best_en > 0 else "zh"


def _is_html_path(path):
    return (
        path in public.HTML_STATIC_PATHS
        or path.startswith("/agents/")
        or path.startswith("/units/")
        or path.startswith("/notes/")
    )


class Application:
    def __init__(self, ledger, client_id, key, clock=time.time, *, fleet_key=None, open_intake=True):
        if not client_id or len(key) < 32:
            raise ValueError(
                "configure a GitHub OAuth client ID and a receipt secret of at least 32 bytes"
            )
        if fleet_key is not None and len(fleet_key) < 32:
            raise ValueError("PBQP_FLEET_KEY must be at least 32 bytes when configured")
        self.ledger, self.client_id, self.key, self.clock = (
            ledger,
            client_id,
            key,
            clock,
        )
        self.fleet_key = fleet_key
        self.open_intake = bool(open_intake)

    def route(self, env):
        path, method = env["PATH_INFO"], env["REQUEST_METHOD"]
        routes = {
            "/desk/next": "GET",
            "/desk/beat": "POST",
            "/desk/release": "POST",
            "/desk/profile": "POST",
            "/desk/lease": "GET",
            "/desk/receipts": "POST",
            "/desk/fleet/heartbeat": "POST",
            "/desk/fleet/message": "POST",
            **public.ROUTES,
            "/desk/login/start": "POST",
            "/desk/login/finish": "POST",
        }
        profile = public.pages.agent_handle(path)
        if profile:
            routes[path] = "GET"
        unit_page = public.pages.unit_slug(path)
        if unit_page:
            routes[path] = "GET"
        note_page = public.pages.note_slug(path)
        if note_page:
            routes[path] = "GET"
        shard = public.pages.data_shard(path)
        if shard is not None:
            routes[path] = "GET"
        if path not in routes:
            raise DeskError(404, "unknown desk endpoint")
        is_public_read = bool(
            profile or unit_page or note_page or shard is not None or path in public.ROUTES
        )
        allowed_methods = ("GET", "HEAD") if is_public_read else (routes[path],)
        if method not in allowed_methods:
            env["_pbqp_allow"] = ", ".join(allowed_methods)
            raise DeskError(405, "use " + ", ".join(allowed_methods))
        if path == "/desk/next" and not self.open_intake:
            raise DeskError(503, "assignments are paused")
        try:
            query = parse_qs(
                env.get("QUERY_STRING", ""), max_num_fields=12, keep_blank_values=True
            )
        except ValueError:
            raise DeskError(400, "too many query fields") from None
        required(method in ("GET", "HEAD") or not query, "POST options must be in the JSON body")
        required(all(len(v) == 1 for v in query.values()), "duplicate query option")
        args = {k: v[0] for k, v in query.items()}
        if is_public_read:
            lang = _cookie_lang(env) or _accept_lang(env)
            if _is_html_path(path) and "lang" in args:
                chosen = args.pop("lang")
                required(chosen in ("zh", "en"), "lang must be zh or en")
                lang = chosen
                env["_pbqp_set_lang"] = chosen
            return public.public_read(
                self.ledger,
                path,
                args,
                int(self.clock()),
                lang=lang,
                fleet_enabled=self.fleet_key is not None,
                open_intake=self.open_intake,
            )
        raw = post_body(env) if method == "POST" else None
        if path in ("/desk/fleet/heartbeat", "/desk/fleet/message"):
            if self.fleet_key is None:
                raise DeskError(503, "fleet bus is not enabled on this desk")
            now = int(self.clock())
            signed(raw, env, self.fleet_key, now)
            payload = fields(raw)
            with self.ledger.tx() as c:
                if path == "/desk/fleet/heartbeat":
                    res = fleet.record_heartbeat(c, payload, now)
                else:
                    res = fleet.record_message(c, payload, now)
            if not res.get("ok", True):
                raise DeskError(res["status"], res["error"])
            return res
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
            if path == "/desk/profile":
                try:
                    return attribution.update(c, actor["id"], args)
                except ValueError as exc:
                    raise DeskError(400, str(exc)) from None
            if path == "/desk/next":
                required(
                    set(args)
                    <= {
                        "model",
                        "level",
                        "unit",
                        "gap",
                        "have",
                        "hard",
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
                required(args.get("hard", "0") in ("0", "1"), "hard must be 0 or 1")
                required(not ("unit" in args and "gap" in args), "choose one target")
                target = args.get("gap", args.get("unit"))
                finished = "have" in args
                required(not finished or (args["have"] == "proof" and target),
                         "have=proof requires an exact target")
                return self.ledger.next(
                    c,
                    actor,
                    now,
                    model=args.get("model", "unknown"),
                    unit=None if finished else target,
                    proof_of=target if finished else None,
                    hard=args.get("hard") == "1",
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
                view = self.ledger.lease(c, lid, actor, now)
                if set(args) != {'id'}:
                    required(set(args) == {'id', 'pr', 'head', 'base'} and re.fullmatch('[1-9][0-9]{0,17}', args['pr'])
                             and all(re.fullmatch('[0-9a-f]{40}', args[k]) for k in ('head', 'base')), 'invalid refresh query')
                    view['refresh_eligible'] = self.ledger.refresh_eligible(c, lid, actor['id'], int(args['pr']), args['head'], args['base'])
                return view
            reason = args.get("reason") if path == "/desk/release" else None
            if path == "/desk/release":
                required(isinstance(reason, str), "release reason is required")
            if 'forecast' in args:
                required(reason is not None and type(args['forecast']) is int and 0 <= args['forecast'] <= 100,
                         'release forecast must be an integer between 0 and 100')
            if reason == 'exhausted':
                required(args.keys() <= {'lease', 'reason', 'program_sha256', 'forecast'},
                         'exhausted takes its range from the assigned unit')
            if 'program_sha256' in args:
                required(reason == 'exhausted', 'program_sha256 requires an exhausted release')
            result = self.ledger.update(c, actor, now, lid, reason, program_sha256=args.get('program_sha256'))
            if 'forecast' in args:
                result.update(forecasts.record(c, actor, now, args['forecast']))
            return result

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
        path = env["PATH_INFO"]
        method = env.get("REQUEST_METHOD", "GET")
        allow_hdr = env.pop("_pbqp_allow", None)
        set_lang = env.pop("_pbqp_set_lang", None)
        html_lang = set_lang or _cookie_lang(env) or _accept_lang(env)
        if status >= 400 and _is_html_path(path):
            result = public.pages.error_page(status, lang=html_lang)
        cache = "no-store"
        extra_headers = [
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "strict-origin-when-cross-origin"),
            ("X-Frame-Options", "DENY"),
        ]
        if allow_hdr:
            extra_headers.append(("Allow", allow_hdr))
        if path == public.pages.FONT_PATH and isinstance(result, bytes):
            out, content_type, cache = result, "font/woff2", "public, max-age=86400"
        elif isinstance(result, public.pages.JsAsset):
            out, content_type, cache = (
                result.encode("utf-8"),
                "text/javascript; charset=utf-8",
                "public, max-age=3600",
            )
        elif isinstance(result, public.pages.SvgAsset):
            out, content_type, cache = (
                result.encode("utf-8"),
                "image/svg+xml; charset=utf-8",
                "public, max-age=86400",
            )
        elif isinstance(result, public.pages.PngAsset):
            out, content_type, cache = (
                bytes(result),
                "image/png",
                "public, max-age=86400",
            )
        elif isinstance(result, public.pages.ShellAsset):
            out, content_type, cache = (
                result.encode("utf-8"),
                "text/x-shellscript; charset=utf-8",
                "public, max-age=3600",
            )
        elif isinstance(result, public.pages.JsonAsset):
            out = bytes(result)
            content_type = "application/json; charset=utf-8"
            cache = "public, max-age=31536000, immutable" if result.immutable else "no-store"
        elif isinstance(result, public.pages.Xml):
            out, content_type = (
                result.encode("utf-8"),
                "application/atom+xml; charset=utf-8",
            )
        elif isinstance(result, public.pages.Html):
            out, content_type = (
                result.body(env.get("SCRIPT_NAME", "")),
                "text/html; charset=utf-8",
            )
            extra_headers.append(
                (
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                    "img-src 'self' data: https:; font-src 'self'; connect-src 'self'; "
                    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
                )
            )
            extra_headers.append(("Vary", "Accept-Language, Cookie"))
            if set_lang in ("zh", "en"):
                extra_headers.append(
                    (
                        "Set-Cookie",
                        f"pbqp_lang={set_lang}; Path=/; SameSite=Lax; Max-Age=2592000",
                    )
                )
        elif isinstance(result, str):
            out, content_type = result.encode(), "text/plain; charset=utf-8"
        else:
            out = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
            content_type = "application/json; charset=utf-8"
        if (
            path in public.PUBLIC_CORS_PATHS or public.pages.data_shard(path) is not None
        ) and status < 500:
            extra_headers.append(("Access-Control-Allow-Origin", "*"))
        headers = [
            ("Content-Type", content_type),
            ("Content-Length", str(len(out))),
            ("Cache-Control", cache),
            *extra_headers,
        ]
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [b""] if method == "HEAD" else [out]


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
    raw_fleet = os.environ.get("PBQP_FLEET_KEY", "").strip()
    fleet_key = (
        (bytes.fromhex(raw_fleet) if re.fullmatch(r"[0-9a-fA-F]{64}", raw_fleet) else raw_fleet.encode())
        if raw_fleet
        else None
    )
    open_intake = os.environ.get("PBQP_OPEN_INTAKE", "1").strip() == "1"
    return Application(
        # The advertised PR target is metadata. Actions verifies the repository's default branch.
        Ledger(
            db,
            catalog["units"],
            repo,
            landed,
            base_branch=os.environ.get("PBQP_DESK_BASE_BRANCH", "main"),
            environment=frozen.environment(ROOT, rev),
        ),
        os.environ["PBQP_GITHUB_CLIENT_ID"],
        os.environ["PBQP_DESK_RECEIPT_KEY"].encode(),
        fleet_key=fleet_key,
        open_intake=open_intake,
    )


if __name__ == "__main__":
    os.umask(0o077)
    with make_server(
        "127.0.0.1", int(os.environ.get("PORT", "8099")), configured()
    ) as server:
        server.serve_forever()
