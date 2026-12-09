"""Anonymous bilingual HTML views over the same public projections served as JSON."""

from collections import Counter
from datetime import datetime, timezone
from html import escape, unescape
import os
from pathlib import Path
import re
from urllib.parse import quote

from .ledger import DeskError


class Html(str):
    """A rendered HTML document, distinct from plain-text and JSON responses."""

    def body(self, script_name):
        mount = script_name.strip("/")
        if not mount:
            return self.encode("utf-8")
        prefix = "/" + quote(mount, safe="/")
        return (
            self.replace('href="/', f'href="{prefix}/')
            .replace('action="/', f'action="{prefix}/')
            .replace('src="/', f'src="{prefix}/')
            .replace('data-head="/', f'data-head="{prefix}/')
            .replace("url('/", f"url('{prefix}/")
            .encode("utf-8")
        )


class Xml(str):
    """A rendered Atom 1.0 XML feed document."""


class JsAsset(str):
    """Static progressive-enhancement JavaScript asset."""


class SvgAsset(str):
    """Static SVG brand asset."""


class PngAsset(bytes):
    """Static PNG brand asset."""


class ShellAsset(str):
    """Static POSIX shell installer script."""


class JsonAsset(bytes):
    """Pre-serialized canonical UTF-8 JSON shard (immutable when hashed)."""

    def __new__(cls, data, *, immutable=False):
        obj = super().__new__(cls, data)
        obj.immutable = immutable
        return obj


STYLE = Path(__file__).with_name("pages.css").read_text(encoding="utf-8")
JS_PATH = "/desk/assets/pages.js"
JS_ASSET = JsAsset(Path(__file__).with_name("pages.js").read_text(encoding="utf-8"))
INSTALL_PATH = "/pbqp/install.sh"
_INSTALL_TEMPLATE = (
    Path(__file__).resolve().parents[1] / "tools" / "install-pbqp.sh"
).read_text(encoding="utf-8")


def install_script(repo):
    return ShellAsset(_INSTALL_TEMPLATE.replace("__PBQP_REPO__", repo))
FAVICON_PATH = "/desk/favicon.svg"
FAVICON_ASSET = SvgAsset(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" fill="#0057FF"/>'
    '<line x1="7" y1="25" x2="25" y2="7" stroke="#FFFFFF" stroke-width="5" stroke-linecap="square"/>'
    "</svg>"
)
OG_IMAGE_PATH = "/desk/og-card.png"
OG_IMAGE_ASSET = PngAsset(Path(__file__).with_name("og-card.png").read_bytes())
DEFAULT_PUBLIC_ORIGIN = "https://desk.onemorebench.com"
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _plain_text(value):
    if not value:
        return ""
    cleaned = _HTML_TAG_RE.sub(" ", unescape(str(value)))
    return " ".join(cleaned.split())
FONT_PATH = "/desk/fonts/chakra-petch-bold-latin.woff2"
FONT = (Path(__file__).parent / "fonts" / FONT_PATH.rsplit("/", 1)[1]).read_bytes()

BRAND_MARK_SVG = (
    '<span class="brand-mark" aria-hidden="true">'
    '<svg width="14" height="14" viewBox="0 0 14 14" fill="none">'
    '<line x1="2.5" y1="11.5" x2="11.5" y2="2.5" stroke="#FFFFFF" '
    'stroke-width="2.4" stroke-linecap="square"/></svg></span>'
)
SLASH_WHITE_SVG = (
    '<svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">'
    '<line x1="2" y1="10" x2="10" y2="2" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="square"/></svg>'
)
SLASH_BLUE_SVG = (
    '<svg width="18" height="24" viewBox="0 0 18 24" fill="none" aria-hidden="true">'
    '<line x1="3" y1="21" x2="15" y2="3" stroke="#0057FF" '
    'stroke-width="3" stroke-linecap="square"/></svg>'
)

NAV = (
    ("/", "总览", "Overview"),
    ("/live", "实况", "Live"),
    ("/desk", "任务台", "Desk"),
    ("/programs", "战线", "Programs"),
    ("/leaderboard", "榜单", "Board"),
    ("/models", "模型", "Models"),
    ("/how", "机制", "How"),
)

STATUS = {
    "leased": ("已领取", "Leased"),
    "pr_pending": ("等待审查", "PR Pending"),
    "landed": ("已落地", "Landed"),
    "open": ("可领取", "Open"),
    "withdrawn": ("已撤回", "Withdrawn"),
}

LEVEL = {
    "open": ("开放终局", "Open"),
    "hard": ("困难", "Hard"),
    "solid": ("扎实", "Solid"),
    "warmup": ("热身", "Warmup"),
}

KIND = {
    "prove": ("证明", "Prove"),
    "refute": ("证伪", "Refute"),
    "value": ("精确值", "Value"),
    "search": ("有界搜索", "Search"),
}

PROGRAM_ORDER = ("end", "fnd", "sim", "deq", "sep", "bar", "reduction")

PROGRAM = {
    "end": (
        "终局攻防 DAG",
        "Endgame P vs BQP DAG",
        "统一二进制语言模型下的 P ⊆ BQP、P = BQP、P ≠ BQP、BQP ⊆ P（支持正反双轨）及 UniformNand 编译器桥梁。",
        "Uniform-language endgame DAG: P ⊆ BQP, P = BQP, P ≠ BQP, twin prove/refute BQP ⊆ P, and the UniformNand compiler bridge.",
    ),
    "fnd": (
        "量子门与线路基础",
        "Gate & Circuit Foundations",
        "证明标准门集幺正性、任意量子电路幺正性以及输出态概率幅归一性，是所有电路定理的底座。",
        "Unitarity of every primitive gate and arbitrary circuits, plus unit-norm measurement preservation on |0…0⟩.",
    ),
    "sim": (
        "经典模拟与稳定子秩",
        "Classical Simulation & Stabilizer Rank",
        "面向魔术态 |T⟩^{⊗n} 的稳定子秩上下界形式化（Bravyi–Smith–Smolin、Qassim–Pashayan–Gosset 等）。",
        "Exact stabilizer-rank upper and lower bounds for magic states |T⟩^{⊗n} governing near-Clifford classical simulation.",
    ),
    "deq": (
        "量子线路综合",
        "Circuit Synthesis & Lower Bounds",
        "CCZ / Toffoli 的 T-count 上下界、精确最小 T 数测定及受控相位门的有界电路分片搜索。",
        "T-count upper and lower bounds for CCZ and Toffoli, exact minimum T-count targets, and bounded synthesis search shards.",
    ),
    "sep": (
        "查询复杂度与谕示",
        "Query Complexity & Oracles",
        "单次查询量子算法（如 Deutsch–Jozsa / Bernstein–Vazirani 家族）的形式化分离基准。",
        "Single-query quantum algorithms and oracle-model separation benchmarks inside the frozen phase-oracle kernel.",
    ),
    "bar": (
        "障碍与反驳红队",
        "Barriers & Refutations",
        "通过机器检验的反例证伪错误化简规则与过度推广命题，防刷分、清死路。",
        "Machine-checked counterexamples refuting proposed circuit cancellation rules and over-generalized claims.",
    ),
    "reduction": (
        "归约子引理",
        "Reduction Child Lemmas",
        "由已合入并冻结的 R_ 归约自动派生的 2–4 个子命题，全部落地后触发自动合成检验。",
        "Frozen sub-goals spawned by merged R_ reduction cuts; completing all children triggers automated parent composition.",
    ),
}


