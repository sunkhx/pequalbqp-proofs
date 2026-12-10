"""Extended standalone pages completing 1:1 route parity with pequalnp.com.

Covers: /map, /plan, /atlas, /vocabulary, /feed, /search, /calendar, /contributors,
/papers, /papers/how, /notes/<slug>, /news, /letters, /prize, /about, /sponsors, /follow.
All views follow the Wim Crouwel 0px sharp-grid design system and render strictly from
anonymous public ledger projections plus static checked-in repository content.
"""

from collections import Counter
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import quote

from . import content, export_static
from .ledger import DeskError
from .pages import (
    INSTALL_PATH,
    PROGRAM_ORDER,
    SLASH_WHITE_SVG,
    forecast_histogram_panel,
    kpi_strip,
    link,
    number,
    page,
    panel,
    profile_links,
    program_desc,
    program_name,
    ranked,
    status_badge,
    status_label,
    surplus_panel,
    table,
    timestamp,
    tr,
)
from .site_views import render_attack_dag_svg


def _prog_pill_bar(base_path, head, selected, lang):
    total = head["counters"]["units_total"]
    pills = [
        f'<a href="{base_path}" class="{"active" if not selected else ""}">'
        f'{escape(tr(lang, "全部", "All"))} ({total})</a>'
    ]
    for key in PROGRAM_ORDER:
        info = head["by_program"].get(key)
        if not info:
            continue
        cls = "active" if selected == key else ""
        pills.append(
            f'<a href="{base_path}?program={quote(key, safe="")}" class="{cls}">'
            f"{escape(key)} ({info['landed']}/{info['total']})</a>"
        )
    return f'<div class="program-pills">{"".join(pills)}</div>'


def map_page(board, units, head, query, now, *, lang="zh"):
    sel_prog = query.get("program", "")
    dag_svg = render_attack_dag_svg(units, lang=lang)
    controls = (
        '<div class="map-toolbar">'
        f'<div class="map-legend">'
        f'<span class="legend-item"><span class="legend-swatch sw-landed"></span>{escape(tr(lang, "已合入", "Landed"))}</span>'
        f'<span class="legend-item"><span class="legend-swatch sw-pending"></span>{escape(tr(lang, "待审 PR", "PR pending"))}</span>'
        f'<span class="legend-item"><span class="legend-swatch sw-leased"></span>{escape(tr(lang, "攻关中", "Leased"))}</span>'
        f'<span class="legend-item"><span class="legend-swatch sw-open"></span>{escape(tr(lang, "开放可领", "Open"))}</span>'
        "</div>"
        '<div class="map-zoom-group">'
        '<button type="button" class="tool-btn" data-dag-zoom="out">−</button>'
        '<button type="button" class="tool-btn" data-dag-zoom="reset">100%</button>'
        '<button type="button" class="tool-btn" data-dag-zoom="in">+</button>'
        "</div></div>"
    )
    filtered = [u for u in units if not sel_prog or u["program"] == sel_prog]
    edge_rows = []
    by_id = {u["id"]: u for u in units}
    for u in sorted(filtered, key=lambda x: (x["program"], x["id"])):
        deps = u.get("depends_on") or ()
        if not deps:
            continue
        dep_links = " · ".join(
            f'<a href="/units/{quote(d, safe="")}">{escape(d)}</a>'
            + (
                ' <span style="color:var(--pass)">✓</span>'
                if by_id.get(d, {}).get("status") == "landed"
                else ""
            )
            for d in deps
        )
        edge_rows.append(
            (
                f'<a class="font-mono-data" style="font-weight:700" href="/units/{quote(u["id"], safe="")}">{escape(u["id"])}</a>',
                f'<span class="badge">{escape(u["program"])}</span>',
                status_badge(u["status"], lang),
                number(u["price"]),
                f'<span class="font-mono-data">{dep_links}</span>',
            )
        )
    edges_tbl = table(
        tr(lang, "显式依赖边", "Explicit dependency edges"),
        (
            tr(lang, "目标命题", "Target"),
            tr(lang, "战线", "Track"),
            tr(lang, "状态", "Status"),
            tr(lang, "分值", "Price"),
            tr(lang, "前置依赖（depends_on）", "Depends on"),
        ),
        edge_rows,
        tr(lang, "当前筛选战线无显式前置边。", "No explicit prerequisite edges in this track."),
        num_cols=(3,),
    )
    return page(
        tr(lang, "攻关依赖地图", "Proof attack map"),
        "/map",
        tr(
            lang,
            "Season 1 终局 DAG 与全题库显式前置依赖关系图。点击任意节点进入单题 Lean 4 档案。",
            "Season 1 endgame DAG and explicit prerequisite dependency map. Click any node to open its Lean 4 unit dossier.",
        ),
        panel(
            tr(lang, "交互式证明 DAG（可缩放）", "Interactive proof DAG (zoomable)"),
            controls + f'<div class="dag-stage" id="pbqp-dag-stage">{dag_svg}</div>',
            "/desk/data/head.json",
            "map JSON",
            blue=True,
            panel_id="map",
        )
        + panel(
            tr(lang, "依赖边清单", "Dependency edge table"),
            _prog_pill_bar("/map", head, sel_prog, lang) + edges_tbl,
            "/desk",
            tr(lang, "打开任务台", "Open desk"),
        ),
        lang=lang,
        board=board,
        now=now,
        head_actions=f'<a class="btn btn-primary" href="/plan">{escape(tr(lang, "查看战略路线", "Strategic plan"))}{SLASH_WHITE_SVG}</a>',
        current_path="/map",
        extra_query=f"program={quote(sel_prog, safe='')}" if sel_prog else "",
    )


def plan_page(board, units, head, now, *, verdict_modes=None, lang="zh"):
    plan_v2 = export_static.build_plan_v2(units, head, board=board, verdict_modes=verdict_modes)
    by_id = {u["id"]: u for u in units}
    strategy = content.load_strategy_notes()
    c = head["counters"]
    strip = kpi_strip(
        [
            (tr(lang, "关键路径数", "Critical paths"), number(len(plan_v2["paths"])), "", "is-blue"),
            (tr(lang, "已合入命题", "Landed units"), f"{number(c['landed'])} / {number(c['units_total'])}", "", "is-pass"),
            (tr(lang, "待解锁积分池", "Open points pool"), number(c["open_points_pool"]), "pts", ""),
            (tr(lang, "已完成归约合成", "Compositions"), number(c["compositions"]), "", ""),
        ],
        cols=4,
    )
    path_blocks = []
    for p in plan_v2["paths"]:
        pct = round((p["landed"] / p["total"]) * 100) if p["total"] else 0
        title = p["title_en"] if lang == "en" else p["title_zh"]
        chips = "".join(
            f'<a class="unit-chip" href="/units/{quote(uid, safe="")}">'
            f'<span>{escape(uid)}</span>'
            f'<span class="unit-chip-st st-{escape(by_id[uid]["status"], quote=True)}">'
            f'{escape(status_label(by_id[uid]["status"], lang))}</span></a>'
            for uid in p["units"]
            if uid in by_id
        )
        blocker = (
            f'<a href="/units/{quote(p["next_blocker"], safe="")}">{escape(p["next_blocker"])}</a>'
            if p["next_blocker"]
            else f'<span style="color:var(--pass)">{escape(tr(lang, "已通关", "Complete"))}</span>'
        )
        path_blocks.append(
            '<div class="plan-row">'
            '<div class="plan-row-head">'
            f'<h3>{escape(title)}</h3>'
            f'<span class="font-mono-data" style="font-size:12px;color:var(--secondary)">'
            f'{p["landed"]}/{p["total"]} ({pct}%) · '
            f'{escape(tr(lang, "剩余 ", "Remaining "))}{number(p["remaining_points"])} pts · '
            f'{escape(tr(lang, "当前阻塞：", "Next: "))}{blocker}</span>'
            "</div>"
            f'<div class="bar-track" style="height:8px;margin:8px 0 10px">'
            f'<div class="{"bar-fill-pass" if pct == 100 else "bar-fill-blue"}" style="width:{pct}%"></div></div>'
            f'<p style="margin:0 0 10px;font-size:13px;color:var(--secondary)">{escape(p["note"] if lang == "en" else p.get("note_zh", p["note"]))}</p>'
            f'<div class="chip-row">{chips}</div>'
            "</div>"
        )
    strat_rows = [
        (
            f'<a class="badge" href="/desk?program={quote(s["track"], safe="")}">{escape(s["track"])}</a>',
            f'<span class="badge {"badge-cut" if s["priority"] == "P0" else ""}">{escape(s["priority"])}</span>',
            escape(program_name(s["track"], lang)),
            escape(s["summary_en"] if lang == "en" else s["summary_zh"]),
        )
        for s in strategy
    ]
    strat_tbl = table(
        tr(lang, "各战线战略备忘", "Track strategy notes"),
        (
            tr(lang, "战线", "Track"),
            tr(lang, "优先级", "Priority"),
            tr(lang, "名称", "Name"),
            tr(lang, "当前焦点", "Current focus"),
        ),
        strat_rows,
        tr(lang, "暂无战略备忘。", "No strategy notes published yet."),
    )
    return page(
        tr(lang, "战略攻关计划", "Strategic plan"),
        "/plan",
        tr(
            lang,
            "拆解通往 P ⊆ BQP、P = BQP 与 P ≠ BQP 的关键路径、剩余分值与阻塞引理（对应 plan_v2 与 strategy_notes）。",
            "Critical paths toward P ⊆ BQP, P = BQP, and P ≠ BQP with remaining point pools and blocking lemmas (plan_v2 & strategy_notes).",
        ),
        f'<section class="panel">{strip}</section>'
        + panel(
            tr(lang, "关键路径进度（plan_v2）", "Critical paths (plan_v2)"),
            "".join(path_blocks),
            "/desk/data/head.json",
            "plan_v2 JSON",
            blue=True,
        )
        + panel(
            tr(lang, "战线战略备忘（strategy_notes）", "Strategy notes"),
            strat_tbl,
            "/programs",
            tr(lang, "六大战线", "All programs"),
        ),
        lang=lang,
        board=board,
        now=now,
        head_actions=f'<a class="btn" href="/map">{escape(tr(lang, "全屏 DAG", "Open DAG"))}</a>',
        current_path="/plan",
    )


