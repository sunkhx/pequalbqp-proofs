"""Read-only loaders for notes/, methods/, content/, and Lean 4 vocabulary index."""

from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")
_DECL_RE = re.compile(
    r"^(?:(?:private|protected|noncomputable|unsafe|partial)\s+)*"
    r"(def|abbrev|structure|inductive|class|theorem|lemma)\s+"
    r"([A-Za-z_][A-Za-z0-9_.']*)"
)
_INLINE_MD_RE = re.compile(
    r"(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\((?:https://[^)\s]+|/[^)\s]*)\))"
)


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _parse_frontmatter(raw):
    lines = raw.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, raw
    meta = {}
    end = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end = idx
            break
        key, sep, val = lines[idx].partition(":")
        if sep:
            meta[key.strip()] = val.strip()
    if end is None:
        return {}, raw
    return meta, "\n".join(lines[end + 1 :]).strip()


def _render_inline(text):
    parts = []
    pos = 0
    for m in _INLINE_MD_RE.finditer(text):
        if m.start() > pos:
            parts.append(escape(text[pos : m.start()]))
        tok = m.group(0)
        if tok.startswith("`") and tok.endswith("`"):
            parts.append(f'<code class="inline-code">{escape(tok[1:-1])}</code>')
        elif tok.startswith("**") and tok.endswith("**"):
            parts.append(f"<strong>{escape(tok[2:-2])}</strong>")
        else:
            label, _, url = tok[1:-1].partition("](")
            parts.append(
                f'<a href="{escape(url, quote=True)}">{escape(label)}</a>'
            )
        pos = m.end()
    if pos < len(text):
        parts.append(escape(text[pos:]))
    return "".join(parts)


def render_markdown_safe(md):
    """Render a strict safe subset of Markdown to HTML (all raw text escaped)."""
    lines = md.replace("\r\n", "\n").split("\n")
    out = []
    in_code = False
    code_buf = []
    list_tag = None
    para_buf = []

    def flush_para():
        if para_buf:
            out.append(f"<p>{_render_inline(' '.join(para_buf))}</p>")
            para_buf.clear()

    def flush_list():
        nonlocal list_tag
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = None

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_para()
            flush_list()
            if in_code:
                out.append(
                    f'<pre class="wrap"><code>{escape(chr(10).join(code_buf))}</code></pre>'
                )
                code_buf.clear()
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(line)
            continue
        if not stripped:
            flush_para()
            flush_list()
            continue
        if stripped.startswith("### "):
            flush_para()
            flush_list()
            out.append(f"<h4>{_render_inline(stripped[4:])}</h4>")
        elif stripped.startswith("## "):
            flush_para()
            flush_list()
            out.append(f"<h3>{_render_inline(stripped[3:])}</h3>")
        elif stripped.startswith("# "):
            flush_para()
            flush_list()
            out.append(f"<h2>{_render_inline(stripped[2:])}</h2>")
        elif stripped.startswith("- ") or stripped.startswith("* "):
            flush_para()
            if list_tag != "ul":
                flush_list()
                list_tag = "ul"
                out.append("<ul>")
            out.append(f"<li>{_render_inline(stripped[2:])}</li>")
        elif re.match(r"^[0-9]+\.\s+", stripped):
            flush_para()
            if list_tag != "ol":
                flush_list()
                list_tag = "ol"
                out.append("<ol>")
            item_txt = re.sub(r"^[0-9]+\.\s+", "", stripped)
            out.append(f"<li>{_render_inline(item_txt)}</li>")
        else:
            flush_list()
            para_buf.append(stripped)

    if in_code and code_buf:
        out.append(
            f'<pre class="wrap"><code>{escape(chr(10).join(code_buf))}</code></pre>'
        )
    flush_para()
    flush_list()
    return "\n".join(out)