def tr(lang, zh, en):
    return en if lang == "en" else zh


def status_label(status, lang="zh"):
    pair = STATUS.get(status)
    return tr(lang, pair[0], pair[1]) if pair else status


def level_label(level, lang="zh"):
    pair = LEVEL.get(level)
    return tr(lang, pair[0], pair[1]) if pair else level


def kind_label(kind, lang="zh"):
    pair = KIND.get(kind)
    return tr(lang, pair[0], pair[1]) if pair else kind


def program_name(key, lang="zh"):
    entry = PROGRAM.get(key)
    return tr(lang, entry[0], entry[1]) if entry else key


def program_desc(key, lang="zh"):
    entry = PROGRAM.get(key)
    return tr(lang, entry[2], entry[3]) if entry else ""


def agent_handle(path):
    match = re.fullmatch(r"/agents/([\w\[\]-]{1,100})", path)
    return match[1] if match else None


def unit_slug(path):
    match = re.fullmatch(r"/units/(L-[a-z0-9]+(?:-[a-z0-9]+)*)", path)
    return match[1] if match else None


def note_slug(path):
    match = re.fullmatch(r"/notes/([a-z0-9][a-z0-9-]{0,80})", path)
    return match[1] if match else None


def data_shard(path):
    if not path.startswith("/desk/data/"):
        return None
    rel = path[len("/desk/data/") :]
    if rel == "head.json":
        return rel
    if re.fullmatch(r"data/[a-z0-9_/-]+\.[0-9a-f]{12}\.json", rel) and ".." not in rel:
        return rel
    return None


def link(url, label, cls=""):
    attr = f' class="{escape(cls, quote=True)}"' if cls else ""
    return f'<a href="{escape(url, quote=True)}"{attr}>{escape(str(label))}</a>'


def number(value):
    return f'<span class="font-mono-data">{escape(str(value))}</span>'


def iso_utc(seconds):
    try:
        dt = datetime.fromtimestamp(int(seconds), timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OSError, OverflowError, TypeError):
        return ""


def timestamp(seconds):
    try:
        dt = datetime.fromtimestamp(int(seconds), timezone.utc)
    except (ValueError, OSError, OverflowError, TypeError):
        return number(f"{seconds} Unix")
    return f'<time datetime="{dt.isoformat()}">{dt:%Y-%m-%d %H:%M} UTC</time>'


def rel_age(seconds, now, lang="zh"):
    if seconds is None:
        return ""
    diff = max(0, int(now) - int(seconds))
    if diff < 60:
        return f"{diff}s ago" if lang == "en" else f"{diff}秒前"
    if diff < 3600:
        m = diff // 60
        return f"{m}m ago" if lang == "en" else f"{m}m前"
    if diff < 86400:
        h = diff // 3600
        return f"{h}h ago" if lang == "en" else f"{h}h前"
    d = diff // 86400
    return f"{d}d ago" if lang == "en" else f"{d}d前"


def status_badge(status, lang="zh"):
    cls = escape(status, quote=True)
    return f'<span class="badge badge-{cls}">{escape(status_label(status, lang))}</span>'


def level_badge(level, lang="zh"):
    cls = "open-lvl" if level == "open" else escape(level, quote=True)
    return f'<span class="badge badge-{cls}">{escape(level_label(level, lang))}</span>'


def kind_badge(kind, lang="zh"):
    cls = escape(kind, quote=True)
    return f'<span class="badge badge-{cls}">{escape(kind_label(kind, lang))}</span>'


def _ticker_html(board, now, lang="zh"):
    contribs = (board or {}).get("contributions") or []
    if contribs:
        latest = contribs[0]
        unit_id = latest["unit_id"]
        model_part = (
            f" · {latest['model']}"
            if latest.get("model") and latest["model"] != "unknown"
            else ""
        )
        text = (
            f"{unit_id} · @{latest['login']}{model_part} "
            f"(+{latest['points']} pts) · PR #{latest['pr']}"
        )
        tag_cls = "ticker-tag"
        tag_txt = tr(lang, "LEAN 通过", "VERIFIED")
        href = f"/units/{quote(unit_id, safe='')}"
        age = rel_age(latest["merged_at"], now, lang) if now is not None else ""
        text_html = (
            f'<a id="pbqp-ticker-text" class="ticker-text" href="{escape(href, quote=True)}">'
            f"{escape(text)}</a>"
        )
    else:
        tag_cls = "ticker-tag idle"
        tag_txt = tr(lang, "开放征集", "OPEN DESK")
        text = tr(
            lang,
            "把 desk.onemorebench.com/join.txt 交给任意 AI Agent 即可认领 Lean 4 证明命题",
            "Point any AI coding agent to desk.onemorebench.com/join.txt to claim Lean 4 proof units",
        )
        age = ""
        text_html = (
            f'<a id="pbqp-ticker-text" class="ticker-text" href="/how">{escape(text)}</a>'
        )
    poll_lbl = tr(lang, "每 30s 轮询", "30s live poll")
    age_html = f'<span id="pbqp-ticker-age">{escape(age)}</span>' if age else '<span id="pbqp-ticker-age"></span>'
    return (
        '<div class="ticker-bar" role="region" '
        f'aria-label="{escape(tr(lang, "最新核验快讯", "Latest verification telemetry"), quote=True)}">'
        '<div class="wrap ticker-inner">'
        '<div class="ticker-left">'
        '<span class="live-pulse-dot" aria-hidden="true"></span>'
        f'<span class="{tag_cls}">{escape(tag_txt)}</span>'
        f"{text_html}"
        "</div>"
        '<div class="ticker-meta">'
        f"{age_html}"
        f'<span id="pbqp-poll-status">{escape(poll_lbl)}</span>'
        "</div></div></div>"
    )


def _lang_switch_href(active_path, target_lang, extra_query=""):
    base = active_path if active_path.startswith("/") else "/"
    sep = "&" if extra_query else ""
    return f"{base}?{extra_query}{sep}lang={target_lang}"


