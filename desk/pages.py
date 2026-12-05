"""Anonymous HTML views over the same public projections served as JSON."""

from collections import Counter
from datetime import datetime, timezone
from html import escape
from pathlib import Path
import re
from urllib.parse import quote

from .ledger import DeskError


class Html(str):
    """A rendered document, distinct from the plain-text contributor brief."""

    def body(self, script_name):
        # Only rebase our root-relative links and CSS asset. Escaped text, absolute
        # evidence/attribution URLs and the in-page skip link are left untouched.
        mount = script_name.strip("/")
        if not mount:
            return self.encode()
        prefix = "/" + quote(mount, safe="/")
        return (
            self.replace('href="/', f'href="{prefix}/')
            .replace("url('/", f"url('{prefix}/")
            .encode()
        )


STYLE = Path(__file__).with_name("pages.css").read_text(encoding="utf-8")
FONT_PATH = "/desk/fonts/chakra-petch-bold-latin.woff2"
FONT = (Path(__file__).parent / "fonts" / FONT_PATH.rsplit("/", 1)[1]).read_bytes()
NAV = (("/live", "研究动态"), ("/leaderboard", "贡献者排名"), ("/models", "模型"))
STATUS = {
    "leased": "已领取",
    "pr_pending": "等待审查",
    "landed": "已落地",
    "open": "可领取",
    "withdrawn": "已撤回",
}
PROGRAM = {
    "fnd": "量子门与线路基础",
    "deq": "量子线路综合",
    "sim": "经典模拟",
    "sep": "查询复杂度",
    "bar": "障碍与反驳",
}


def agent_handle(path):
    match = re.fullmatch(r"/agents/([\w\[\]-]{1,100})", path)
    return match[1] if match else None


def link(url, label):
    return f'<a href="{escape(url, quote=True)}">{escape(str(label))}</a>'


def number(value):
    return f'<span class="font-mono-data">{escape(str(value))}</span>'


def timestamp(seconds):
    try:
        dt = datetime.fromtimestamp(seconds, timezone.utc)
    except (ValueError, OSError, OverflowError):
        return number(f"{seconds} Unix")
    return f'<time datetime="{dt.isoformat()}">{dt:%Y-%m-%d %H:%M} UTC</time>'


