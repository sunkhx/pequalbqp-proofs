"""Opt-in attribution by authenticated GitHub ID; never a source of contributors."""

import re

SCHEMA = """CREATE TABLE IF NOT EXISTS public_attribution (
 actor_id INTEGER NOT NULL, service TEXT NOT NULL CHECK(service IN ('x','linkedin')),
 slug TEXT NOT NULL, PRIMARY KEY(actor_id,service)
);"""
BASE = {"x": "https://x.com/", "linkedin": "https://www.linkedin.com/in/"}
SLUG = {
    "x": r"[a-zA-Z0-9_]{1,15}",
    "linkedin": r"[a-zA-Z0-9][a-zA-Z0-9-]{1,98}[a-zA-Z0-9]",
}
X_ROUTES = {
    "about",
    "account",
    "compose",
    "download",
    "explore",
    "following",
    "hashtag",
    "home",
    "i",
    "intent",
    "jobs",
    "login",
    "logout",
    "messages",
    "notifications",
    "privacy",
    "search",
    "settings",
    "share",
    "signup",
    "tos",
}


def slug(service, value):
    if not isinstance(value, str):
        raise ValueError("expected a profile handle or HTTPS profile URL")
    if value.startswith(BASE[service]):
        value = value.removeprefix(BASE[service]).removesuffix("/")
    elif service == "x":
        value = value.removeprefix("@")
    if not re.fullmatch(SLUG[service], value) or (
        service == "x" and value.lower() in X_ROUTES
    ):
        raise ValueError("invalid profile handle or URL for " + service)
    return value.lower()


def update(conn, actor_id, fields):
    if not fields or not fields.keys() <= BASE.keys():
        raise ValueError("supply x or linkedin; use null to clear a link")
    values = {k: None if v is None else slug(k, v) for k, v in fields.items()}
    for service, value in values.items():
        if value is None:
            conn.execute(
                "DELETE FROM public_attribution WHERE actor_id=? AND service=?",
                (actor_id, service),
            )
        else:
            conn.execute(
                "INSERT INTO public_attribution VALUES(?,?,?) ON CONFLICT(actor_id,service) "
                "DO UPDATE SET slug=excluded.slug",
                (actor_id, service, value),
            )
    return {
        "links": {
            k: BASE[k] + v
            for k, v in conn.execute(
                "SELECT service,slug FROM public_attribution WHERE actor_id=? ORDER BY service",
                (actor_id,),
            )
        }
    }


def attach(conn, contributors):
    # Settings alone, a session, a lease or a pending PR must never create a public identity.
    for (
        actor,
        service,
        value,
    ) in conn.execute("""SELECT actor_id,service,slug FROM public_attribution
            WHERE actor_id IN (SELECT actor_id FROM contributions UNION SELECT actor_id FROM forecasts)
            ORDER BY actor_id,service"""):
        if actor in contributors:
            contributors[actor].setdefault("links", {})[service] = BASE[service] + slug(
                service, value
            )