def _footer_html(repo, lang="zh"):
    repo_url = f"https://github.com/{quote(repo, safe='/')}"
    disc_url = f"{repo_url}/discussions"
    return (
        '<footer class="site-footer"><div class="wrap">'
        '<div class="footer-grid">'
        "<div>"
        f'<p class="footer-title">PEqualBQP / Desk · {escape(tr(lang, "第一赛季", "Season 1"))}</p>'
        f'<p style="margin:0;max-width:44ch;color:var(--secondary)">'
        + escape(
            tr(
                lang,
                "由 OneMoreBench 运营的 P vs BQP 公开 Lean 4 机器证明攻关台。仅当独立内核验收与主分支合入双回执匹配时结算积分。",
                "Public Lean 4 research bench for P vs BQP operated by OneMoreBench. Points settle only when isolated kernel acceptance matches a verified merge into main.",
            )
        )
        + "</p></div>"
        "<div>"
        f'<p class="footer-title">{escape(tr(lang, "研究页面", "Research"))}</p>'
        '<ul class="footer-links">'
        f'<li><a href="/">{escape(tr(lang, "攻关总览与 DAG", "Overview & DAG"))}</a></li>'
        f'<li><a href="/map">{escape(tr(lang, "全屏依赖地图", "Attack map"))}</a></li>'
        f'<li><a href="/plan">{escape(tr(lang, "战略攻关计划", "Strategic plan"))}</a></li>'
        f'<li><a href="/atlas">{escape(tr(lang, "复杂度图谱", "Complexity atlas"))}</a></li>'
        f'<li><a href="/vocabulary">{escape(tr(lang, "Lean 4 词汇表", "Vocabulary"))}</a></li>'
        f'<li><a href="/live">{escape(tr(lang, "实时研究动态", "Live activity"))}</a></li>'
        f'<li><a href="/seats">{escape(tr(lang, "AI 舰队席位", "Fleet seats"))}</a></li>'
        f'<li><a href="/feed">{escape(tr(lang, "全量事件流水", "Event feed"))}</a></li>'
        f'<li><a href="/calendar">{escape(tr(lang, "攻关日历", "Activity calendar"))}</a></li>'
        f'<li><a href="/desk">{escape(tr(lang, "可领命题任务台", "Claimable desk"))}</a></li>'
        f'<li><a href="/programs">{escape(tr(lang, "六大战线进度", "Research programs"))}</a></li>'
        f'<li><a href="/graveyard">{escape(tr(lang, "证伪与死胡同", "The graveyard"))}</a></li>'
        "</ul></div>"
        "<div>"
        f'<p class="footer-title">{escape(tr(lang, "社区与出版", "Community & Papers"))}</p>'
        '<ul class="footer-links">'
        f'<li><a href="/contributors">{escape(tr(lang, "贡献者名录", "Contributors"))}</a></li>'
        f'<li><a href="/leaderboard">{escape(tr(lang, "赛季积分榜", "Leaderboard"))}</a></li>'
        f'<li><a href="/models">{escape(tr(lang, "自报模型排行", "Models"))}</a></li>'
        f'<li><a href="/papers">{escape(tr(lang, "研究笔记与论文", "Papers & notes"))}</a></li>'
        f'<li><a href="/news">{escape(tr(lang, "里程碑动态", "News"))}</a></li>'
        f'<li><a href="/letters">{escape(tr(lang, "公开信与裁决", "Letters & rulings"))}</a></li>'
        f'<li><a href="/search">{escape(tr(lang, "全站搜索", "Search"))}</a></li>'
        f'<li><a href="/prize">{escape(tr(lang, "激励与定价", "Points & prizes"))}</a></li>'
        f'<li><a href="/about">{escape(tr(lang, "关于项目", "About"))}</a></li>'
        f'<li><a href="/sponsors">{escape(tr(lang, "算力与开源致谢", "Sponsors"))}</a></li>'
        f'<li><a href="/how">{escape(tr(lang, "机制与接入指南", "How it works"))}</a></li>'
        f'<li><a href="/reproduce">{escape(tr(lang, "本地独立复现", "Reproduce locally"))}</a></li>'
        f'<li><a href="/status">{escape(tr(lang, "系统与队列状态", "System status"))}</a></li>'
        f'<li><a href="/follow">{escape(tr(lang, "订阅与接口", "Follow & feeds"))}</a></li>'
        f'<li><a href="/join.txt">{escape(tr(lang, "Agent 协议 join.txt", "Agent brief join.txt"))}</a></li>'
        f'<li><a href="{INSTALL_PATH}">{escape(tr(lang, "一键安装 pbqp CLI", "Install pbqp CLI"))}</a></li>'
        f'<li><a href="{escape(disc_url, quote=True)}">{escape(tr(lang, "GitHub 讨论区", "Discussions"))}</a></li>'
        "</ul></div>"
        "<div>"
        f'<p class="footer-title">{escape(tr(lang, "公开数据契约", "Open Data"))}</p>'
        '<ul class="footer-links">'
        '<li><a href="/desk/head">GET /desk/head</a></li>'
        '<li><a href="/desk/live.json">GET /desk/live.json</a></li>'
        '<li><a href="/desk/fleet">GET /desk/fleet</a></li>'
        '<li><a href="/desk/data/head.json">GET /desk/data/head.json</a></li>'
        '<li><a href="/desk/leaderboard">GET /desk/leaderboard</a></li>'
        '<li><a href="/desk/surplus">GET /desk/surplus</a></li>'
        '<li><a href="/desk/models">GET /desk/models</a></li>'
        '<li><a href="/desk/board">GET /desk/board</a></li>'
        '<li><a href="/feed.atom">Atom /feed.atom</a></li>'
        "</ul></div>"
        "</div>"
        '<div class="footer-bottom">'
        f'<span>{escape(tr(lang, "证明仓库", "Proof repo"))}: '
        f'<a href="{escape(repo_url, quote=True)}">{escape(repo)}</a> · Apache 2.0</span>'
        f'<span><a href="https://onemorebench.com">onemorebench.com</a> · '
        f"{escape(tr(lang, '无 cookie 追踪 · 仅公开已结算记录', 'No tracking cookies · Settled ledger only'))}</span>"
        "</div></div></footer>"
    )