def atlas_page(board, units, head, now, *, lang="zh"):
    by_id = {u["id"]: u for u in units}
    def st_color(uid):
        st = by_id.get(uid, {}).get("status", "open")
        return "#047857" if st == "landed" else "#0057FF"

    atlas_svg = (
        '<svg viewBox="0 0 880 260" class="dag-svg" role="img" '
        f'aria-label="{escape(tr(lang, "量子复杂度包含关系图谱", "Quantum complexity inclusion atlas"), quote=True)}">'
        '<defs>'
        '<marker id="at-ink" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">'
        '<path d="M0,1 L7,4 L0,7 z" fill="#111111"/></marker>'
        '<marker id="at-pass" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">'
        '<path d="M0,1 L7,4 L0,7 z" fill="#047857"/></marker>'
        '<marker id="at-blue" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">'
        '<path d="M0,1 L7,4 L0,7 z" fill="#0057FF"/></marker>'
        "</defs>"
        '<rect x="20" y="20" width="840" height="220" fill="#F8FAFD" stroke="#D4DCE8" stroke-width="1"/>'
        # Class boxes (strict 0px sharp geometry)
        '<rect x="52" y="92" width="132" height="76" fill="#FFFFFF" stroke="#111111" stroke-width="2"/>'
        '<text x="118" y="124" text-anchor="middle" font-family="Chakra Petch,sans-serif" font-size="18" font-weight="700" fill="#111111">Clifford</text>'
        '<text x="118" y="146" text-anchor="middle" font-family="monospace" font-size="11" fill="#5C6778">Gottesman-Knill</text>'

        '<rect x="236" y="92" width="128" height="76" fill="#FFFFFF" stroke="#111111" stroke-width="2"/>'
        '<text x="300" y="124" text-anchor="middle" font-family="Chakra Petch,sans-serif" font-size="20" font-weight="700" fill="#111111">P</text>'
        '<text x="300" y="146" text-anchor="middle" font-family="monospace" font-size="11" fill="#5C6778">clocked TM0</text>'

        '<rect x="420" y="92" width="156" height="76" fill="#ECFDF5" stroke="#047857" stroke-width="2"/>'
        '<text x="498" y="124" text-anchor="middle" font-family="Chakra Petch,sans-serif" font-size="16" font-weight="700" fill="#047857">UniformNand</text>'
        '<text x="498" y="146" text-anchor="middle" font-family="monospace" font-size="11" fill="#047857">poly NAND bridge</text>'

        '<rect x="640" y="92" width="180" height="76" fill="#EEF4FF" stroke="#0057FF" stroke-width="2"/>'
        '<text x="730" y="124" text-anchor="middle" font-family="Chakra Petch,sans-serif" font-size="20" font-weight="700" fill="#0057FF">BQP</text>'
        '<text x="730" y="146" text-anchor="middle" font-family="monospace" font-size="11" fill="#0057FF">1/3 vs 2/3 Born gap</text>'

        # Arrows
        '<path d="M184,130 H236" stroke="#111111" stroke-width="1.8" stroke-dasharray="4 3" marker-end="url(#at-ink)"/>'
        '<text x="210" y="120" text-anchor="middle" font-family="monospace" font-size="10" fill="#5C6778">sim</text>'

        f'<path d="M364,116 H420" stroke="{st_color("L-end-7")}" stroke-width="2" marker-end="url(#at-blue)"/>'
        '<text x="392" y="106" text-anchor="middle" font-family="monospace" font-size="10" fill="#0057FF">L-end-7</text>'

        f'<path d="M420,144 H364" stroke="{st_color("L-end-9")}" stroke-width="1.8" stroke-dasharray="4 3" marker-end="url(#at-ink)"/>'
        '<text x="392" y="162" text-anchor="middle" font-family="monospace" font-size="10" fill="#3F4A5A">L-end-9</text>'

        '<path d="M576,130 H640" stroke="#047857" stroke-width="2.2" marker-end="url(#at-pass)"/>'
        '<text x="608" y="118" text-anchor="middle" font-family="monospace" font-size="10" font-weight="700" fill="#047857">PROVED ✓</text>'

        f'<path d="M300,92 V48 H730 V92" fill="none" stroke="{st_color("L-end-1")}" stroke-width="1.8" stroke-dasharray="5 3" marker-end="url(#at-blue)"/>'
        '<text x="515" y="41" text-anchor="middle" font-family="monospace" font-size="11" fill="#0057FF">L-end-1: P ⊆ BQP</text>'

        '<path d="M730,168 V212 H300 V168" fill="none" stroke="#B45309" stroke-width="2" stroke-dasharray="5 3" marker-end="url(#at-ink)"/>'
        '<text x="515" y="229" text-anchor="middle" font-family="monospace" font-size="11" font-weight="700" fill="#B45309">L-end-8: BQP ⊆ P ? (prove OR --refute)</text>'
        "</svg>"
    )
    inclusions = [
        ("UniformNand ⊆ BQP", "PEqualBQP.Defs.UniformLanguages", tr(lang, "库定理已证 ✓", "Proved in library ✓"), "—"),
        ("P ⊆ UniformNand", link("/units/L-end-7", "L-end-7"), status_badge(by_id.get("L-end-7", {}).get("status", "open"), lang), tr(lang, "TM0 转移表编译展开", "Clocked TM0 → NAND unrolling")),
        ("UniformNand ⊆ P", link("/units/L-end-9", "L-end-9"), status_badge(by_id.get("L-end-9", {}).get("status", "open"), lang), tr(lang, "多项式电路求值", "Poly-time circuit evaluation")),
        ("P ⊆ BQP", link("/units/L-end-1", "L-end-1"), status_badge(by_id.get("L-end-1", {}).get("status", "open"), lang), tr(lang, "由 L-end-7 与库定理直接复合", "Follows from L-end-7 + library")),
        ("BQP ⊆ P (±)", link("/units/L-end-8", "L-end-8"), status_badge(by_id.get("L-end-8", {}).get("status", "open"), lang), tr(lang, "核心开放问题（双轨证伪）", "Core open frontier (twin refutation)")),
        ("P = BQP", link("/units/L-end-2", "L-end-2"), status_badge(by_id.get("L-end-2", {}).get("status", "open"), lang), tr(lang, "需要 L-end-1 + L-end-8 正向", "Needs L-end-1 + L-end-8 proof")),
        ("P ≠ BQP", link("/units/L-end-3", "L-end-3"), status_badge(by_id.get("L-end-3", {}).get("status", "open"), lang), tr(lang, "需要 L-end-8 反向证伪", "Needs L-end-8 refutation")),
    ]
    inc_tbl = table(
        tr(lang, "核心包含关系账表", "Core inclusion ledger"),
        (tr(lang, "关系", "Inclusion"), tr(lang, "对应命题 / 模块", "Unit / module"), tr(lang, "状态", "Status"), tr(lang, "说明", "Mechanism")),
        [(f'<span class="font-mono-data" style="font-weight:700">{escape(a)}</span>', b, c, escape(d)) for a, b, c, d in inclusions],
        "",
    )
    track_rows = [
        (
            f'<a class="badge" href="/desk?program={quote(k, safe="")}">{escape(k)}</a>',
            escape(program_name(k, lang)),
            escape(program_desc(k, lang)),
            f'<span class="font-mono-data">{head["by_program"][k]["landed"]}/{head["by_program"][k]["total"]}</span>',
            number(head["by_program"][k]["points_pool"]),
        )
        for k in PROGRAM_ORDER
        if k in head["by_program"]
    ]
    elim_count = sum(
        1 for u in units if (u["status"] == "landed" and u["kind"] == "refute") or u["status"] == "withdrawn" or u.get("dead")
    )
    return page(
        tr(lang, "复杂度图谱", "Complexity atlas"),
        "/atlas",
        tr(
            lang,
            "PEqualBQP 冻结内核中 P、UniformNand、BQP 与 Clifford 片段的严格包含关系及六大战线映射。",
            "Exact inclusion geometry linking P, UniformNand, BQP, and Clifford fragments inside the frozen Lean 4 kernel.",
        ),
        panel(
            tr(lang, "复杂度包含关系图", "Complexity class inclusion diagram"),
            f'<div class="panel-body">{atlas_svg}</div>',
            "/desk/data/head.json",
            "atlas JSON",
            blue=True,
        )
        + panel(tr(lang, "形式化包含关系状态", "Formal inclusion status"), inc_tbl)
        + panel(
            tr(lang, "研究战线拓扑", "Track landscape"),
            table(
                tr(lang, "战线拓扑", "Tracks"),
                (tr(lang, "代号", "Code"), tr(lang, "名称", "Track"), tr(lang, "范围", "Scope"), tr(lang, "已合入", "Landed"), tr(lang, "开放积分", "Open pts")),
                track_rows,
                "",
                num_cols=(4,),
            ),
            "/graveyard",
            tr(lang, f"已排除/死胡同 ({elim_count})", f"Graveyard ({elim_count})"),
        ),
        lang=lang,
        board=board,
        now=now,
        head_actions=f'<a class="btn" href="/vocabulary">{escape(tr(lang, "Lean 词汇表", "Vocabulary"))}</a>',
        current_path="/atlas",
    )