@lru_cache(maxsize=4)
def load_notes(root=ROOT):
    notes_dir = Path(root) / "notes"
    if not notes_dir.is_dir():
        return ()
    items = []
    for path in sorted(notes_dir.glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        meta, body = _parse_frontmatter(raw)
        slug = meta.get("slug") or path.stem
        if not SLUG_RE.fullmatch(slug):
            continue
        units = [
            u.strip()
            for u in meta.get("units", "").split(",")
            if u.strip()
        ]
        items.append(
            {
                "id": meta.get("id") or slug.split("-", 2)[0],
                "slug": slug,
                "path": f"notes/{path.name}",
                "sha256": sha256(raw.encode("utf-8")).hexdigest(),
                "title_zh": meta.get("title_zh") or meta.get("title_en") or slug,
                "title_en": meta.get("title_en") or meta.get("title_zh") or slug,
                "summary_zh": meta.get("summary_zh") or "",
                "summary_en": meta.get("summary_en") or "",
                "date": meta.get("date") or "",
                "status": meta.get("status") or "draft",
                "track": meta.get("track") or "end",
                "units": units,
                "body_md": body,
                "body_html": render_markdown_safe(body),
            }
        )
    return tuple(items)


def paper_credits(note, board, surplus=()):
    """Compute live attribution strictly from settled ledger receipts & surplus credits."""
    cited = set(note.get("units", ()))
    by_actor = defaultdict(
        lambda: {
            "actor_id": 0,
            "login": "",
            "points": 0,
            "settled_proofs": 0,
            "surplus_proofs": 0,
            "prs": [],
            "units": [],
        }
    )
    total_points = 0
    settled_rows = []
    for row in board.get("contributions", ()):
        if row["unit_id"] not in cited:
            continue
        settled_rows.append(row)
        total_points += row["points"]
        a = by_actor[row["actor_id"]]
        a["actor_id"] = row["actor_id"]
        a["login"] = row["login"]
        a["points"] += row["points"]
        a["settled_proofs"] += 1
        a["prs"].append(row["pr"])
        if row["unit_id"] not in a["units"]:
            a["units"].append(row["unit_id"])
    surplus_rows = []
    for row in surplus or ():
        if row["unit_id"] not in cited:
            continue
        surplus_rows.append(row)
        a = by_actor[row["actor_id"]]
        a["actor_id"] = row["actor_id"]
        a["login"] = row["login"]
        a["surplus_proofs"] += 1
        if row["pr"] not in a["prs"]:
            a["prs"].append(row["pr"])
        if row["unit_id"] not in a["units"]:
            a["units"].append(row["unit_id"])
    authors = sorted(
        by_actor.values(),
        key=lambda x: (-x["points"], -x["settled_proofs"], x["login"].casefold()),
    )
    for a in authors:
        a["prs"] = sorted(a["prs"])
        a["units"] = sorted(a["units"])
    landed_units = sorted({r["unit_id"] for r in settled_rows})
    return {
        "note_id": note["id"],
        "slug": note["slug"],
        "cited_units": list(note["units"]),
        "landed_units": landed_units,
        "landed_count": len(landed_units),
        "cited_count": len(note["units"]),
        "total_points": total_points,
        "settled_count": len(settled_rows),
        "surplus_count": len(surplus_rows),
        "authors": authors,
    }


@lru_cache(maxsize=4)
def load_methods(root=ROOT):
    methods_dir = Path(root) / "methods"
    if not methods_dir.is_dir():
        return ()
    out = []
    for path in sorted(methods_dir.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        raw = path.read_text(encoding="utf-8")
        title = path.stem
        for line in raw.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
        first_para = ""
        for line in raw.splitlines():
            s = line.strip()
            if s and not s.startswith("#") and not s.startswith("- "):
                first_para = s
                break
        out.append(
            {
                "path": rel,
                "title": title,
                "summary": first_para[:220],
                "sha256": sha256(raw.encode("utf-8")).hexdigest()[:12],
            }
        )
    return tuple(out)


@lru_cache(maxsize=4)
def load_news(root=ROOT):
    data = _read_json(Path(root) / "content" / "news.json", [])
    return tuple(data) if isinstance(data, list) else ()


@lru_cache(maxsize=4)
def load_letters(root=ROOT):
    data = _read_json(Path(root) / "content" / "letters.json", [])
    return tuple(data) if isinstance(data, list) else ()


@lru_cache(maxsize=4)
def load_sponsors(root=ROOT):
    data = _read_json(Path(root) / "content" / "sponsors.json", {})
    if not isinstance(data, dict):
        return {"acknowledgments": [], "paid_sponsors": []}
    return {
        "acknowledgments": list(data.get("acknowledgments") or []),
        "paid_sponsors": list(data.get("paid_sponsors") or []),
    }


@lru_cache(maxsize=4)
def load_strategy_notes(root=ROOT):
    data = _read_json(Path(root) / "content" / "strategy_notes.json", [])
    return tuple(data) if isinstance(data, list) else ()


@lru_cache(maxsize=4)
def index_vocabulary(root=ROOT):
    """Statically extract public Lean 4 declarations from Defs/ and Library/."""
    base = Path(root) / "lean" / "PEqualBQP"
    entries = []
    for folder in ("Defs", "Library"):
        d = base / folder
        if not d.is_dir():
            continue
        for path in sorted(d.glob("*.lean")):
            raw = path.read_text(encoding="utf-8")
            file_sha = sha256(raw.encode("utf-8")).hexdigest()[:12]
            rel = path.relative_to(root).as_posix()
            mod = f"PEqualBQP.{folder}.{path.stem}"
            lines = raw.splitlines()
            doc_lines = []
            in_doc = False
            for idx, line in enumerate(lines, start=1):
                s = line.strip()
                if s.startswith("/--"):
                    doc_lines = [s[3:].removesuffix("-/").strip()]
                    in_doc = not s.endswith("-/")
                    continue
                if in_doc:
                    if "-/" in s:
                        doc_lines.append(s.split("-/", 1)[0].strip())
                        in_doc = False
                    else:
                        doc_lines.append(s)
                    continue
                if line and not line[0].isspace():
                    m = _DECL_RE.match(line)
                    if m and not line.startswith("private "):
                        kind, name = m.group(1), m.group(2)
                        sig_parts = [s]
                        if ":=" not in s and "where" not in s and idx < len(lines):
                            nxt = lines[idx].strip()
                            if nxt and not nxt.startswith("--"):
                                sig_parts.append(nxt)
                        sig = " ".join(sig_parts).split(":=", 1)[0].strip()
                        if len(sig) > 180:
                            sig = sig[:177] + "..."
                        doc = " ".join(p for p in doc_lines if p)[:240]
                        entries.append(
                            {
                                "name": name,
                                "kind": kind,
                                "module": mod,
                                "group": folder,
                                "path": rel,
                                "line": idx,
                                "signature": sig,
                                "doc": doc,
                                "file_sha256": file_sha,
                            }
                        )
                        doc_lines = []
                    elif s and not s.startswith("@[") and not s.startswith("--"):
                        doc_lines = []
    return tuple(entries)