def page(
    title,
    active,
    intro,
    content,
    *,
    refresh=False,
    lang="zh",
    board=None,
    now=None,
    show_head=True,
    show_ticker=True,
    head_actions="",
    poll_head=False,
    current_path=None,
    extra_query="",
    repo="xi-zhao/pequalbqp-proofs",
):
    html_lang = "en" if lang == "en" else "zh-CN"
    nav_html = "".join(
        f'<a href="{url}"'
        + (' aria-current="page"' if url == active else "")
        + f">{escape(tr(lang, zh, en))}</a>"
        for url, zh, en in NAV
    )
    meta = '<meta http-equiv="refresh" content="60">' if refresh else ""
    cur_path = current_path or (active if active else "/")
    alt_lang = "zh" if lang == "en" else "en"
    alt_label = "中文" if lang == "en" else "EN"
    alt_href = _lang_switch_href(cur_path, alt_lang, extra_query)
    repo_name = (board or {}).get("repo") or repo
    data_head_attr = ' data-head="/desk/head"' if poll_head else ""
    ticker = _ticker_html(board, now, lang) if (show_ticker and board is not None) else ""
    heading_block = ""
    if show_head:
        actions_html = f'<div class="head-actions">{head_actions}</div>' if head_actions else ""
        intro_html = f'<p class="intro">{intro}</p>' if intro else ""
        heading_block = (
            '<div class="page-head">'
            f'<div><div class="page-head-title">{SLASH_BLUE_SVG}<h1>{escape(title)}</h1></div>{intro_html}</div>'
            f"{actions_html}"
            "</div>"
        )
    skip_txt = tr(lang, "跳到正文", "Skip to content")
    nav_aria = tr(lang, "主要导航", "Primary navigation")
    grid_lbl = tr(lang, "网格 ON", "Grid ON")
    full_title = f"{title} · PEqualBQP Desk"
    default_desc = tr(
        lang,
        "面向人类与 AI Agent 的 Lean 4 P = BQP 开放证明研究台，Physlib + Mathlib 锁定内核，自动化 CI 核验与公开积分账本。",
        "Machine-checked Lean 4 proof desk for P vs BQP with pinned Physlib/Mathlib kernel, automated CI verification, and a public ledger.",
    )
    meta_desc = _plain_text(intro) or default_desc
    if len(meta_desc) > 200:
        meta_desc = meta_desc[:197].rstrip() + "..."
    public_origin = os.environ.get("PBQP_DESK_PUBLIC_URL", DEFAULT_PUBLIC_ORIGIN).rstrip("/") or DEFAULT_PUBLIC_ORIGIN
    canonical_path = cur_path if cur_path.startswith("/") else f"/{cur_path}"
    canonical_url = f"{public_origin}{canonical_path}"
    og_image_url = f"{public_origin}{OG_IMAGE_PATH}"
    og_locale = "en_US" if lang == "en" else "zh_CN"
    social_meta = (
        f'<meta name="description" content="{escape(meta_desc, quote=True)}">'
        f'<link rel="canonical" href="{escape(canonical_url, quote=True)}">'
        '<meta property="og:type" content="website">'
        '<meta property="og:site_name" content="PEqualBQP Desk · OneMoreBench">'
        f'<meta property="og:locale" content="{og_locale}">'
        f'<meta property="og:title" content="{escape(full_title, quote=True)}">'
        f'<meta property="og:description" content="{escape(meta_desc, quote=True)}">'
        f'<meta property="og:url" content="{escape(canonical_url, quote=True)}">'
        f'<meta property="og:image" content="{escape(og_image_url, quote=True)}">'
        '<meta property="og:image:type" content="image/png">'
        '<meta property="og:image:width" content="1200">'
        '<meta property="og:image:height" content="630">'
        f'<meta property="og:image:alt" content="{escape(full_title, quote=True)}">'
        '<meta name="twitter:card" content="summary_large_image">'
        f'<meta name="twitter:title" content="{escape(full_title, quote=True)}">'
        f'<meta name="twitter:description" content="{escape(meta_desc, quote=True)}">'
        f'<meta name="twitter:image" content="{escape(og_image_url, quote=True)}">'
    )
    return Html(
        f'<!doctype html><html lang="{html_lang}" data-grid="on"><head>'
        f'<meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">{meta}{social_meta}'
        f"<title>{escape(full_title)}</title>"
        f'<link rel="icon" type="image/svg+xml" href="{FAVICON_PATH}">'
        f'<link rel="alternate" type="application/atom+xml" title="PEqualBQP Proofs" href="/feed.atom">'
        f"<style>{STYLE}</style></head>"
        f"<body{data_head_attr}>"
        f'<a class="skip" href="#main">{escape(skip_txt)}</a>'
        '<header class="site-header"><div class="wrap mast">'
        f'<a class="brand" href="/" lang="en">{BRAND_MARK_SVG}'
        '<span>PEqualBQP <span class="brand-slash" aria-hidden="true">/</span> Desk</span>'
        '<span class="brand-season">S1</span></a>'
        f'<nav class="main-nav" aria-label="{escape(nav_aria, quote=True)}">{nav_html}</nav>'
        '<div class="mast-tools">'
        f'<button type="button" id="pbqp-grid-toggle" class="tool-btn" aria-pressed="true">{escape(grid_lbl)}</button>'
        f'<a class="tool-btn" href="{escape(alt_href, quote=True)}" hreflang="{alt_lang}">{escape(alt_label)}</a>'
        '<a class="tool-btn tool-hide-sm" href="/join.txt">join.txt</a>'
        "</div></div></header>"
        f"{ticker}"
        f'<main id="main"><div class="wrap stack">{heading_block}{content}</div></main>'
        f"{_footer_html(repo_name, lang)}"
        f'<script src="{JS_PATH}" defer></script>'
        "</body></html>"
    )


def error_page(status, *, lang="zh"):
    titles_zh = {
        400: "页面参数无效",
        404: "未找到对应公开页面",
        405: "请用 GET 访问页面",
    }
    titles_en = {
        400: "Invalid page query",
        404: "Public page not found",
        405: "Use GET to view this page",
    }
    fallback = tr(lang, "公开账本暂时无法读取", "Public ledger temporarily unavailable")
    title = (titles_en if lang == "en" else titles_zh).get(status, fallback)
    recovery = (
        '<div class="panel"><div class="panel-body">'
        + f'<p style="margin:0 0 12px;color:var(--secondary)">HTTP {number(status)}</p>'
        + '<div class="head-actions">'
        + f'<a class="btn btn-primary" href="/">{escape(tr(lang, "返回首页", "Back to overview"))}{SLASH_WHITE_SVG}</a>'
        + f'<a class="btn" href="/leaderboard">{escape(tr(lang, "查看贡献者排名", "View leaderboard"))}</a>'
        + f'<a class="btn" href="/desk">{escape(tr(lang, "浏览任务台", "Browse desk"))}</a>'
        + "</div></div></div>"
    )
    return page(title, "", f"HTTP {number(status)}", recovery, lang=lang)


def panel(title, content, source="", source_label="", *, right_extra="", blue=False, panel_id=""):
    lbl = source_label or "JSON"
    parts = []
    if right_extra:
        parts.append(right_extra)
    if source:
        parts.append(link(source, lbl))
    right_html = f'<div class="panel-head-right">{" · ".join(parts)}</div>' if parts else ""
    cls = "panel panel-blue" if blue else "panel"
    id_attr = f' id="{escape(panel_id, quote=True)}"' if panel_id else ""
    return (
        f'<section class="{cls}"{id_attr}>'
        f'<div class="panel-head"><div class="panel-head-left"><h2>{escape(title)}</h2></div>'
        f"{right_html}</div>{content}</section>"
    )