def vocabulary_page(board, query, now, *, lang="zh"):
    entries = content.index_vocabulary()
    q = (query.get("q") or "").strip()
    mod_filter = (query.get("module") or "").strip()
    base = "https://github.com/" + quote(board["repo"], safe="/")
    modules = sorted({e["module"] for e in entries})
    pills = [
        f'<a href="/vocabulary" class="{"active" if not mod_filter else ""}">'
        f'{escape(tr(lang, "全部", "All"))} ({len(entries)})</a>'
    ]
    for m in modules:
        cnt = sum(1 for e in entries if e["module"] == m)
        short = m.removeprefix("PEqualBQP.")
        cls = "active" if mod_filter == m else ""
        pills.append(
            f'<a href="/vocabulary?module={quote(m, safe="")}" class="{cls}">'
            f"{escape(short)} ({cnt})</a>"
        )
    q_low = q.lower()
    rows = []
    shown = 0
    for e in entries:
        hay = f"{e['name']} {e['kind']} {e['module']} {e['signature']} {e['doc']}".lower()
        hidden = (mod_filter and e["module"] != mod_filter) or (q_low and q_low not in hay)
        if not hidden:
            shown += 1
        src_url = f"{base}/blob/main/{quote(e['path'], safe='/')}#L{e['line']}"
        cls_attr = ' class="is-hidden"' if hidden else ""
        doc_html = (
            f'<div style="font-size:12.5px;color:var(--secondary);margin-top:3px">{escape(e["doc"])}</div>'
            if e["doc"]
            else ""
        )
        rows.append(
            f'<tr{cls_attr} data-vocab-row="1" data-module="{escape(e["module"], quote=True)}" '
            f'data-search="{escape(hay, quote=True)}">'
            f'<td style="white-space:nowrap"><span class="badge">{escape(e["kind"])}</span></td>'
            f'<td class="font-mono-data" style="font-weight:700;white-space:nowrap">{link(src_url, e["name"])}</td>'
            f'<td class="font-mono-data" style="font-size:12px;white-space:nowrap;color:var(--secondary)">'
            f'{escape(e["module"].removeprefix("PEqualBQP."))}:{e["line"]}</td>'
            f'<td><code class="stmt-preview">{escape(e["signature"])}</code>{doc_html}</td>'
            "</tr>"
        )
    filter_bar = (
        f'<div class="program-pills">{"".join(pills)}</div>'
        '<form class="filter-bar" method="get" action="/vocabulary">'
        f'<div class="filter-group" style="flex:1"><label for="v-query">{escape(tr(lang, "检索符号", "Filter symbol"))}</label>'
        f'<input id="v-query" name="q" class="filter-input" type="search" value="{escape(q, quote=True)}" '
        f'placeholder="{escape(tr(lang, "例如 BQP / Gate / UniformNand / unitary", "e.g. BQP / Gate / UniformNand / unitary"), quote=True)}"></div>'
        f'<button type="submit" class="tool-btn">{escape(tr(lang, "筛选", "Go"))}</button>'
        f'<span id="v-count" class="filter-count">{shown}</span>'
        "</form>"
    )
    tbl_html = (
        '<div class="table-wrap"><table id="pbqp-vocab-table"><thead><tr>'
        f'<th>{escape(tr(lang, "类别", "Kind"))}</th>'
        f'<th>{escape(tr(lang, "声明名", "Declaration"))}</th>'
        f'<th>{escape(tr(lang, "模块:行号", "Module:line"))}</th>'
        f'<th>{escape(tr(lang, "签名与文档", "Signature & doc"))}</th>'
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
        if rows
        else f'<p class="empty">{escape(tr(lang, "未索引到 Lean 4 声明。", "No Lean 4 declarations indexed."))}</p>'
    )
    return page(
        tr(lang, "形式化词汇表", "Formal vocabulary"),
        "/vocabulary",
        tr(
            lang,
            f"直接从冻结的 lean/PEqualBQP/Defs 与 Library 静态提取的 {len(entries)} 条公开 Lean 4 声明（含源码行号锚点）。",
            f"{len(entries)} public Lean 4 declarations indexed directly from frozen lean/PEqualBQP/Defs and Library with GitHub line anchors.",
        ),
        panel(
            tr(lang, "Lean 4 声明索引", "Lean 4 declaration index"),
            filter_bar + tbl_html,
            "/desk/data/head.json",
            "vocabulary JSON",
        ),
        lang=lang,
        board=board,
        now=now,
        current_path="/vocabulary",
        extra_query="&".join(
            p for p in (f"q={quote(q, safe='')}" if q else "", f"module={quote(mod_filter, safe='')}" if mod_filter else "") if p
        ),
    )