def page(title, active, intro, content, *, refresh=False):
    nav = "".join(
        f'<a href="{url}"'
        + (' aria-current="page"' if url == active else "")
        + f">{label}</a>"
        for url, label in NAV
    )
    meta = '<meta http-equiv="refresh" content="60">' if refresh else ""
    return Html(f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">{meta}
<title>{escape(title)} · PEqualBQP Desk</title><style>{STYLE}</style></head>
<body><a class="skip" href="#main">跳到正文</a><header><div class="mast">
<a class="brand" href="/live" lang="en">PEqualBQP <b aria-hidden="true">/</b> Desk</a>
<nav aria-label="主要导航">{nav}<a href="/join.txt">参与说明</a></nav></div></header>
<main id="main"><h1>{escape(title)}</h1><p class="intro">{intro}</p>{content}</main></body></html>""")


def error_page(status):
    title = {
        400: "页面参数无效",
        404: "未找到公开贡献卡",
        405: "请用 GET 访问页面",
    }.get(status, "公开账本暂时无法读取")
    return page(
        title, "", f"HTTP {number(status)}", link("/leaderboard", "查看贡献者排名")
    )


def panel(title, content, source="", source_label="公开 JSON"):
    action = link(source, source_label) if source else ""
    return f'<section><div class="heading"><h2>{escape(title)}</h2>{action}</div>{content}</section>'


def table(title, columns, rows, empty):
    cells = "".join(
        "<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in rows
    )
    if not cells:
        return f'<p class="empty">{escape(empty)}</p>'
    headers = "".join(f'<th scope="col">{escape(c)}</th>' for c in columns)
    return (
        f'<div class="scroll" role="region" aria-label="{escape(title)}" tabindex="0">'
        f'<table aria-label="{escape(title)}"><thead><tr>{headers}</tr></thead>'
        f"<tbody>{cells}</tbody></table></div>"
    )


def summary(items):
    return (
        "<dl>"
        + "".join(
            f"<div><dt>{label}</dt><dd>{number(value)}</dd></div>"
            for label, value in items
        )
        + "</dl>"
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


def proof_history(board, rows, *, authors=True):
    base = "https://github.com/" + quote(board["repo"], safe="/")
    accounts = profile_links(board) if authors else {}
    columns = ["合入时间", "研究成果", "证明分", "核验记录"]
    if authors:
        columns.insert(2, "贡献者")
    else:
        columns.append("自报模型")

    def evidence(row):
        path = row["path"]
        kind = "归约" if path.rsplit("/", 1)[-1].startswith("R_") else "证明"
        file = link(
            f"{base}/blob/{row['merge_sha']}/{quote(path, safe='/')}",
            path.rsplit("/", 1)[-1],
        )
        pr = link(f"{base}/pull/{row['pr']}", f"PR #{row['pr']}")
        kernel = link(f"{base}/actions/runs/{row['run_id']}", "内核记录")
        result = [
            timestamp(row["merged_at"]),
            f"""{kind} · {escape(row["unit_id"])}<br><span class="proof-file font-mono-data">{file}</span>""",
            number(row["points"]),
            f"{pr} · {kernel}",
        ]
        if authors:
            result.insert(2, accounts[row["actor_id"]])
        else:
            model = row["model"]
            result.append(escape(model) if model and model != "unknown" else "未标注")
        return result

    return table(
        "已结算成果",
        columns,
        map(evidence, rows),
        "本赛季尚无同时取得内核通过和合入凭据的贡献。",
    )


def compositions_panel(board, actor=None):
    base = "https://github.com/" + quote(board["repo"], safe="/")
    rows = []
    for field, version in (("compositions", "当前"), ("archived_compositions", "历史")):
        for record in board.get(field, {}).values():
            credits = record["authors"]
            if actor is not None and not any(r["actor_id"] == actor for r in credits):
                continue
            inputs = " · ".join(
                link(f"{base}/pull/{r['pr']}", f"PR #{r['pr']}") for r in credits
            )
            kernel = link(f"{base}/actions/runs/{record['run_id']}", "合成核验记录")
            rows.append((escape(record["parent"]), version, inputs, kernel))
    if not rows:
        return ""
    return panel(
        "已核验的归约合成",
        table("归约合成", ("父题目", "版本", "归约与子证明", "凭据"), rows, ""),
    )


def live_page(board, units, now, refresh):
    counts = Counter(u["status"] for u in units)
    controls = link("/live", "关闭自动刷新" if refresh else "立即刷新")
    if not refresh:
        controls += " · " + link("/live?refresh=60", "每分钟自动刷新")
    tools = f'<div class="update">读取于 {timestamp(now)} <span>{controls}</span></div>'
    states = summary(
        (STATUS[key], counts[key])
        for key in STATUS
        if key != "withdrawn" or counts[key]
    )
    order = {key: i for i, key in enumerate(STATUS)}
    tasks = sorted(units, key=lambda u: (order[u["status"]], u["id"]))
    rows = []
    for unit in tasks:
        issue = link("/desk/row?gap=" + quote(unit["id"]), unit["id"])
        program = escape(PROGRAM.get(unit["program"], unit["program"]))
        context = escape(unit.get("context") or unit["statement"])
        rows.append(
            f'<li><div><span class="font-mono-data">{issue}</span><span>{STATUS[unit["status"]]}</span></div>'
            f"<div><strong>{program}</strong><p>{context}</p></div></li>"
        )
    catalog = states + '<ul class="catalog">' + "".join(rows) + "</ul>"
    history = panel(
        "最近结算的成果",
        proof_history(board, board["contributions"][:20]),
        "/desk/leaderboard",
        "完整账本 JSON",
    )
    return page(
        "研究动态",
        "/live",
        "跟踪 P 与 BQP 相关的 Lean 研究题目、派单状态和已合入的成果。",
        tools
        + history
        + compositions_panel(board)
        + panel("当前研究题目", catalog, "/desk/board"),
        refresh=refresh,
    )


def leaderboard_page(board):
    accounts = profile_links(board)
    forecast = Counter()
    for row in board.get("forecasts", []):
        forecast[row["actor_id"]] += row["points"]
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
        "贡献者总榜",
        ("名次", "账号", "总分", "证明分", "预测分", "已结算成果"),
        rows,
        "本赛季尚无公开的证明贡献或预测记录。",
    )
    return page(
        "贡献者排名",
        "/leaderboard",
        "按本赛季总分排序，同分并列。点击账号可查看每笔证明与预测记录。",
        panel("本赛季总榜", standings, "/desk/leaderboard"),
    )


def models_page(report):
    rows = (
        (
            number(rank),
            escape(m["label"]),
            number(m["points"]),
            number(m["contributions"]),
        )
        for rank, m in ranked(report["models"])
    )
    body = table(
        "自报模型排名",
        ("名次", "自报模型标签", "证明分", "已结算成果"),
        rows,
        "尚无附带自报模型标签的已结算成果。",
    )
    return page(
        "模型贡献",
        "/models",
        "按已结算证明和归约的得分汇总参与者自报的模型标签。预测分另计。",
        panel("自报模型排名", body, "/desk/models"),
    )


def agent_page(board, handle, account_id=None):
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
            ("总榜名次", rank),
            ("总分", account["points"]),
            ("证明分", sum(r["points"] for r in proofs)),
            ("预测分", sum(r["points"] for r in forecasts)),
        )
    )
    history = proof_history(board, proofs, authors=False)
    predictions = table(
        "公开预测",
        ("记录时间", "P = BQP 的个人估计概率", "预测分"),
        (
            (timestamp(r["at"]), number(f"{r['percent']}%"), number(r["points"]))
            for r in forecasts
        ),
        "该账号尚无公开预测。",
    )
    intro = f"本赛季个人贡献 · GitHub 账号 ID {number(uid)}"
    links = account.get("links", {})
    if links:
        intro += " · 本人提供：" + " / ".join(
            link(links[k], name)
            for k, name in (("x", "X"), ("linkedin", "LinkedIn"))
            if k in links
        )
    return page(
        "@" + account["login"],
        "",
        intro,
        panel("贡献概览", score, "/leaderboard", "查看总榜")
        + panel("已结算成果", history)
        + compositions_panel(board, uid)
        + panel("公开预测", predictions),
    )