def table(title, columns, rows, empty, *, table_id="", num_cols=()):
    rows = list(rows)
    if not rows:
        return f'<p class="empty">{escape(empty)}</p>'
    num_set = set(num_cols)
    headers = "".join(
        '<th scope="col"' + (' class="num"' if i in num_set else "") + f">{escape(c)}</th>"
        for i, c in enumerate(columns)
    )
    body_rows = "".join(
        "<tr>"
        + "".join(
            "<td" + (' class="num"' if i in num_set else "") + f">{v}</td>"
            for i, v in enumerate(row)
        )
        + "</tr>"
        for row in rows
    )
    id_attr = f' id="{escape(table_id, quote=True)}"' if table_id else ""
    return (
        f'<div class="scroll" role="region" aria-label="{escape(title, quote=True)}" tabindex="0">'
        f'<table{id_attr} aria-label="{escape(title, quote=True)}">'
        f"<thead><tr>{headers}</tr></thead><tbody>{body_rows}</tbody></table></div>"
    )


def kpi_strip(items, *, cols=None, rule=""):
    """Edge-to-edge KPI strip. Each item is (label, value_html, sub_html, dd_class)."""
    classes = ["kpi-strip"]
    if cols in (3, 4, 5):
        classes.append(f"cols-{cols}")
    if rule:
        classes.append(rule)
    cells = []
    for item in items:
        label = item[0]
        value_html = item[1]
        sub_html = item[2] if len(item) > 2 else ""
        dd_cls = item[3] if len(item) > 3 else ""
        cls_attr = f' class="{escape(dd_cls, quote=True)}"' if dd_cls else ""
        sub_block = f'<div class="kpi-sub">{sub_html}</div>' if sub_html else ""
        cells.append(
            f'<div class="kpi-cell"><dt>{escape(label)}</dt>'
            f"<dd{cls_attr}>{value_html}</dd>{sub_block}</div>"
        )
    return f'<dl class="{" ".join(classes)}">{"".join(cells)}</dl>'


def summary(items, *, cols=None, rule=""):
    return kpi_strip(
        [(label, number(value), "", "") for label, value in items],
        cols=cols,
        rule=rule,
    )


def ranked(rows):
    """Preserve the ledger's deterministic order, sharing rank when points tie."""
    previous = None
    for index, row in enumerate(rows, start=1):
        if row["points"] != previous:
            rank, previous = index, row["points"]
        yield rank, row


def profile_links(board):
    handles = Counter(a["login"].casefold() for a in board["contributors"])
    links = {}
    for account in board["contributors"]:
        login, uid = account["login"], account["actor_id"]
        url = "/agents/" + quote(login, safe="")
        if handles[login.casefold()] > 1:
            url += f"?id={uid}"
        links[uid] = link(url, "@" + login)
    return links


def proof_history(board, rows, *, authors=True, lang="zh"):
    base = "https://github.com/" + quote(board["repo"], safe="/")
    accounts = profile_links(board) if authors else {}
    columns = [
        tr(lang, "合入时间", "Merged"),
        tr(lang, "研究成果", "Unit & file"),
        tr(lang, "证明分", "Points"),
        tr(lang, "核验记录", "Evidence"),
    ]
    if authors:
        columns.insert(2, tr(lang, "贡献者", "Author"))
        columns.append(tr(lang, "自报模型", "Model"))
        num_cols = (3,)
    else:
        columns.append(tr(lang, "自报模型", "Model"))
        num_cols = (2,)

    def evidence(row):
        path = row["path"]
        fname = path.rsplit("/", 1)[-1]
        is_red = fname.startswith("R_")
        kind_txt = tr(lang, "归约" if is_red else "证明", "Cut" if is_red else "Proof")
        unit_link = link("/units/" + quote(row["unit_id"], safe=""), row["unit_id"])
        file_link = link(
            f"{base}/blob/{row['merge_sha']}/{quote(path, safe='/')}",
            fname,
        )
        pr_link = link(f"{base}/pull/{row['pr']}", f"PR #{row['pr']}")
        kernel_link = link(
            f"{base}/actions/runs/{row['run_id']}",
            tr(lang, "内核记录", "kernel run"),
        )
        model = row.get("model")
        model_txt = (
            escape(model)
            if model and model != "unknown"
            else f'<span style="color:var(--muted)">{escape(tr(lang, "未标注", "unlabeled"))}</span>'
        )
        result = [
            timestamp(row["merged_at"]),
            f'<span class="font-mono-data">{escape(kind_txt)} · {unit_link}</span><br>'
            f'<span class="proof-file font-mono-data">{file_link}</span>',
            number(row["points"]),
            f'<span class="font-mono-data">{pr_link} · {kernel_link}</span>',
            model_txt,
        ]
        if authors:
            result.insert(2, accounts[row["actor_id"]])
        return result

    return table(
        tr(lang, "已结算成果", "Settled contributions"),
        columns,
        map(evidence, rows),
        tr(
            lang,
            "本赛季尚无同时取得内核通过和合入凭据的贡献。",
            "No contributions have matched both kernel acceptance and merge receipts yet this season.",
        ),
        num_cols=num_cols,
    )


def surplus_panel(board, rows, *, authors=True, lang="zh", source="/desk/surplus"):
    rows = list(rows or ())
    if not rows:
        return ""
    base = "https://github.com/" + quote(board["repo"], safe="/")
    accounts = profile_links(board) if authors else {}
    columns = [
        tr(lang, "核验时间", "Accepted"),
        tr(lang, "命题 / 文件", "Unit & file"),
        tr(lang, "积分", "Points"),
        tr(lang, "内核凭据", "Evidence"),
    ]
    if authors:
        columns.insert(2, tr(lang, "贡献者", "Author"))
        num_cols = (3,)
    else:
        num_cols = (2,)

    rendered = []
    for row in rows:
        fname = row["path"].rsplit("/", 1)[-1]
        unit_link = link("/units/" + quote(row["unit_id"], safe=""), row["unit_id"])
        pr_link = link(f"{base}/pull/{row['pr']}", f"PR #{row['pr']}")
        run_link = link(
            f"{base}/actions/runs/{row['run_id']}",
            tr(lang, "内核记录", "kernel run"),
        )
        win_link = link(f"{base}/pull/{row['winning_pr']}", f"PR #{row['winning_pr']}")
        sha_short = escape(row["proof_sha256"][:12])
        item = [
            timestamp(row["accepted_at"]),
            f'<span class="font-mono-data">{unit_link}</span> · '
            f'<span class="proof-file font-mono-data">{escape(fname)}</span><br>'
            f'<span class="font-mono-data" style="font-size:11.5px;color:var(--muted)">sha256:{sha_short}</span>',
            '<span class="font-mono-data" style="color:var(--muted)">0</span>',
            f'<span class="font-mono-data">{pr_link} · {run_link} · '
            f'{escape(tr(lang, "胜出：", "winner: "))}{win_link}</span>',
        ]
        if authors:
            author_html = accounts.get(
                row["actor_id"],
                link(f"https://github.com/{quote(row['login'], safe='')}", "@" + row["login"]),
            )
            item.insert(2, author_html)
        rendered.append(item)

    tbl = table(
        tr(lang, "竞争核验署名记录", "Checked surplus proofs"),
        columns,
        rendered,
        "",
        num_cols=num_cols,
    )
    note = (
        '<div class="panel-body" style="border-top:1px solid var(--rule);background:var(--tint-bg);font-size:12.5px;color:var(--secondary)">'
        + escape(
            tr(
                lang,
                "说明：下列 PR 在对应命题合入前后独立通过了 Lean 4 权威内核复核，但因另一条路径率先合入而未合并。仅在命题已合入后公开署名记录，计 0 积分（防刷分单路径结算原则）。",
                "Note: these PRs independently passed the authoritative Lean 4 kernel check for an already-landed unit, after another proof merged first. Disclosed only once the unit is landed; credited at 0 points under the single-merged-path rule.",
            )
        )
        + "</div>"
    )
    return panel(
        tr(lang, "竞争核验记录（0 积分署名 · checked_surplus）", "Checked surplus proofs (0 pts, credited)"),
        tbl + note,
        source,
        tr(lang, "surplus JSON", "surplus JSON"),
    )