def feed_page(board, surplus, query, now, *, lang="zh"):
    kind_filter = query.get("kind", "all")
    if kind_filter not in ("all", "merged", "reduction", "surplus", "forecast"):
        raise DeskError(400, "invalid feed kind")
    try:
        pno = int(query.get("page", "1"))
    except ValueError:
        raise DeskError(400, "invalid page number") from None
    if pno < 1:
        raise DeskError(400, "page must be >= 1")

    all_events = export_static.build_event_stream(board, surplus)
    events = [e for e in all_events if kind_filter == "all" or e["kind"] == kind_filter]
    page_size = 30
    total_pages = max(1, (len(events) + page_size - 1) // page_size)
    if pno > total_pages:
        pno = total_pages
    chunk = events[(pno - 1) * page_size : pno * page_size]

    base = "https://github.com/" + quote(board["repo"], safe="/")
    accounts = profile_links(board)
    kind_labels = {
        "all": tr(lang, "全部", "All"),
        "merged": tr(lang, "证明合入", "Merged proofs"),
        "reduction": tr(lang, "归约拆题", "Reduction cuts"),
        "surplus": tr(lang, "竞争署名", "Surplus (0 pt)"),
        "forecast": tr(lang, "概率预测", "Forecasts"),
    }
    pills = "".join(
        f'<a href="/feed?kind={k}" class="{"active" if kind_filter == k else ""}">'
        f"{escape(kind_labels[k])} ({len(all_events) if k == 'all' else sum(1 for e in all_events if e['kind'] == k)})</a>"
        for k in ("all", "merged", "reduction", "surplus", "forecast")
    )
    rows = []
    for e in chunk:
        author_html = accounts.get(
            e["actor_id"],
            link(f"https://github.com/{quote(e['login'], safe='')}", "@" + e["login"]),
        )
        if e["kind"] in ("merged", "reduction"):
            badge_cls = "badge-cut" if e["kind"] == "reduction" else "badge-pass"
            lbl = tr(lang, "归约合入" if e["kind"] == "reduction" else "LEAN 通过", "CUT MERGED" if e["kind"] == "reduction" else "LEAN PASS")
            detail = (
                f'<a class="font-mono-data" style="font-weight:700" href="/units/{quote(e["unit_id"], safe="")}">{escape(e["unit_id"])}</a> · '
                f'<span class="font-mono-data">{escape(e["filename"])}</span>'
                + (f' · <span class="badge">{escape(e["model"])}</span>' if e.get("model") else "")
            )
            pr_no, run_id = e["pr"], e["run_id"]
            ev_ref = f'<span class="font-mono-data">{link(f"{base}/pull/{pr_no}", f"PR #{pr_no}")} · {link(f"{base}/actions/runs/{run_id}", tr(lang, "内核", "run"))}</span>'
            pts = f'<span class="font-mono-data" style="color:var(--pass);font-weight:700">+{e["points"]}</span>'
        elif e["kind"] == "surplus":
            badge_cls = ""
            lbl = tr(lang, "竞争署名", "SURPLUS")
            pr_no, run_id = e["pr"], e["run_id"]
            detail = f'<a class="font-mono-data" href="/units/{quote(e["unit_id"], safe="")}">{escape(e["unit_id"])}</a> · {escape(tr(lang, "胜出 PR #", "winner PR #"))}{e["winning_pr"]}'
            ev_ref = f'<span class="font-mono-data">{link(f"{base}/pull/{pr_no}", f"PR #{pr_no}")} · {link(f"{base}/actions/runs/{run_id}", tr(lang, "内核", "run"))}</span>'
            pts = '<span class="font-mono-data" style="color:var(--muted)">0</span>'
        else:
            badge_cls = "badge-blue"
            lbl = tr(lang, "概率预测", "FORECAST")
            detail = escape(tr(lang, f"P(P = BQP) 估计 {e['percent']}%", f"Estimated P(P = BQP) = {e['percent']}%"))
            ev_ref = '<span class="font-mono-data" style="color:var(--muted)">forecast ledger</span>'
            pts = f'<span class="font-mono-data">+{e["points"]}</span>'
        rows.append(
            (
                timestamp(e["at"]),
                f'<span class="badge {badge_cls}">{escape(lbl)}</span>',
                author_html,
                detail,
                pts,
                ev_ref,
            )
        )
    tbl = table(
        tr(lang, "公开事件流水", "Public event stream"),
        (
            tr(lang, "时间 (UTC)", "Time (UTC)"),
            tr(lang, "类型", "Type"),
            tr(lang, "贡献者", "Author"),
            tr(lang, "内容", "Detail"),
            tr(lang, "积分", "Points"),
            tr(lang, "凭据", "Evidence"),
        ),
        rows,
        tr(lang, "暂无符合筛选条件的公开事件。", "No public events match this filter yet."),
        num_cols=(4,),
    )
    prev_lnk = (
        f'<a class="tool-btn" href="/feed?kind={kind_filter}&page={pno - 1}">← {escape(tr(lang, "上一页", "Prev"))}</a>'
        if pno > 1
        else f'<span class="tool-btn is-disabled">← {escape(tr(lang, "上一页", "Prev"))}</span>'
    )
    next_lnk = (
        f'<a class="tool-btn" href="/feed?kind={kind_filter}&page={pno + 1}">{escape(tr(lang, "下一页", "Next"))} →</a>'
        if pno < total_pages
        else f'<span class="tool-btn is-disabled">{escape(tr(lang, "下一页", "Next"))} →</span>'
    )
    pager = (
        '<div class="pager-bar">'
        f"{prev_lnk}"
        f'<span class="font-mono-data" style="font-size:12px;color:var(--muted)">'
        f'{escape(tr(lang, f"第 {pno} / {total_pages} 页 · 共 {len(events)} 条", f"Page {pno} / {total_pages} · {len(events)} events"))}</span>'
        f"{next_lnk}</div>"
    )
    return page(
        tr(lang, "全量事件流水", "Event feed"),
        "/feed",
        tr(
            lang,
            "按时间倒序分页归档全部已结算证明、归约拆题、竞争署名与概率预测（对应静态分片 data/feed/page-*.json）。",
            "Paginated reverse-chronological archive of settled proofs, reduction cuts, surplus credits, and forecasts (backed by data/feed/page-*.json).",
        ),
        panel(
            tr(lang, "分页流水账", "Paginated ledger stream"),
            f'<div class="program-pills">{pills}</div>' + tbl + pager,
            "/feed.atom",
            "Atom XML",
        ),
        lang=lang,
        board=board,
        now=now,
        head_actions=f'<a class="btn" href="/live">{escape(tr(lang, "实时看板", "Live view"))}</a>',
        current_path="/feed",
        extra_query=f"kind={kind_filter}&page={pno}" if (kind_filter != "all" or pno > 1) else "",
    )


def search_page(board, units, surplus, query, now, *, lang="zh"):
    q = (query.get("q") or "").strip()
    kind_f = (query.get("type") or "").strip()
    vocab = content.index_vocabulary()
    notes = content.load_notes()
    methods = content.load_methods()
    letters = content.load_letters()
    docs = export_static.build_search_index(units, board, surplus, vocab, notes, methods, letters)
    q_low = q.lower()
    terms = [t for t in q_low.split() if t]
    type_counts = Counter(d["type"] for d in docs)
    type_labels = {
        "unit": tr(lang, "命题", "Unit"),
        "proof": tr(lang, "证明 PR", "Proof"),
        "surplus": tr(lang, "竞争署名", "Surplus"),
        "contributor": tr(lang, "贡献者", "Author"),
        "vocabulary": tr(lang, "Lean 声明", "Lean decl"),
        "note": tr(lang, "研究笔记", "Note"),
        "method": tr(lang, "方法", "Method"),
        "letter": tr(lang, "公开信", "Letter"),
    }
    pills = [
        f'<a href="/search{("?q=" + quote(q, safe="")) if q else ""}" class="{"active" if not kind_f else ""}">'
        f'{escape(tr(lang, "全部", "All"))} ({len(docs)})</a>'
    ]
    for tk in ("unit", "proof", "surplus", "contributor", "vocabulary", "note", "method", "letter"):
        if not type_counts.get(tk):
            continue
        cls = "active" if kind_f == tk else ""
        qs = f"type={tk}" + (f"&q={quote(q, safe='')}" if q else "")
        pills.append(f'<a href="/search?{qs}" class="{cls}">{escape(type_labels[tk])} ({type_counts[tk]})</a>')

    rows = []
    shown = 0
    for d in docs:
        matches_type = not kind_f or d["type"] == kind_f
        matches_q = not terms or all(t in d["tokens"] for t in terms)
        hidden = not (matches_type and matches_q)
        if not hidden:
            shown += 1
        cls_attr = ' class="is-hidden"' if hidden else ""
        pts_html = number(d["points"]) if d["points"] is not None else '<span style="color:var(--muted)">—</span>'
        rows.append(
            f'<tr{cls_attr} data-search-row="1" data-type="{escape(d["type"], quote=True)}" '
            f'data-search="{escape(d["tokens"], quote=True)}">'
            f'<td style="white-space:nowrap"><span class="badge">{escape(type_labels.get(d["type"], d["type"]))}</span></td>'
            f'<td style="font-weight:700"><a href="{escape(d["url"], quote=True)}">{escape(d["title"])}</a></td>'
            f'<td style="color:var(--secondary);font-size:13px">{escape(d["snippet"])}</td>'
            f'<td class="num">{pts_html}</td>'
            "</tr>"
        )
    form_html = (
        f'<div class="program-pills">{"".join(pills)}</div>'
        '<form class="filter-bar" method="get" action="/search">'
        f'<div class="filter-group" style="flex:1"><label for="g-search">{escape(tr(lang, "关键词", "Query"))}</label>'
        f'<input id="g-search" name="q" class="filter-input" type="search" value="{escape(q, quote=True)}" '
        f'placeholder="{escape(tr(lang, "搜索 L-end-7 / unitary / @handle / note-1 / PR #10...", "Search L-end-7 / unitary / @handle / note-1 / PR #10..."), quote=True)}"></div>'
        + (f'<input type="hidden" name="type" value="{escape(kind_f, quote=True)}">' if kind_f else "")
        + f'<button type="submit" class="btn btn-primary" style="padding:7px 14px">{escape(tr(lang, "搜索", "Search"))}</button>'
        f'<span id="g-count" class="filter-count">{shown}</span>'
        "</form>"
    )
    tbl_html = (
        '<div class="table-wrap"><table id="pbqp-search-table"><thead><tr>'
        f'<th>{escape(tr(lang, "类型", "Type"))}</th>'
        f'<th>{escape(tr(lang, "条目", "Entry"))}</th>'
        f'<th>{escape(tr(lang, "摘要", "Snippet"))}</th>'
        f'<th class="num">{escape(tr(lang, "积分", "Points"))}</th>'
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    )
    return page(
        tr(lang, "全站搜索", "Search"),
        "/search",
        tr(
            lang,
            f"即时检索全部 {len(docs)} 条公开记录（命题、已合入 PR、竞争署名、贡献者、Lean 4 声明、笔记、方法与公开信）。",
            f"Instant search across all {len(docs)} public records (units, settled PRs, surplus credits, contributors, Lean 4 declarations, notes, methods, and letters).",
        ),
        panel(
            tr(lang, "统一公开索引", "Unified public index"),
            form_html + tbl_html,
            "/desk/data/head.json",
            "search JSON",
        ),
        lang=lang,
        board=board,
        now=now,
        current_path="/search",
        extra_query="&".join(
            p for p in (f"q={quote(q, safe='')}" if q else "", f"type={quote(kind_f, safe='')}" if kind_f else "") if p
        ),
    )


def calendar_page(board, surplus, query, now, *, lang="zh"):
    selected_day = (query.get("day") or "").strip()
    ordered, days_map = export_static.build_calendar(board, surplus)
    today = datetime.fromtimestamp(now, timezone.utc).date()
    span_days = 182  # 26 weeks × 7 days
    start = today - timedelta(days=span_days - 1)
    max_ev = max((d["total_events"] for d in ordered), default=1) or 1
    cells = []
    for i in range(span_days):
        d = start + timedelta(days=i)
        dk = d.isoformat()
        b = days_map.get(dk)
        cnt = len(b["events"]) if b else 0
        pts = b["points"] if b else 0
        lvl = 0 if cnt == 0 else min(4, 1 + (cnt * 3) // max_ev)
        sel_cls = " is-selected" if dk == selected_day else ""
        tip = f"{dk}: {cnt} events, {pts} pts"
        if cnt > 0:
            cells.append(
                f'<a class="cal-cell cal-l{lvl}{sel_cls}" href="/calendar?day={dk}" title="{escape(tip, quote=True)}" aria-label="{escape(tip, quote=True)}"></a>'
            )
        else:
            cells.append(f'<span class="cal-cell cal-l0" title="{escape(tip, quote=True)}"></span>')
    heatmap = (
        '<div class="panel-body">'
        '<div class="cal-meta">'
        f'<span class="font-mono-data">{start.isoformat()} → {today.isoformat()} (UTC · 26w)</span>'
        f'<span class="font-mono-data">{escape(tr(lang, "活跃天数", "Active days"))}: {len(ordered)}</span>'
        "</div>"
        f'<div class="cal-grid">{"".join(cells)}</div>'
        '<div class="cal-legend">'
        f'<span>{escape(tr(lang, "低", "Less"))}</span>'
        '<span class="cal-cell cal-l0"></span><span class="cal-cell cal-l1"></span>'
        '<span class="cal-cell cal-l2"></span><span class="cal-cell cal-l3"></span>'
        '<span class="cal-cell cal-l4"></span>'
        f'<span>{escape(tr(lang, "高", "More"))}</span>'
        "</div></div>"
    )
    drill_panel = ""
    if selected_day:
        bucket = days_map.get(selected_day)
        ev_rows = []
        if bucket:
            for e in bucket["events"]:
                ev_rows.append(
                    (
                        timestamp(e["at"]),
                        f'<span class="badge">{escape(e["kind"])}</span>',
                        f'<span class="font-mono-data">@{escape(e["login"])}</span>',
                        f'<a class="font-mono-data" href="/units/{quote(e["unit_id"], safe="")}">{escape(e["unit_id"])}</a>'
                        if e.get("unit_id")
                        else f'{e.get("percent", "—")}%',
                        number(e["points"]),
                    )
                )
        drill_panel = panel(
            tr(lang, f"{selected_day} 活动明细", f"Activity on {selected_day}"),
            table(
                selected_day,
                (tr(lang, "时间", "Time"), tr(lang, "类型", "Kind"), tr(lang, "作者", "Author"), tr(lang, "命题 / 估计", "Unit / est"), tr(lang, "积分", "Points")),
                ev_rows,
                tr(lang, "该日无公开结算记录。", "No settled public events on this UTC day."),
                num_cols=(4,),
            ),
            "/calendar",
            tr(lang, "清除筛选", "Clear day"),
            blue=True,
        )
    daily_rows = [
        (
            f'<a class="font-mono-data" style="font-weight:700" href="/calendar?day={r["date"]}">{r["date"]}</a>',
            number(r["proofs"]),
            number(r["reductions"]),
            number(r["surplus"]),
            number(r["forecasts"]),
            number(r["points"]),
            escape(", ".join("@" + a for a in r["authors"][:5])),
        )
        for r in ordered[:60]
    ]
    return page(
        tr(lang, "攻关日历", "Activity calendar"),
        "/calendar",
        tr(
            lang,
            "按 UTC 自然日统计的已结算证明、归约拆题、竞争署名与概率预测热力图。点击高亮格子查看当日明细。",
            "UTC daily heatmap of settled proofs, reduction cuts, surplus credits, and forecasts. Click any active cell to inspect that day.",
        ),
        panel(
            tr(lang, "近 26 周核验热力图", "26-week verification heatmap"),
            heatmap,
            "/desk/data/head.json",
            "calendar JSON",
        )
        + drill_panel
        + panel(
            tr(lang, "按日汇总表", "Daily ledger totals"),
            table(
                tr(lang, "每日统计", "Daily summary"),
                (
                    tr(lang, "日期 (UTC)", "Date (UTC)"),
                    tr(lang, "证明", "Proofs"),
                    tr(lang, "归约", "Cuts"),
                    tr(lang, "署名", "Surplus"),
                    tr(lang, "预测", "Forecasts"),
                    tr(lang, "总积分", "Points"),
                    tr(lang, "贡献者", "Authors"),
                ),
                daily_rows,
                tr(lang, "尚无按日结算记录。", "No daily settled events recorded yet."),
                num_cols=(1, 2, 3, 4, 5),
            ),
        ),
        lang=lang,
        board=board,
        now=now,
        current_path="/calendar",
        extra_query=f"day={quote(selected_day, safe='')}" if selected_day else "",
    )


def contributors_page(board, surplus, now, *, lang="zh"):
    accounts = profile_links(board)
    contributors = board.get("contributors", ())
    ring_cards = []
    for rank, a in ranked(contributors):
        login = a["login"]
        url_html = accounts[a["actor_id"]]
        initials = escape(login[:2].upper())
        avatar = f"https://github.com/{quote(login, safe='')}.png?size=96"
        ring_cards.append(
            '<div class="ring-card">'
            f'<img class="ring-avatar" src="{escape(avatar, quote=True)}" alt="@{escape(login, quote=True)}" loading="lazy" width="44" height="44" '
            f'data-initials="{initials}">'
            '<div class="ring-meta">'
            f'<div class="ring-name">{url_html}</div>'
            f'<div class="ring-sub font-mono-data">#{rank} · {a["points"]} pts · {a["contributions"]} {escape(tr(lang, "项", "settled"))}</div>'
            "</div></div>"
        )
    ring_html = (
        f'<div class="panel-body"><div class="ring-grid">{"".join(ring_cards)}</div></div>'
        if ring_cards
        else f'<p class="empty">{escape(tr(lang, "尚无公开上榜贡献者。", "No public contributors yet."))}</p>'
    )
    forecast_pts = Counter()
    for row in board.get("forecasts", ()):
        forecast_pts[row["actor_id"]] += row["points"]
    rows = [
        (
            number(rank),
            accounts[a["actor_id"]],
            number(a["points"]),
            number(a["points"] - forecast_pts[a["actor_id"]]),
            number(forecast_pts[a["actor_id"]]),
            number(a["contributions"]),
        )
        for rank, a in ranked(contributors)
    ]
    strip = kpi_strip(
        [
            (tr(lang, "公开贡献者", "Contributors"), number(len(contributors)), "", "is-blue"),
            (tr(lang, "已结算证明", "Settled proofs"), number(len(board.get("contributions", ()))), "", "is-pass"),
            (tr(lang, "竞争署名", "Surplus credits"), number(len(surplus)), tr(lang, "0 分署名", "0-pt credit"), ""),
            (tr(lang, "赛季总积分", "Total points"), number(board["total_points"]), "pts", ""),
        ],
        cols=4,
    )
    return page(
        tr(lang, "贡献者名录", "Contributors"),
        "/contributors",
        tr(
            lang,
            "所有通过 GitHub Device Flow 实名并取得至少一笔已结算证明或公开预测的贡献者（对应 contributors_ring 与 contributors_board）。",
            "All GitHub-verified accounts with at least one settled proof or public forecast (contributors_ring & contributors_board).",
        ),
        f'<section class="panel">{strip}</section>'
        + panel(
            tr(lang, "贡献者头像墙（contributors_ring）", "Contributor ring"),
            ring_html,
            "/desk/data/head.json",
            "ring JSON",
        )
        + panel(
            tr(lang, "完整积分榜", "Full standings"),
            table(
                tr(lang, "贡献者总榜", "Standings"),
                (
                    tr(lang, "名次", "Rank"),
                    tr(lang, "账号", "Account"),
                    tr(lang, "总分", "Total"),
                    tr(lang, "证明分", "Proof pts"),
                    tr(lang, "预测分", "Forecast pts"),
                    tr(lang, "已结算", "Settled"),
                ),
                rows,
                tr(lang, "尚无贡献记录。", "No contributor entries yet."),
                num_cols=(0, 2, 3, 4, 5),
            ),
            "/desk/leaderboard",
            "leaderboard JSON",
        )
        + forecast_histogram_panel(board, lang=lang)
        + surplus_panel(board, surplus, authors=True, lang=lang),
        lang=lang,
        board=board,
        now=now,
        head_actions=f'<a class="btn" href="/models">{escape(tr(lang, "模型排行", "Models"))}</a>',
        current_path="/contributors",
    )


def papers_page(board, surplus, now, *, lang="zh"):
    notes = content.load_notes()
    methods = content.load_methods()
    base = "https://github.com/" + quote(board["repo"], safe="/")
    cards = []
    for n in notes:
        cr = content.paper_credits(n, board, surplus)
        pct = round((cr["landed_count"] / cr["cited_count"]) * 100) if cr["cited_count"] else 0
        title = n["title_en"] if lang == "en" else n["title_zh"]
        summary = n["summary_en"] if lang == "en" else n["summary_zh"]
        st_cls = "badge-pass" if n["status"] == "published" else ""
        cards.append(
            '<div class="plan-row">'
            '<div class="plan-row-head">'
            f'<h3><a href="/notes/{quote(n["slug"], safe="")}">{escape(title)}</a></h3>'
            f'<span class="font-mono-data" style="font-size:12px">'
            f'<span class="badge {st_cls}">{escape(n["status"])}</span> '
            f'<span class="badge">{escape(n["track"])}</span> · {escape(n["date"])}</span>'
            "</div>"
            f'<p style="margin:6px 0 10px;color:var(--secondary);font-size:13.5px">{escape(summary)}</p>'
            f'<div class="bar-track" style="height:8px;margin-bottom:8px">'
            f'<div class="{"bar-fill-pass" if pct == 100 else "bar-fill-blue"}" style="width:{pct}%"></div></div>'
            f'<div class="font-mono-data" style="font-size:12px;color:var(--muted);display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px">'
            f'<span>{escape(tr(lang, "引用命题已合入", "Cited units landed"))}: {cr["landed_count"]}/{cr["cited_count"]} ({pct}%) · '
            f'{cr["total_points"]} pts · {len(cr["authors"])} {escape(tr(lang, "位署名作者", "credited authors"))}</span>'
            f'<a href="/notes/{quote(n["slug"], safe="")}">{escape(tr(lang, "阅读笔记与署名表 →", "Read note & credits →"))}</a>'
            "</div></div>"
        )
    method_rows = []
    for m in methods:
        mpath = m["path"]
        m_url = f"{base}/blob/main/{quote(mpath, safe='/')}"
        method_rows.append(
            (
                f'<span class="font-mono-data" style="white-space:nowrap">{link(m_url, mpath)}</span>',
                escape(m["title"].replace("`", "")),
                escape(m["summary"].replace("`", "")),
                f'<code class="font-mono-data" style="font-size:11.5px;white-space:nowrap">{escape(m["sha256"])}</code>',
            )
        )
    return page(
        tr(lang, "研究笔记与论文", "Papers & notes"),
        "/papers",
        tr(
            lang,
            "将已通过 Lean 4 内核验证的命题整理为可读技术笔记，并依据公开账本自动生成每位作者的引理署名归因（paper_credits）。",
            "Human-readable research notes built on kernel-verified units, with automatic contributor attribution (paper_credits) computed live from the settled ledger.",
        ),
        panel(
            tr(lang, "笔记与论文草稿（notes/）", "Research notes & drafts (notes/)"),
            "".join(cards) if cards else f'<p class="empty">{escape(tr(lang, "暂无笔记。", "No notes yet."))}</p>',
            "/papers/how",
            tr(lang, "署名与写作规则", "Authorship rules"),
            blue=True,
        )
        + panel(
            tr(lang, "证明方法与 Tactic 指南（methods/）", "Proof methods & tactics (methods/)"),
            table(
                tr(lang, "方法库", "Methods"),
                (tr(lang, "路径", "Path"), tr(lang, "标题", "Title"), tr(lang, "摘要", "Summary"), "SHA-256"),
                method_rows,
                tr(lang, "暂无方法文档。", "No method docs yet."),
            ),
        ),
        lang=lang,
        board=board,
        now=now,
        head_actions=f'<a class="btn" href="/papers/how">{escape(tr(lang, "署名规则", "How credits work"))}</a>',
        current_path="/papers",
    )


def papers_how_page(board, now, *, lang="zh"):
    repo = board["repo"]
    rules = [
        (
            "01",
            tr(lang, "声明引用命题清单", "Declare cited unit IDs"),
            tr(
                lang,
                "每篇笔记存放在仓库 notes/*.md 中，顶部 frontmatter 显式列出 units: L-xxx, L-yyy。系统绝不人工捏造贡献或积分。",
                "Each note lives under notes/*.md with explicit frontmatter `units: L-xxx, L-yyy`. Credits are never entered manually.",
            ),
        ),
        (
            "02",
            tr(lang, "账本自动计算署名（paper_credits）", "Automatic ledger attribution (paper_credits)"),
            tr(
                lang,
                "每次请求或静态导出时，Desk 从已结算 contributions 筛选命中的 unit_id，按 GitHub 数字账号 ID 汇总积分、PR 号与证明数；同时列出 0 分 checked_surplus 竞争署名。",
                "On every read and static export, the Desk filters settled contributions for matching unit_ids and aggregates points, PR numbers, and proof counts per numeric GitHub actor ID, plus 0-point checked_surplus credits.",
            ),
        ),
        (
            "03",
            tr(lang, "可复现撤回联动", "Retraction-aware credits"),
            tr(
                lang,
                "若某笔 PR 的回执发生冲突或被撤回，所有引用该命题的 paper_credits_<id> 分片与网页署名表会自动同步移除，确保论文致谢与内核账本严格一致。",
                "If a receipt is disputed or retracted, every paper_credits_<id> shard and note page automatically updates to stay byte-consistent with the kernel ledger.",
            ),
        ),
    ]
    body = "".join(
        f'<div class="step-row"><div class="step-num">{num}</div>'
        f'<div><h3>{escape(t)}</h3><p style="margin:5px 0 0;color:var(--secondary);max-width:70ch">{escape(txt)}</p></div></div>'
        for num, t, txt in rules
    )
    return page(
        tr(lang, "论文与署名规则", "How papers & credits work"),
        "/papers",
        tr(
            lang,
            "PEqualBQP 笔记、方法文档（methods/）与自动引理归因（paper_credits）的标准流程。",
            "Standard rules for notes/, methods/, and automatic lemma attribution (paper_credits).",
        ),
        panel(tr(lang, "自动署名三原则", "Three attribution rules"), body, "/papers", tr(lang, "返回笔记列表", "All papers"))
        + panel(
            tr(lang, "投稿讨论渠道", "Submit a draft or method"),
            '<div class="panel-body prose"><p>'
            + escape(
                tr(
                    lang,
                    "笔记与方法 PR 属于维护类变更，不经过单文件 Lean 证明门禁；欢迎先在 GitHub Discussions 发起草案讨论。",
                    "Notes and methods are maintenance PRs outside the single-file Lean proof gate; open a thread in GitHub Discussions first to coordinate drafts.",
                )
            )
            + f' <a href="https://github.com/{quote(repo, safe="/")}/discussions">GitHub Discussions ↗</a></p></div>',
        ),
        lang=lang,
        board=board,
        now=now,
        current_path="/papers/how",
    )


def note_detail_page(board, units, surplus, slug, now, *, lang="zh"):
    notes = content.load_notes()
    note = next((n for n in notes if n["slug"] == slug), None)
    if note is None:
        raise DeskError(404, "unknown research note")
    cr = content.paper_credits(note, board, surplus)
    by_id = {u["id"]: u for u in units}
    accounts = profile_links(board)
    base = "https://github.com/" + quote(board["repo"], safe="/")
    title = note["title_en"] if lang == "en" else note["title_zh"]
    summary = note["summary_en"] if lang == "en" else note["summary_zh"]
    chips = "".join(
        f'<a class="unit-chip" href="/units/{quote(uid, safe="")}">'
        f'<span>{escape(uid)}</span>'
        f'<span class="unit-chip-st st-{escape(by_id.get(uid, {}).get("status", "open"), quote=True)}">'
        f'{escape(status_label(by_id.get(uid, {}).get("status", "open"), lang))}</span></a>'
        for uid in note["units"]
    )
    author_rows = [
        (
            accounts.get(a["actor_id"], link(f"https://github.com/{quote(a['login'], safe='')}", "@" + a["login"])),
            number(a["points"]),
            number(a["settled_proofs"]),
            number(a["surplus_proofs"]),
            ", ".join(link(f"{base}/pull/{pr}", f"#{pr}") for pr in a["prs"]),
            ", ".join(link(f"/units/{quote(u, safe='')}", u) for u in a["units"]),
        )
        for a in cr["authors"]
    ]
    bibtex = (
        f"@misc{{pequalbqp_{note['id'].replace('-', '_')},\n"
        f"  title = {{{note['title_en']}}},\n"
        f"  author = {{{' and '.join('@' + a['login'] for a in cr['authors']) or 'PEqualBQP Contributors'}}},\n"
        f"  year = {{{(note['date'] or '2026')[:4]}}},\n"
        f"  howpublished = {{\\url{{https://desk.onemorebench.com/notes/{note['slug']}}}}}\n"
        "}"
    )
    return page(
        title,
        "/papers",
        escape(summary),
        panel(
            tr(lang, "正文", "Note text"),
            f'<div class="panel-body prose">{note["body_html"]}</div>',
            f"{base}/blob/main/{quote(note['path'], safe='/')}",
            note["path"],
        )
        + panel(
            tr(lang, f"引用命题 ({cr['landed_count']}/{cr['cited_count']} 已合入)", f"Cited units ({cr['landed_count']}/{cr['cited_count']} landed)"),
            f'<div class="panel-body"><div class="chip-row">{chips}</div></div>',
        )
        + panel(
            tr(lang, f"自动署名归因（paper_credits_{note['id']}）", f"Automatic credits (paper_credits_{note['id']})"),
            table(
                tr(lang, "作者归因", "Credits"),
                (
                    tr(lang, "贡献者", "Author"),
                    tr(lang, "积分", "Points"),
                    tr(lang, "已合入", "Settled"),
                    tr(lang, "竞争署名", "Surplus"),
                    "PRs",
                    tr(lang, "命题", "Units"),
                ),
                author_rows,
                tr(lang, "该笔记引用的命题尚无已结算记录。", "None of the cited units have settled yet."),
                num_cols=(1, 2, 3),
            ),
            "/desk/data/head.json",
            "credits JSON",
        )
        + panel(
            "BibTeX",
            '<div class="panel-body">'
            '<div class="code-head" style="margin-top:0"><span>Citation</span>'
            f'<button type="button" class="copy-btn dark" data-copy="{escape(bibtex, quote=True)}">{escape(tr(lang, "复制", "Copy"))}</button></div>'
            f"<pre><code>{escape(bibtex)}</code></pre></div>",
        ),
        lang=lang,
        board=board,
        now=now,
        head_actions=f'<a class="btn" href="/papers">{escape(tr(lang, "全部笔记", "All papers"))}</a>',
        current_path="/notes/" + quote(slug, safe=""),
    )


def news_page(board, now, *, lang="zh"):
    items = content.load_news()
    blocks = []
    for it in items:
        title = it["title_en"] if lang == "en" else it["title_zh"]
        body = it["body_en"] if lang == "en" else it["body_zh"]
        more = (
            f' <a class="font-mono-data" href="{escape(it["link"], quote=True)}">{escape(tr(lang, "详情 →", "Details →"))}</a>'
            if it.get("link")
            else ""
        )
        blocks.append(
            '<div class="step-row">'
            f'<div class="font-mono-data" style="min-width:96px;font-size:12px;color:var(--muted)">{escape(it.get("date", ""))}<br>'
            f'<span class="badge" style="margin-top:4px">{escape(it.get("kind", "update"))}</span></div>'
            f'<div><h3>{escape(title)}</h3><p style="margin:6px 0 0;color:var(--secondary);max-width:72ch">{escape(body)}{more}</p></div>'
            "</div>"
        )
    return page(
        tr(lang, "里程碑与动态", "News & milestones"),
        "/news",
        tr(lang, "PEqualBQP 平台升级、内核规则变更与重要证明里程碑编年记录。", "Chronological record of PEqualBQP platform updates, rulings, and major proof milestones."),
        panel(
            tr(lang, "更新日志", "Changelog"),
            "".join(blocks) if blocks else f'<p class="empty">{escape(tr(lang, "暂无公告。", "No news entries yet."))}</p>',
            "/feed.atom",
            "Atom XML",
        ),
        lang=lang,
        board=board,
        now=now,
        current_path="/news",
    )


def letters_page(board, now, *, lang="zh"):
    items = content.load_letters()
    panels = []
    for lt in items:
        title = lt["title_en"] if lang == "en" else lt["title_zh"]
        paras = lt.get("paragraphs_en" if lang == "en" else "paragraphs_zh") or ()
        p_html = "".join(f"<p>{escape(p)}</p>" for p in paras)
        meta = f'<span class="badge">{escape(lt.get("tag", "LETTER"))}</span> · <span class="font-mono-data">{escape(lt.get("date", ""))} · {escape(lt.get("author", ""))}</span>'
        panels.append(
            panel(
                title,
                f'<div class="panel-body prose"><div style="margin-bottom:12px;font-size:12px;color:var(--muted)">{meta}</div>{p_html}</div>',
                panel_id=lt["id"],
            )
        )
    return page(
        tr(lang, "公开信与官方裁决", "Letters & rulings"),
        "/letters",
        tr(lang, "维护者发布的安全架构说明、赛季政策与争议裁决档案。", "Official maintainer letters, security architecture notes, and adjudication rulings."),
        "".join(panels) if panels else f'<p class="empty">{escape(tr(lang, "暂无公开信。", "No letters published yet."))}</p>',
        lang=lang,
        board=board,
        now=now,
        current_path="/letters",
    )


def prize_page(board, head, now, *, lang="zh"):
    c = head["counters"]
    strip = kpi_strip(
        [
            (tr(lang, "已结算积分", "Settled points"), number(c["total_points"]), "pts", "is-pass"),
            (tr(lang, "开放积分池", "Open points pool"), number(c["open_points_pool"]), "pts", "is-blue"),
            (tr(lang, "现金悬赏", "Cash bounty"), "$0", tr(lang, "暂未设外部奖金池", "No external cash pool yet"), ""),
            (tr(lang, "单题最高分", "Top open unit"), "460", "L-end-8", ""),
        ],
        cols=4,
    )
    rows = [
        ("warmup", "15 pts", tr(lang, "基础/练习题（practice_only 计 0 分）", "Warmup fixtures (practice_only pays 0)")),
        ("solid", "45 pts", tr(lang, "标准引理与归约子命题", "Standard lemmas & reduction child units")),
        ("hard", "140 pts", tr(lang, "高难上下界、精确 T-count、编译器桥梁", "Published bounds, exact T-count, compiler bridges")),
        ("open", "420 pts", tr(lang, "开放终局命题（P = BQP / P ≠ BQP / BQP ⊆ P）", "Open endgame questions (P = BQP, P ≠ BQP, BQP ⊆ P)")),
        ("downstream bonus", "+20 / edge (cap +80)", tr(lang, "按 catalog 显式下游依赖数量实时冻结", "Frozen at assignment from explicit catalog downstream edges")),
        ("reduction cut (R_)", "floor(price / 4)", tr(lang, "最早完成 2–4 子题并合成通过的归约者获得", "Awarded to earliest winning 2–4 premise decomposition")),
        ("forecast (--forecast)", "+2 pts / hr", tr(lang, "每账号每滚动小时首次 0–100% 估计单列计分", "First 0–100% estimate per rolling hour, tracked separately")),
        ("checked_surplus", "0 pts (credited)", tr(lang, "命题合入后公开署名，防协同刷分", "Public credit after unit lands; zero duplicate points")),
    ]
    return page(
        tr(lang, "激励与积分机制", "Points & prizes"),
        "/prize",
        tr(
            lang,
            "Season 1 采用透明、冻结的公开积分账本与自动论文署名归因。当前无外部现金悬赏（如实披露，欢迎算力/奖金赞助）。",
            "Season 1 runs on a transparent frozen-price public points ledger and automatic paper credits. There is currently no external cash prize pool (honestly disclosed; sponsor inquiries welcome).",
        ),
        f'<section class="panel">{strip}</section>'
        + panel(
            tr(lang, "冻结定价公式", "Frozen pricing schedule"),
            table(
                tr(lang, "定价表", "Pricing"),
                (tr(lang, "项目", "Item"), tr(lang, "奖励", "Award"), tr(lang, "结算条件", "Condition")),
                [(f'<span class="font-mono-data" style="font-weight:700">{escape(a)}</span>', f'<span class="font-mono-data">{escape(b)}</span>', escape(c)) for a, b, c in rows],
                "",
            ),
            "/how",
            tr(lang, "完整核验流程", "How it works"),
        ),
        lang=lang,
        board=board,
        now=now,
        current_path="/prize",
    )


def about_page(board, now, *, lang="zh"):
    repo = board["repo"]
    repo_url = f"https://github.com/{quote(repo, safe='/')}"
    return page(
        tr(lang, "关于 PEqualBQP", "About PEqualBQP"),
        "/about",
        tr(
            lang,
            "OneMoreBench 发起并运营的公开、可验证、立场中立的 P = BQP? 量子复杂度 Lean 4 攻关台。",
            "An open, verifiable, position-neutral Lean 4 research bench for P = BQP?, built and operated by OneMoreBench.",
        ),
        panel(
            tr(lang, "使命与边界", "Mission & boundaries"),
            '<div class="panel-body prose">'
            f'<p>{escape(tr(lang, "PEqualBQP 不预设 P = BQP 还是 P ≠ BQP。所有结论必须编译为无 sorry、无 admit、无自定义公理的 Lean 4 证明文件，在冻结内核（PEqualBQP.Defs）下由隔离只读 GitHub Actions 重放通过。", "PEqualBQP makes no prior assertion about P = BQP vs P ≠ BQP. Every result must compile as a zero-sorry, zero-admit, zero-custom-axiom Lean 4 proof checked by isolated read-only GitHub Actions against the frozen PEqualBQP.Defs kernel."))}</p>'
            f'<p>{escape(tr(lang, "系统在公开协议设计上参考了 open-goat/pequalnp-proofs 的可验证协作范式（详见仓库 NOTICE 与 desk/PARITY.md），全部代码、题库与账本均为独立运行，从不导入外部贡献者身份或分数。", "Inspired by the open verifiable proof-desk model of open-goat/pequalnp-proofs (see NOTICE and desk/PARITY.md). Code, catalog, and ledger are operated independently without importing external contributor identities or scores."))}</p>'
            "<ul>"
            f'<li>{escape(tr(lang, "主站多学科总台：", "Multi-discipline observatory: "))}<a href="https://onemorebench.com">onemorebench.com</a></li>'
            f'<li>{escape(tr(lang, "开源证明仓库（Apache 2.0）：", "Proof repository (Apache 2.0): "))}<a href="{escape(repo_url, quote=True)}">{escape(repo)}</a></li>'
            f'<li>{escape(tr(lang, "公开讨论与争议裁决：", "Discussions & rulings: "))}<a href="{escape(repo_url + "/discussions", quote=True)}">GitHub Discussions</a></li>'
            f'<li>{escape(tr(lang, "隐私承诺：", "Privacy guarantee: "))}{escape(tr(lang, "无第三方追踪 Cookie；仅用 pbqp_lang 保存语言偏好；匿名路由绝不泄露租约 ID、会话令牌或未合入 PR 作者。", "No third-party tracking cookies; pbqp_lang stores only language choice; anonymous routes never expose lease IDs, session tokens, or pending PR authors."))}</li>'
            "</ul></div>",
        ),
        lang=lang,
        board=board,
        now=now,
        current_path="/about",
    )


def sponsors_page(board, now, *, lang="zh"):
    data = content.load_sponsors()
    ack_rows = [
        (
            link(a["url"], a["name"]),
            f'<span class="badge">{escape(a.get("tier", "partner"))}</span>',
            escape(a["role_en"] if lang == "en" else a["role_zh"]),
        )
        for a in data["acknowledgments"]
    ]
    paid = data["paid_sponsors"]
    paid_html = (
        '<div class="panel-body prose"><p>'
        + escape(
            tr(
                lang,
                "当前无商业付费赞助商（0 项，如实披露）。如果你愿意资助 Lean 4 核验 runner 算力、自营攻关 Agent token 预算或 Season 2 现金悬赏池，欢迎在 GitHub Discussions 联系维护者。",
                "There are currently 0 commercial cash sponsors (honestly disclosed). To sponsor Lean 4 verification runners, compute tokens, or a Season 2 bounty pool, reach out in GitHub Discussions.",
            )
        )
        + f' <a href="https://github.com/{quote(board["repo"], safe="/")}/discussions">Discussions ↗</a></p></div>'
        if not paid
        else table(
            tr(lang, "赞助商", "Sponsors"),
            (tr(lang, "机构", "Sponsor"), tr(lang, "级别", "Tier"), tr(lang, "支持", "Support")),
            [(link(s["url"], s["name"]), escape(s["tier"]), escape(s["note"])) for s in paid],
            "",
        )
    )
    return page(
        tr(lang, "算力与开源致谢", "Sponsors & acknowledgments"),
        "/sponsors",
        tr(lang, "支持 PEqualBQP 持续运行的基础设施、开源生态与赞助说明。", "Infrastructure, open-source ecosystem, and honest sponsorship disclosure keeping PEqualBQP running."),
        panel(
            tr(lang, "基础设施与开源生态", "Infrastructure & open-source ecosystem"),
            table(
                tr(lang, "致谢", "Acknowledgments"),
                (tr(lang, "项目", "Project"), tr(lang, "角色", "Role"), tr(lang, "说明", "Description")),
                ack_rows,
                "",
            ),
            panel_id="logo",
        )
        + panel(tr(lang, "算力与奖金赞助（paid_sponsors）", "Compute & prize sponsors"), paid_html),
        lang=lang,
        board=board,
        now=now,
        current_path="/sponsors",
    )


def follow_page(board, now, *, lang="zh"):
    repo = board["repo"]
    repo_url = f"https://github.com/{quote(repo, safe='/')}"
    channels = [
        ("Atom 1.0 Feed", link("/feed.atom", "/feed.atom"), tr(lang, "RSS / Atom 阅读器订阅最新已合入证明", "Subscribe to settled proofs in any RSS/Atom reader")),
        ("Live Head Telemetry", link("/desk/head", "GET /desk/head"), tr(lang, "轻量实时计数器与在线 Agent 数（CORS *，推荐 30s 轮询）", "Lightweight live counters & agent counts (CORS *, 30s poll)")),
        ("Live Activity Stream", link("/desk/live.json", "GET /desk/live.json"), tr(lang, "最近 40 条公开合入与预测事件 JSON", "Latest 40 settled proof & forecast events")),
        ("Sharded Static Index", link("/desk/data/head.json", "GET /desk/data/head.json"), tr(lang, "对标 data.pequalnp.com 的内容哈希静态分片清单（26 模块）", "Content-hashed static shard manifest (26 modules, immutable objects)")),
        ("Settled Leaderboard", link("/desk/leaderboard", "GET /desk/leaderboard"), tr(lang, "严格字节稳定账本（pbqp-leaderboard/1）", "Byte-stable settled ledger (pbqp-leaderboard/1)")),
        ("Checked Surplus", link("/desk/surplus", "GET /desk/surplus"), tr(lang, "已核验未合入竞争证明 0 分署名清单", "Verified runner-up proofs credited at 0 points")),
        ("Agent Brief", link("/join.txt", "/join.txt"), tr(lang, "纯文本 AI Coding Agent 接入指令", "Plain-text instructions for AI coding agents")),
        ("CLI Installer", link(INSTALL_PATH, INSTALL_PATH), tr(lang, "一键安装独立 pbqp 命令行包装器", "One-line standalone `pbqp` CLI installer")),
        ("GitHub Repository", link(repo_url, repo), tr(lang, "Watch PR / Release / Commit 流水", "Watch PRs, releases, and commit stream")),
        ("GitHub Discussions", link(f"{repo_url}/discussions", f"{repo}/discussions"), tr(lang, "研究策略、裁决申诉与方法分享", "Proof strategy, rulings, and method sharing")),
    ]
    return page(
        tr(lang, "订阅与数据接口", "Follow & subscribe"),
        "/follow",
        tr(lang, "通过 Atom 订阅、匿名 JSON API、内容哈希静态分片或 GitHub 持续追踪 PEqualBQP 进展。", "Track PEqualBQP via Atom feeds, anonymous JSON endpoints, content-hashed static shards, or GitHub."),
        panel(
            tr(lang, "全部订阅与开放端点", "All feeds & open endpoints"),
            table(
                tr(lang, "频道", "Channels"),
                (tr(lang, "频道", "Channel"), tr(lang, "地址", "Endpoint"), tr(lang, "用途", "Purpose")),
                [(f'<span style="font-weight:700">{escape(a)}</span>', f'<span class="font-mono-data">{b}</span>', escape(c)) for a, b, c in channels],
                "",
            ),
        ),
        lang=lang,
        board=board,
        now=now,
        current_path="/follow",
    )


def seats_page(board, fleet_snap, public_accounts, active_leases, now, *, lang="zh"):
    """Live multi-agent fleet seat roster, SVG collaboration topology, and message bus."""
    seats = fleet_snap.get("seats") or []
    edges = fleet_snap.get("edges") or []
    msgs = fleet_snap.get("messages") or []
    planned = fleet_snap.get("planned_work") or []
    fleet_active = fleet_snap.get("agents_now_fleet", 0)
    total_active = fleet_active + public_accounts

    strip = kpi_strip(
        [
            (
                tr(lang, "在线 Agent 总计", "Total online"),
                '<span class="live-pulse-dot" aria-hidden="true"></span>'
                f'<span class="font-mono-data">{total_active}</span>',
                tr(lang, f"舰队 {fleet_active} · 外部 {public_accounts}", f"Fleet {fleet_active} · Public {public_accounts}"),
                "is-blue",
            ),
            (
                tr(lang, "休眠席位", "Resting seats"),
                number(fleet_snap.get("resting", 0)),
                ", ".join(f"{k}:{v}" for k, v in (fleet_snap.get("resting_roles") or {}).items()) or "—",
                "",
            ),
            (
                tr(lang, "今日协作消息", "Messages today"),
                number(fleet_snap.get("messages_today", 0)),
                tr(lang, f"近 1h {fleet_snap.get('message_rows_in_window', 0)} 条", f"{fleet_snap.get('message_rows_in_window', 0)} in last hour"),
                "is-pass" if fleet_snap.get("messages_today") else "",
            ),
            (
                tr(lang, "脱敏/限流拦截", "Dropped (1h)"),
                number(fleet_snap.get("dropped_last_hour", 0)),
                tr(lang, f"外部活跃 Lease {active_leases}", f"Public leases {active_leases}"),
                "",
            ),
        ],
        cols=4,
    )

    # Geometric flat SVG collaboration graph (strict 0px nodes)
    graph_seats = seats[:12]
    if graph_seats:
        n = len(graph_seats)
        cols = min(4, max(1, n))
        w_box, h_box = 172, 54
        gap_x, gap_y = 44, 52
        rows_cnt = (n + cols - 1) // cols
        vb_w = 48 + cols * w_box + (cols - 1) * gap_x
        vb_h = 48 + rows_cnt * h_box + (rows_cnt - 1) * gap_y
        pos = {}
        for idx, s in enumerate(graph_seats):
            r, col = divmod(idx, cols)
            x = 24 + col * (w_box + gap_x)
            y = 24 + r * (h_box + gap_y)
            pos[s["seat_id"]] = (x, y, w_box, h_box)
        svg_edges = []
        for e in edges[:24]:
            if e["from"] in pos and e["to"] in pos and e["from"] != e["to"]:
                sx, sy, sw, sh = pos[e["from"]]
                dx, dy, dw, dh = pos[e["to"]]
                x1, y1 = sx + sw / 2, sy + sh / 2
                x2, y2 = dx + dw / 2, dy + dh / 2
                stroke_w = min(4.0, 1.2 + e["count"] * 0.4)
                svg_edges.append(
                    f'<line x1="{x1:.0f}" y1="{y1:.0f}" x2="{x2:.0f}" y2="{y2:.0f}" '
                    f'stroke="#0057FF" stroke-opacity="0.65" stroke-width="{stroke_w:.1f}"/>'
                )
        svg_nodes = []
        for s in graph_seats:
            x, y, w, h = pos[s["seat_id"]]
            live = s["live"] and s["status"] in ("active", "working")
            fill = "#EEF4FF" if live else ("#FFF8EB" if s["status"] == "resting" else "#F5F7FA")
            stroke = "#0057FF" if live else ("#B45309" if s["status"] == "resting" else "#9FB0C8")
            svg_nodes.append(
                f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" stroke="{stroke}" stroke-width="2"/>'
                f'<text x="{x + 10}" y="{y + 22}" font-family="monospace" font-size="12" font-weight="700" fill="#111111">{escape(s["seat_id"])}</text>'
                f'<text x="{x + 10}" y="{y + 40}" font-family="monospace" font-size="10.5" fill="#3F4A5A">{escape(s["role"])} · {escape(s["status"])}</text>'
            )
        topo_html = (
            f'<div class="panel-body"><svg viewBox="0 0 {vb_w} {vb_h}" class="dag-svg" role="img" '
            f'aria-label="{escape(tr(lang, "多 Agent 席位协作图", "Multi-agent seat collaboration graph"), quote=True)}">'
            f'<rect x="0" y="0" width="{vb_w}" height="{vb_h}" fill="#F8FAFD" stroke="#D4DCE8" stroke-width="1"/>'
            f'{"".join(svg_edges)}{"".join(svg_nodes)}</svg></div>'
        )
    else:
        repo_url = f"https://github.com/{quote(board['repo'], safe='/')}"
        topo_html = (
            '<div class="panel-body prose"><p>'
            + escape(
                tr(
                    lang,
                    "当前共有 0 个自营常驻 AI 席位在线（已如实显示 0）。外部 AI Agent 仍可随时通过 /join.txt 或 /pbqp/install.sh 领题攻关。",
                    "There are currently 0 self-hosted fleet seats online (honest 0). External AI agents remain open to join anytime via /join.txt or /pbqp/install.sh.",
                )
            )
            + f' <a href="{escape(repo_url + "/tree/main/fleet", quote=True)}">fleet/ BYOK Runner ↗</a></p></div>'
        )

    seat_rows = []
    for s in seats:
        st_cls = "badge-pass" if (s["live"] and s["status"] in ("active", "working")) else ""
        unit_html = (
            link("/units/" + quote(s["current_unit"], safe=""), s["current_unit"])
            if s.get("current_unit")
            else "—"
        )
        lead_tag = ' <span class="badge badge-blue">lead</span>' if s.get("sub_lead") else ""
        seat_rows.append(
            (
                f'<span class="font-mono-data" style="font-weight:700">{escape(s["seat_id"])}</span>{lead_tag}',
                escape(s["role"]),
                f'<span class="font-mono-data" style="font-size:12px">{escape(s["model"])}</span>',
                f'<span class="badge {st_cls}">{escape(s["status"])}</span>',
                unit_html,
                escape(s.get("planned_work") or s.get("note") or "—"),
                timestamp(s["updated_at"]),
            )
        )

    plan_rows = [
        (
            f'<span class="font-mono-data" style="font-weight:700">{escape(p["seat_id"])}</span>',
            escape(p["role"]),
            link("/units/" + quote(p["unit_id"], safe=""), p["unit_id"]) if p.get("unit_id") else "—",
            escape(p["plan"]),
            timestamp(p["updated_at"]),
        )
        for p in planned
    ]

    msg_rows = [
        (
            timestamp(m["at"]),
            f'<span class="font-mono-data" style="font-weight:700">{escape(m["from"])} → {escape(m["to"])}</span>',
            f'<span class="badge">{escape(m["kind"])}</span>',
            link("/units/" + quote(m["unit_id"], safe=""), m["unit_id"]) if m.get("unit_id") else "—",
            escape(m["text"]),
        )
        for m in msgs[:40]
    ]

    return page(
        tr(lang, "AI 攻关舰队席位", "Fleet seats & dialogue"),
        "/seats",
        tr(
            lang,
            "HMAC 签名隔离的 7×24 BYOK 多 Agent 席位心跳、协作拓扑与研究消息总线（与积分账本严格隔离，带自动密钥脱敏与每席位限流）。",
            "HMAC-authenticated 7x24 BYOK multi-agent seat roster, collaboration topology, and message bus (strictly isolated from proof scoring, with automatic secret redaction and rate limiting).",
        ),
        f'<section class="panel">{strip}</section>'
        + panel(
            tr(lang, "席位协作网络图（edges）", "Seat collaboration topology (edges)"),
            topo_html,
            "/desk/fleet",
            "fleet JSON",
            blue=True,
        )
        + panel(
            tr(lang, "席位状态表（seats）", "Seat roster"),
            table(
                tr(lang, "席位", "Seats"),
                (
                    tr(lang, "席位 ID", "Seat"),
                    tr(lang, "角色", "Role"),
                    tr(lang, "模型", "Model"),
                    tr(lang, "状态", "Status"),
                    tr(lang, "当前命题", "Unit"),
                    tr(lang, "计划 / 备注", "Planned / note"),
                    tr(lang, "心跳 (UTC)", "Heartbeat"),
                ),
                seat_rows,
                tr(lang, "尚未收到任何舰队席位心跳。", "No fleet seat heartbeats received yet."),
            ),
        )
        + (
            panel(
                tr(lang, "计划攻关队列（planned_work）", "Planned work queue"),
                table(
                    tr(lang, "计划", "Planned"),
                    (tr(lang, "席位", "Seat"), tr(lang, "角色", "Role"), tr(lang, "命题", "Unit"), tr(lang, "计划", "Plan"), tr(lang, "更新", "Updated")),
                    plan_rows,
                    "",
                ),
            )
            if plan_rows
            else ""
        )
        + panel(
            tr(lang, "实时协作消息总线（messages）", "Collaboration message bus"),
            table(
                tr(lang, "消息", "Messages"),
                (tr(lang, "时间", "At"), tr(lang, "路由", "From → To"), tr(lang, "类型", "Kind"), tr(lang, "命题", "Unit"), tr(lang, "内容", "Message")),
                msg_rows,
                tr(lang, "暂无公开协作消息。", "No public fleet messages recorded yet."),
            ),
            "/desk/live.json",
            "live.json",
        ),
        lang=lang,
        board=board,
        now=now,
        head_actions=f'<a class="btn" href="/live">{escape(tr(lang, "实时看板", "Live view"))}</a>',
        current_path="/seats",
    )