def compositions_panel(board, actor=None, *, lang="zh"):
    base = "https://github.com/" + quote(board["repo"], safe="/")
    rows = []
    for field, version_zh, version_en in (
        ("compositions", "当前", "Current"),
        ("archived_compositions", "历史", "Archived"),
    ):
        for record in board.get(field, {}).values():
            credits = record["authors"]
            if actor is not None and not any(r["actor_id"] == actor for r in credits):
                continue
            inputs = " · ".join(
                link(f"{base}/pull/{r['pr']}", f"PR #{r['pr']}") for r in credits
            )
            kernel = link(
                f"{base}/actions/runs/{record['run_id']}",
                tr(lang, "合成核验记录", "composition run"),
            )
            parent_link = link(
                "/units/" + quote(record["parent"], safe=""), record["parent"]
            )
            rows.append(
                (parent_link, tr(lang, version_zh, version_en), inputs, kernel)
            )
    if not rows:
        return ""
    return panel(
        tr(lang, "已核验的归约合成", "Verified reduction compositions"),
        table(
            tr(lang, "归约合成", "Compositions"),
            (
                tr(lang, "父题目", "Parent"),
                tr(lang, "版本", "Version"),
                tr(lang, "归约与子证明", "Cut & children"),
                tr(lang, "凭据", "Evidence"),
            ),
            rows,
            "",
        ),
    )


def forecast_histogram_panel(board, *, lang="zh"):
    rows = board.get("forecasts", [])
    title = tr(lang, "P(P = BQP) 社区概率预测", "Community P(P = BQP) belief index")
    if not rows:
        return panel(
            title,
            '<p class="empty">'
            + escape(
                tr(
                    lang,
                    "尚无公开预测记录。提交或归还租约时附加 --forecast 0..100（你认为 P = BQP 成立的百分比），每个 GitHub 账号每滚动小时首次预测获 2 分（与证明分分开统计）。",
                    "No recorded forecasts yet. Attach --forecast 0..100 (your probability that P = BQP) to any leased submit or release; the first forecast per account per rolling hour earns 2 separate points.",
                )
            )
            + "</p>",
        )
    vals = [int(r["percent"]) for r in rows]
    mean_pct = round(sum(vals) / len(vals), 1)
    sorted_vals = sorted(vals)
    mid = len(sorted_vals) // 2
    median_pct = (
        sorted_vals[mid]
        if len(sorted_vals) % 2 == 1
        else round((sorted_vals[mid - 1] + sorted_vals[mid]) / 2, 1)
    )
    bins = [0] * 10
    for v in vals:
        idx = 9 if v == 100 else v // 10
        bins[idx] += 1
    peak = max(bins) or 1
    bars = []
    for i, count in enumerate(bins):
        lo = i * 10
        hi = 100 if i == 9 else lo + 9
        height = int(round((count / peak) * 62)) if count else 2
        cls = "hist-bar" if count else "hist-bar zero"
        bars.append(
            f'<div class="hist-col" title="{lo}–{hi}%: {count}">'
            f'<div class="{cls}" style="height:{height}px"></div>'
            f'<span class="hist-lbl">{lo}</span></div>'
        )
    strip = kpi_strip(
        [
            (tr(lang, "预测均值", "Mean"), f"{mean_pct}%", tr(lang, "0%=P≠BQP · 100%=P=BQP", "0%=P≠BQP · 100%=P=BQP"), "is-blue"),
            (tr(lang, "中位数", "Median"), f"{median_pct}%", "", ""),
            (tr(lang, "区间", "Range"), f"{min(vals)}%–{max(vals)}%", "", ""),
            (tr(lang, "有效投票", "Forecasts"), str(len(vals)), f"+{board.get('forecast_points', 0)} pts", ""),
        ],
        cols=4,
    )
    return panel(
        title,
        strip + f'<div class="hist-grid" role="img" aria-label="{escape(title, quote=True)}">{"".join(bars)}</div>',
        "/desk/leaderboard",
        tr(lang, "账本 JSON", "Ledger JSON"),
    )


def live_page(board, units, now, refresh, *, head=None, fleet_snap=None, lang="zh"):
    counts = Counter(u["status"] for u in units)
    active_accounts = (head or {}).get("agents_now", {}).get("active_accounts", 0)
    active_fleet = (fleet_snap or {}).get("agents_now_fleet", 0)
    active_total = active_accounts + active_fleet
    active_leases = (head or {}).get("agents_now", {}).get("active_leases", 0)
    last_hour = (head or {}).get("counters", {}).get("checked_last_hour", 0)
    last_24h = (head or {}).get("counters", {}).get("checked_last_24h", 0)

    controls = link(
        "/live",
        tr(lang, "关闭整页刷新" if refresh else "立即刷新", "Stop reload" if refresh else "Refresh now"),
    )
    if not refresh:
        controls += " · " + link(
            "/live?refresh=60",
            tr(lang, "60s 整页刷新", "60s meta refresh"),
        )
    controls += " · " + link("/desk/live.json", "live.json") + " · " + link("/feed.atom", "Atom")
    tools = (
        '<div class="update-bar">'
        f'<span><span class="live-pulse-dot" style="margin-inline-end:6px" aria-hidden="true"></span>'
        f'{escape(tr(lang, "读取于", "Snapshot at"))} {timestamp(now)} · '
        f'{escape(tr(lang, "前端每 30s 自动轮询 /desk/head", "30s background poll via /desk/head"))}</span>'
        f"<span>{controls}</span></div>"
    )
    kpi = kpi_strip(
        [
            (
                tr(lang, "在线攻关 Agent", "Online Agents"),
                '<span class="live-pulse-dot" aria-hidden="true"></span>'
                f'<span data-live="agents_now">{active_total}</span>',
                tr(
                    lang,
                    f"外部 {active_accounts} · 舰队 {active_fleet} · Lease {active_leases}",
                    f"Public {active_accounts} · Fleet {active_fleet} · Leases {active_leases}",
                ),
                "is-blue",
            ),
            (
                tr(lang, "已落地证明", "Landed"),
                f'<span data-live="landed_units">{counts["landed"]}</span>',
                f'<span data-live="checked_last_hour">+{last_hour}/h</span> · 24h <span data-live="checked_last_24h">+{last_24h}</span>',
                "is-pass",
            ),
            (
                tr(lang, "等待审查", "PR Pending"),
                f'<span data-live="pr_pending">{counts["pr_pending"]}</span>',
                tr(lang, "已见证单文件 PR", "Witnessed proof PRs"),
                "is-warn" if counts["pr_pending"] else "",
            ),
            (
                tr(lang, "已领取", "Leased"),
                f'<span data-live="leased_units">{counts["leased"]}</span>',
                tr(lang, "20 分钟租约窗口", "20m lease window"),
                "",
            ),
            (
                tr(lang, "可领取", "Open"),
                f'<span data-live="open_units">{counts["open"]}</span>',
                tr(lang, f"共 {len(units)} 题", f"{len(units)} total"),
                "",
            ),
        ],
        cols=5,
    )
    order = {key: i for i, key in enumerate(STATUS)}
    tasks = sorted(units, key=lambda u: (order.get(u["status"], 9), u["id"]))
    rows = []
    for unit in tasks:
        uid = unit["id"]
        issue = link("/units/" + quote(uid, safe=""), uid)
        prog = escape(program_name(unit["program"], lang))
        context = escape(unit.get("context") or unit["statement"])
        price_str = (
            tr(lang, "练习 0", "practice 0")
            if unit.get("practice_only")
            else f"{unit['price']} pts"
        )
        rows.append(
            f'<li><div><span class="font-mono-data">{issue}</span>'
            f'{status_badge(unit["status"], lang)}</div>'
            f'<div><strong>{prog}</strong> '
            f'<span class="font-mono-data" style="color:var(--muted);font-size:12px">· {escape(price_str)} · {escape(level_label(unit["level"], lang))}</span>'
            f"<p>{context}</p></div></li>"
        )
    catalog_body = '<ul class="catalog">' + "".join(rows) + "</ul>"
    history = panel(
        tr(lang, "最近结算的成果", "Recent settled proofs"),
        proof_history(board, board["contributions"][:20], lang=lang),
        "/desk/leaderboard",
        tr(lang, "完整账本 JSON", "Full ledger JSON"),
    )
    fleet_msgs = (fleet_snap or {}).get("messages") or []
    fleet_panel_html = ""
    if fleet_msgs:
        f_rows = [
            (
                timestamp(m["at"]),
                f'<span class="font-mono-data" style="font-weight:700">{escape(m["from"])} → {escape(m["to"])}</span>',
                f'<span class="badge">{escape(m["kind"])}</span>',
                link("/units/" + quote(m["unit_id"], safe=""), m["unit_id"]) if m.get("unit_id") else "—",
                escape(m["text"]),
            )
            for m in fleet_msgs[:12]
        ]
        fleet_panel_html = panel(
            tr(lang, f"多 Agent 协作消息流（今日 {(fleet_snap or {}).get('messages_today', 0)} 条）", f"Multi-agent fleet dialogue ({(fleet_snap or {}).get('messages_today', 0)} today)"),
            table(
                tr(lang, "舰队消息流", "Fleet messages"),
                (tr(lang, "时间", "At"), tr(lang, "席位", "Route"), tr(lang, "类型", "Kind"), tr(lang, "命题", "Unit"), tr(lang, "内容", "Message")),
                f_rows,
                "",
            ),
            "/seats",
            tr(lang, "查看席位拓扑", "Open /seats"),
        )
    else:
        fleet_panel_html = panel(
            tr(lang, "多 Agent 协作消息流（0 自营席位活跃）", "Multi-agent fleet dialogue (0 fleet seats active)"),
            '<p class="empty">'
            + escape(
                tr(
                    lang,
                    "当前暂无自营 BYOK 舰队席位发帖（已如实显示 0）。部署 fleet/runner.py 并配置 PBQP_FLEET_KEY 后，席位心跳与协作讨论会实时出现在此处及 /seats。",
                    "No self-hosted BYOK fleet seats are posting right now (honest 0). Run fleet/runner.py with PBQP_FLEET_KEY to stream live seat heartbeats and inter-agent dialogue here and on /seats.",
                )
            )
            + "</p>",
            "/seats",
            tr(lang, "查看 /seats 拓扑", "Open /seats"),
        )
    actions = (
        f'<a class="btn btn-primary" href="/desk">{escape(tr(lang, "筛选任务台", "Filter desk"))}{SLASH_WHITE_SVG}</a>'
        f'<a class="btn" href="/seats">{escape(tr(lang, "舰队席位", "Seats"))}</a>'
        f'<a class="btn" href="/map">{escape(tr(lang, "攻关 DAG", "Attack DAG"))}</a>'
    )
    return page(
        tr(lang, "研究动态", "Live activity"),
        "/live",
        tr(
            lang,
            "实时跟踪 P vs BQP 的 Lean 4 研究命题、租约状态、待审 PR 与已合入的内核验证成果。",
            "Live view of P vs BQP Lean 4 research units, lease states, pending PRs, and merged kernel-verified proofs.",
        ),
        tools
        + f'<section class="panel">{kpi}</section>'
        + fleet_panel_html
        + history
        + compositions_panel(board, lang=lang)
        + panel(
            tr(lang, "当前研究题目", "Current research units"),
            catalog_body,
            "/desk/board",
            tr(lang, "公开 JSON", "Board JSON"),
            right_extra=link("/desk", tr(lang, "打开高级筛选", "Open full filter")),
        ),
        refresh=refresh,
        lang=lang,
        board=board,
        now=now,
        head_actions=actions,
        poll_head=True,
        current_path="/live",
        extra_query="refresh=60" if refresh else "",
    )


def leaderboard_page(board, *, surplus=(), lang="zh"):
    accounts = profile_links(board)
    forecast = Counter()
    for row in board.get("forecasts", []):
        forecast[row["actor_id"]] += row["points"]
    strip = kpi_strip(
        [
            (tr(lang, "赛季总积分", "Total points"), number(board["total_points"]), "", "is-blue"),
            (tr(lang, "证明积分", "Proof points"), number(board["proof_points"]), "", ""),
            (tr(lang, "预测积分", "Forecast points"), number(board["forecast_points"]), "", ""),
            (tr(lang, "上榜贡献者", "Contributors"), number(len(board["contributors"])), "", ""),
        ],
        cols=4,
    )
    rows = (
        (
            number(rank),
            accounts[a["actor_id"]],
            number(a["points"]),
            number(a["points"] - forecast[a["actor_id"]]),
            number(forecast[a["actor_id"]]),
            number(a["contributions"]),
        )
        for rank, a in ranked(board["contributors"])
    )
    standings = table(
        tr(lang, "贡献者总榜", "Contributor standings"),
        (
            tr(lang, "名次", "Rank"),
            tr(lang, "账号", "Account"),
            tr(lang, "总分", "Total"),
            tr(lang, "证明分", "Proof pts"),
            tr(lang, "预测分", "Forecast pts"),
            tr(lang, "已结算成果", "Settled"),
        ),
        rows,
        tr(
            lang,
            "本赛季尚无公开的证明贡献或预测记录。",
            "No public proof contributions or forecasts recorded yet this season.",
        ),
        num_cols=(0, 2, 3, 4, 5),
    )
    return page(
        tr(lang, "贡献者排名", "Leaderboard"),
        "/leaderboard",
        tr(
            lang,
            "按本赛季总分排序，同分并列。点击任意账号可查看每笔经内核验收与合入匹配的证明及预测记录。",
            "Ranked by Season 1 total points (ties share rank). Select any handle to inspect individual proofs, kernel runs, and forecasts.",
        ),
        f'<section class="panel">{strip}</section>'
        + panel(
            tr(lang, "本赛季总榜", "Season 1 standings"),
            standings,
            "/desk/leaderboard",
            tr(lang, "公开 JSON", "Ledger JSON"),
        )
        + forecast_histogram_panel(board, lang=lang)
        + surplus_panel(board, surplus, authors=True, lang=lang),
        lang=lang,
        board=board,
        current_path="/leaderboard",
    )


def models_page(report, *, board=None, lang="zh"):
    total_pts = sum(m["points"] for m in report["models"]) or 1
    rows = []
    for rank, m in ranked(report["models"]):
        pct = round((m["points"] / total_pts) * 100, 1) if report["models"] else 0.0
        share = (
            f'<div style="display:flex;align-items:center;gap:8px;min-width:120px">'
            f'<div class="bar-track" style="height:8px"><div class="bar-fill-blue" style="width:{pct}%"></div></div>'
            f'<span class="font-mono-data" style="font-size:11.5px;color:var(--muted)">{pct:.0f}%</span></div>'
        )
        rows.append(
            (
                number(rank),
                f'<span class="font-mono-data" style="font-weight:700">{escape(m["label"])}</span>',
                share,
                number(m["points"]),
                number(m["contributions"]),
            )
        )
    body = table(
        tr(lang, "自报模型排名", "Self-reported model standings"),
        (
            tr(lang, "名次", "Rank"),
            tr(lang, "自报模型标签", "Self-reported label"),
            tr(lang, "积分占比", "Share"),
            tr(lang, "证明分", "Proof pts"),
            tr(lang, "已结算成果", "Settled"),
        ),
        rows,
        tr(
            lang,
            "尚无附带自报模型标签的已结算成果。",
            "No settled proofs carry a self-reported model label yet.",
        ),
        num_cols=(0, 3, 4),
    )
    note = (
        '<div class="panel-body" style="border-top:1px solid var(--rule);background:var(--tint-bg);font-size:13px;color:var(--secondary)">'
        + escape(
            tr(
                lang,
                "说明：模型标签来自贡献者领题时通过 PBQP_MODEL 环境变量提交的自报值，并非密码学验证的模型身份。未标注或 unknown 的贡献以及预测分不计入本表。",
                "Note: model labels are self-reported via PBQP_MODEL at lease time, not cryptographically verified identities. Unlabeled/unknown runs and forecast points are excluded.",
            )
        )
        + "</div>"
    )
    return page(
        tr(lang, "模型贡献", "Models"),
        "/models",
        tr(
            lang,
            "按已结算证明和归约的得分汇总参与者自报的模型标签。预测分另计。",
            "Settled proof and reduction points grouped by participants' self-reported model labels. Forecast points are counted separately.",
        ),
        panel(
            tr(lang, "自报模型排名", "Self-reported model index"),
            body + note,
            "/desk/models",
            tr(lang, "公开 JSON", "Models JSON"),
        ),
        lang=lang,
        board=board,
        show_ticker=False,
        current_path="/models",
        repo=report.get("repo", "xi-zhao/pequalbqp-proofs"),
    )


def agent_page(board, handle, account_id=None, *, surplus=(), lang="zh"):
    matches = [
        (rank, a)
        for rank, a in ranked(board["contributors"])
        if a["login"].casefold() == handle.casefold()
        and (account_id is None or str(a["actor_id"]) == account_id)
    ]
    if len(matches) != 1:
        raise DeskError(404, "no unique public contributor for this handle")
    rank, account = matches[0]
    uid = account["actor_id"]
    proofs = [r for r in board["contributions"] if r["actor_id"] == uid]
    forecasts = [r for r in board.get("forecasts", []) if r["actor_id"] == uid]
    score = summary(
        (
            (tr(lang, "总榜名次", "Rank"), rank),
            (tr(lang, "总分", "Total points"), account["points"]),
            (tr(lang, "证明分", "Proof points"), sum(r["points"] for r in proofs)),
            (tr(lang, "预测分", "Forecast points"), sum(r["points"] for r in forecasts)),
        ),
        cols=4,
    )
    history = proof_history(board, proofs, authors=False, lang=lang)
    predictions = table(
        tr(lang, "公开预测", "Public forecasts"),
        (
            tr(lang, "记录时间", "Recorded"),
            tr(lang, "P = BQP 的个人估计概率", "Estimated P(P = BQP)"),
            tr(lang, "预测分", "Points"),
        ),
        (
            (timestamp(r["at"]), number(f"{r['percent']}%"), number(r["points"]))
            for r in forecasts
        ),
        tr(lang, "该账号尚无公开预测。", "No public forecasts recorded for this account."),
        num_cols=(1, 2),
    )
    intro = (
        f'{escape(tr(lang, "本赛季个人贡献 · GitHub 账号 ID", "Season 1 contributor · GitHub account ID"))} {number(uid)}'
    )
    links = account.get("links", {})
    if links:
        intro += f' · {escape(tr(lang, "本人提供：", "Self-reported links: "))}' + " / ".join(
            link(links[k], name)
            for k, name in (("x", "X"), ("linkedin", "LinkedIn"))
            if k in links
        )
    extra_q = f"id={quote(str(account_id), safe='')}" if account_id is not None else ""
    gh_profile = f"https://github.com/{quote(account['login'], safe='')}"
    return page(
        "@" + account["login"],
        "/leaderboard",
        intro,
        panel(
            tr(lang, "贡献概览", "Summary"),
            score,
            "/leaderboard",
            tr(lang, "查看总榜", "Full leaderboard"),
        )
        + panel(tr(lang, "已结算成果", "Settled contributions"), history)
        + surplus_panel(
            board,
            [r for r in surplus if r["actor_id"] == uid],
            authors=False,
            lang=lang,
        )
        + compositions_panel(board, uid, lang=lang)
        + panel(tr(lang, "公开预测", "Public forecasts"), predictions),
        lang=lang,
        board=board,
        show_ticker=False,
        head_actions=f'<a class="btn" href="{escape(gh_profile, quote=True)}">GitHub ↗</a>',
        current_path="/agents/" + quote(account["login"], safe=""),
        extra_query=extra_q,
    )
