"""Draw the profile's images from the GitHub API and refresh the upstream block in README.md.

Writes to the output directory:
- kartik.json: the data the hero card shows, served from the output branch so the card's curl works.
- -dark/-light SVG pairs: hero, metrics, section headers, the upstream log, one card per merged or
  approved pull request, one architecture diagram per system in profile.json, and link pills.

README.md: the block between <!-- OSS:START --> and <!-- OSS:END --> (log plus pull request cards).

Usage: python scripts/update_profile.py [output directory, default "dist"]
"""

import json
import os
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

USER = os.environ.get("PROFILE_USER", "KartikGupta2007")
README = Path(__file__).resolve().parent.parent / "README.md"
CONFIG = json.loads((Path(__file__).resolve().parent / "profile.json").read_text())
RAW = f"https://raw.githubusercontent.com/{USER}/{USER}/output"
# Subdomain registrations for the portfolio, not code contributions.
EXCLUDED_REPOS = {"is-a-dev/register"}
# Leaves out friends' class and team repositories; any public project with this many stars is listed.
MIN_STARS = 10
STATUS_RANK = {"merged": 0, "approved": 1, "open": 2}

MONO = "ui-monospace,SFMono-Regular,'SF Mono',Menlo,Consolas,'Liberation Mono',monospace"
CHAR = 0.61  # advance of one monospace character, per pixel of font size
MOTION = "@media (prefers-reduced-motion:reduce){*{animation:none!important}.pkt{display:none}}"
THEMES = {
    "dark": {"bg": "#0d1117", "panel": "#161b22", "line": "#30363d", "text": "#e6edf3", "muted": "#8b949e",
             "faint": "#6e7681", "accent": "#d2a8ff", "pink": "#ff7eb6", "blue": "#79c0ff", "green": "#3fb950",
             "orange": "#ffa657", "red": "#f85149", "string": "#a5d6ff", "edge": ("#a371f7", "#ff7eb6", "#58a6ff")},
    "light": {"bg": "#ffffff", "panel": "#f6f8fa", "line": "#d0d7de", "text": "#1f2328", "muted": "#59636e",
              "faint": "#818b98", "accent": "#8250df", "pink": "#bf3989", "blue": "#0969da", "green": "#1a7f37",
              "orange": "#953800", "red": "#cf222e", "string": "#0a3069", "edge": ("#8250df", "#bf3989", "#0969da")},
}


# ---------------------------------------------------------------- data

def fetch(token: str) -> dict:
    repos = "".join(
        f'r{i}: repository(owner: {json.dumps(USER)}, name: {json.dumps(system["repo"])}) '
        "{ stargazerCount pushedAt primaryLanguage { name color } }"
        for i, system in enumerate(CONFIG["systems"])
    )
    query = """
    query($login: String!, $q: String!) {
      user(login: $login) {
        repositories(ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC, first: 100) {
          totalCount nodes { stargazerCount }  # shortcut: sums only the first 100 repos, paginate past that
        }
        contributionsCollection {
          contributionCalendar { totalContributions weeks { contributionDays { contributionCount } } }
        }
      }
      search(query: $q, type: ISSUE, first: 100) {
        nodes {
          ... on PullRequest {
            number title url state merged mergedAt createdAt additions deletions reviewDecision
            repository { name nameWithOwner stargazerCount owner { login } }
          }
        }
      }
      REPOS
    }""".replace("REPOS", repos)
    variables = {"login": USER, "q": f"author:{USER} is:pr -user:{USER}"}
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.load(response)
    if data.get("errors"):
        sys.exit(f"GitHub API error: {data['errors']}")
    data = data["data"]
    data["systems"] = [data.pop(f"r{i}") for i in range(len(CONFIG["systems"]))]
    return data


def status_of(pr: dict) -> str | None:
    if pr["merged"]:
        return "merged"
    if pr["state"] != "OPEN":
        return None
    return "approved" if pr["reviewDecision"] == "APPROVED" else "open"


def upstream(prs: list[dict]) -> list[dict]:
    """Pull requests to other people's projects, best first: merged, approved, in review; more stars first."""
    rows = []
    for pr in prs:
        status, repo = status_of(pr), pr["repository"]
        if status is None or repo["nameWithOwner"] in EXCLUDED_REPOS or repo["stargazerCount"] < MIN_STARS:
            continue
        rows.append({**pr, "status": status})
    rows.sort(key=lambda pr: (STATUS_RANK[pr["status"]], -pr["repository"]["stargazerCount"], pr["createdAt"]))
    return rows


def status_counts(prs: list[dict]) -> dict:
    return {key: sum(pr["status"] == key for pr in prs) for key in STATUS_RANK}


def about(data: dict, prs: list[dict], packages: list[dict], now: datetime) -> dict:
    counts = status_counts(prs)
    me = CONFIG["about"]
    newest = max(prs, key=lambda pr: pr["createdAt"], default=None)
    info = {key: me[key] for key in ("name", "role", "focus", "based_in")}
    info["upstream_prs"] = {"total": len(prs), "merged": counts["merged"], "approved": counts["approved"],
                            "in_review": counts["open"]}
    info["orgs"] = list(dict.fromkeys(pr["repository"]["owner"]["login"] for pr in prs))
    if newest:
        info["latest_pr"] = f"{newest['repository']['nameWithOwner']}#{newest['number']}"
    if packages:
        info["npm_downloads"] = {pkg["name"]: pkg["total"] for pkg in packages}
    info.update({key: value for key, value in me.items() if key not in info})
    info["public_repos"] = data["user"]["repositories"]["totalCount"]
    info["updated_at"] = now.strftime("%Y-%m-%dT%H:%MZ")
    return info


def get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as response:
        return json.load(response)


def npm(package: str, today: date) -> dict:
    """Version, description and daily downloads since the first publish (npm's counts lag a day)."""
    meta = get_json(f"https://registry.npmjs.org/{package}")
    start, end = date.fromisoformat(meta["time"]["created"][:10]), today - timedelta(days=1)
    daily: list[tuple[str, int]] = []
    while start <= end:  # the range API serves at most 18 months per call
        stop = min(start + timedelta(days=500), end)
        rows = get_json(f"https://api.npmjs.org/downloads/range/{start}:{stop}/{package}")["downloads"]
        daily += [(row["day"], row["downloads"]) for row in rows]
        start = stop + timedelta(days=1)
    return {"name": package, "version": meta["dist-tags"]["latest"], "description": meta.get("description", ""),
            "created": meta["time"]["created"][:10], "daily": daily, "total": sum(n for _, n in daily),
            "last_week": sum(n for _, n in daily[-7:])}


# ---------------------------------------------------------------- svg helpers

def esc(value) -> str:
    return escape(str(value), quote=True)


def fit(value: str, chars: int) -> str:
    return value if len(value) <= chars else value[: max(chars - 1, 1)].rstrip() + "…"


def wrap(value: str, chars: int, lines: int) -> list[str]:
    out, line = [], ""
    for word in value.split():
        if line and len(line) + 1 + len(word) > chars:
            out.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    out.append(line)
    if len(out) > lines:
        out = out[:lines]
        out[-1] = fit(out[-1] + "…", chars)
    return out


def width_of(value: str, size: float) -> float:
    return len(value) * size * CHAR


def text(x, y, value, size=12, fill="#000", anchor="start", weight=None) -> str:
    bold = f' font-weight="{weight}"' if weight else ""
    end = "" if anchor == "start" else f' text-anchor="{anchor}"'
    return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}"{end}{bold}>{esc(value)}</text>'


def svg(width: int, height: int, label: str, body: str, style: str = "") -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="{esc(label)}" font-family="{MONO}"><title>{esc(label)}</title>'
        f"<style>{style}{MOTION}</style>{body}</svg>"
    )


def frame(width: int, height: int, t: dict, gradient: bool = False) -> str:
    if not gradient:
        return f'<rect x=".5" y=".5" width="{width - 1}" height="{height - 1}" rx="12" fill="{t["bg"]}" stroke="{t["line"]}"/>'
    a, b, c = t["edge"]
    return (
        f'<defs><linearGradient id="edge" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{a}"/>'
        f'<stop offset=".5" stop-color="{b}"/><stop offset="1" stop-color="{c}"/></linearGradient></defs>'
        f'<rect x=".5" y=".5" width="{width - 1}" height="{height - 1}" rx="12" fill="{t["bg"]}" stroke="url(#edge)"/>'
    )


def parse(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def ago(iso: str, now: datetime) -> str:
    days = (now - parse(iso)).days
    if days < 1:
        return "today"
    if days < 14:
        return f"{days}d ago"
    if days < 60:
        return f"{days // 7}w ago"
    return f"{days // 30}mo ago"


def short_count(n: int) -> str:
    return f"{n / 1000:.1f}k".replace(".0k", "k") if n >= 1000 else str(n)


# ---------------------------------------------------------------- hero: the profile as an API response

def json_lines(value, limit: int) -> list[list[tuple[str, str]]]:
    """Pretty-print JSON as lines of (text, kind) tokens; short lists and objects stay on one line."""
    lines: list[list[tuple[str, str]]] = []

    def scalar(v) -> list[tuple[str, str]]:
        kind = "num" if isinstance(v, (int, float)) and not isinstance(v, bool) else "str"
        return [(json.dumps(v, ensure_ascii=False), kind)]

    def inline(v) -> list[tuple[str, str]] | None:
        if any(isinstance(x, (list, dict)) for x in (v.values() if isinstance(v, dict) else v)):
            return None
        if isinstance(v, list):
            tokens = [("[", "p")]
            for i, x in enumerate(v):
                tokens += ([(", ", "p")] if i else []) + scalar(x)
            return tokens + [("]", "p")]
        tokens = [("{ ", "p")]
        for i, (k, x) in enumerate(v.items()):
            tokens += ([(", ", "p")] if i else []) + [(json.dumps(k), "key"), (": ", "p")] + scalar(x)
        return tokens + [(" }", "p")]

    def emit(v, depth: int, prefix: list, comma: bool) -> None:
        pad, tail = [("  " * depth, "p")], [(",", "p")] if comma else []
        tokens = inline(v) if isinstance(v, (list, dict)) else scalar(v)
        if tokens is not None and sum(len(s) for s, _ in pad + prefix + tokens + tail) <= limit:
            lines.append(pad + prefix + tokens + tail)
            return
        opener, closer = ("{", "}") if isinstance(v, dict) else ("[", "]")
        lines.append(pad + prefix + [(opener, "p")])
        if isinstance(v, list) and tokens is not None:  # a long list of scalars: fill each line
            line = [("  " * (depth + 1), "p")]
            for i, x in enumerate(v):
                item = scalar(x) + ([(",", "p")] if i < len(v) - 1 else [])
                if len(line) > 1 and sum(len(s) for s, _ in line + item) + 1 > limit:
                    lines.append(line)
                    line = [("  " * (depth + 1), "p")]
                line += ([(" ", "p")] if len(line) > 1 else []) + item
            lines.append(line)
            lines.append(pad + [(closer, "p")] + tail)
            return
        items = list(v.items()) if isinstance(v, dict) else [(None, x) for x in v]
        for i, (k, x) in enumerate(items):
            key = [(json.dumps(k), "key"), (": ", "p")] if k is not None else []
            emit(x, depth + 1, key, i < len(items) - 1)
        lines.append(pad + [(closer, "p")] + tail)

    emit(value, 0, [], False)
    return lines


def hero_svg(info: dict, t: dict) -> str:
    size, lh, width, top = 12.5, 19, 860, 78
    lines = json_lines(info, int((width - 56) / (size * CHAR)))
    assert json.loads("".join(s for line in lines for s, _ in line)) == info, "hero JSON does not round-trip"
    height = top + len(lines) * lh + 40
    colours = {"p": t["muted"], "key": t["accent"], "str": t["string"], "num": t["orange"]}
    body = [
        frame(width, height, t, gradient=True),
        text(28, 30, "kartik@backend: ~", 12, t["faint"]),
        text(width - 28, 30, "rebuilt daily by a GitHub Action", 12, t["faint"], "end"),
        f'<line x1="14" x2="{width - 14}" y1="44" y2="44" stroke="{t["line"]}"/>',
        f'<text x="28" y="66" font-size="{size}" fill="{t["pink"]}">$ <tspan fill="{t["text"]}">'
        f"{esc(f'curl -s {RAW}/kartik.json | jq')}</tspan></text>",
    ]
    for i, line in enumerate(lines):
        spans = "".join(f'<tspan fill="{colours[kind]}">{esc(s)}</tspan>' for s, kind in line)
        body.append(f'<text class="l" style="animation-delay:{0.25 + i * 0.05:.2f}s" x="28" y="{top + 12 + i * lh}" '
                    f'font-size="{size}" xml:space="preserve">{spans}</text>')
    body.append(f'<text x="28" y="{top + 16 + len(lines) * lh}" font-size="{size}" fill="{t["pink"]}">$ '
                f'<tspan class="cursor" fill="{t["text"]}">▍</tspan></text>')
    style = (".l{animation:in .3s ease-out both}@keyframes in{from{opacity:0}}"
             ".cursor{animation:blink 1.1s steps(1) infinite}@keyframes blink{50%{opacity:0}}")
    prs = info["upstream_prs"]
    label = (f"{info['name']}, {info['role']}: {', '.join(info['focus'])}. "
             f"{prs['total']} upstream pull requests, {prs['merged']} merged, {prs['approved']} approved.")
    return svg(width, height, label, "".join(body), style)


# ---------------------------------------------------------------- metrics strip

def metrics_svg(calendar: dict, prs: list[dict], own_stars: int, t: dict) -> str:
    width, height, gap = 860, 112, 16
    weeks = [sum(d["contributionCount"] for d in week["contributionDays"]) for week in calendar["weeks"]]
    total, counts = calendar["totalContributions"], status_counts(prs)
    colour = {"merged": t["accent"], "approved": t["green"], "open": t["blue"]}
    names = {"merged": "merged", "approved": "approved", "open": "in review"}
    merged = {pr["repository"]["nameWithOwner"]: pr["repository"]["stargazerCount"] for pr in prs
              if pr["status"] == "merged"}
    stars = ("stars · merged repos", f"★ {short_count(sum(merged.values()))}",
             f"{len(merged)} repos · my own ★ {own_stars}")
    panels = [("contributions · 52 weeks", f"{total:,}", None), ("upstream pull requests", str(len(prs)), None), stars]
    panels += [(m["label"], m["value"], m["note"]) for m in CONFIG["metrics"]]
    panel_w = (width - (len(panels) - 1) * gap) / len(panels)
    body = []
    for i, (label, value, note) in enumerate(panels):
        x = i * (panel_w + gap)
        inner = panel_w - 28
        body.append(f'<rect x="{x + .5:.1f}" y=".5" width="{panel_w - 1:.1f}" height="{height - 1}" rx="10" '
                    f'fill="{t["bg"]}" stroke="{t["line"]}"/>' + text(x + 14, 22, label.upper(), 9, t["muted"])
                    + text(x + 14, 58, value, 24, t["text"], weight=700))
        if note:
            for j, line in enumerate(wrap(note, int(inner / (10 * CHAR)), 2)):
                body.append(text(x + 14, 84 + j * 14, line, 10, t["muted"]))
        elif i == 0:  # weekly contributions
            peak, n = max(weeks, default=0) or 1, max(len(weeks) - 1, 1)
            points = " ".join(f"{x + 14 + j * inner / n:.1f},{98 - w / peak * 26:.1f}" for j, w in enumerate(weeks))
            body.append(f'<polyline points="{points}" fill="none" stroke="{t["accent"]}" stroke-width="1.6" '
                        'stroke-linejoin="round" stroke-linecap="round"/>')
        else:  # pull request states
            bar_x = x + 14
            for key in STATUS_RANK:
                share = counts[key] / (len(prs) or 1) * inner
                if share:
                    body.append(f'<rect x="{bar_x:.1f}" y="70" width="{share:.1f}" height="6" fill="{colour[key]}"/>')
                bar_x += share
            legend = " · ".join(f"{counts[key]} {names[key]}" for key in STATUS_RANK if counts[key]) or "none yet"
            for j, line in enumerate(wrap(legend, int(inner / (10 * CHAR)), 2)):
                body.append(text(x + 14, 94 + j * 13, line, 10, t["muted"]))
    label = (f"{total:,} contributions in 52 weeks; {len(prs)} upstream pull requests; {stars[0]}: {stars[1]}, "
             f"{stars[2]}; ") + "; ".join(
        f"{m['label']}: {m['value']}, {m['note']}" for m in CONFIG["metrics"])
    return svg(width, height, label, "".join(body))


# ---------------------------------------------------------------- section headers

def header_svg(title: str, caption: str, t: dict) -> str:
    width, height = 860, 46
    x = 16 + width_of(title, 17) + 14
    end = x + width_of(caption, 11.5) + 12
    body = (f'<rect x="0" y="12" width="4" height="22" rx="2" fill="{t["accent"]}"/>'
            + text(16, 29, title, 17, t["text"], weight=700) + text(x, 29, caption, 11.5, t["muted"])
            + f'<line x1="{end:.1f}" x2="{width}" y1="24" y2="24" stroke="{t["line"]}"/>')
    return svg(width, height, f"{title}: {caption}", body)


# ---------------------------------------------------------------- upstream: pull requests as a partitioned log

def log_svg(prs: list[dict], t: dict) -> str:
    width, row_h, top, label_w, box_w, box_gap, max_boxes = 860, 48, 76, 150, 92, 8, 6
    partitions: dict[str, list[dict]] = {}
    for pr in sorted(prs, key=lambda pr: -pr["repository"]["stargazerCount"]):
        partitions.setdefault(pr["repository"]["owner"]["login"], []).append(pr)
    height = top + max(len(partitions), 1) * row_h + 40
    counts = status_counts(prs)
    fill = {"merged": t["accent"], "approved": t["green"], "open": "none"}
    stroke = {"merged": t["accent"], "approved": t["green"], "open": t["blue"]}
    ink = {"merged": t["bg"], "approved": t["bg"], "open": t["blue"]}
    summary = (f"{len(partitions)} partitions (orgs) · {len(prs)} records (pull requests) · "
               f"committed {counts['merged']} · acked {counts['approved']} · lag {counts['open']}")
    body = [
        frame(width, height, t),
        f'<text x="24" y="32" font-size="13" fill="{t["pink"]}">$ <tspan fill="{t["text"]}">'
        "kafka-console-consumer --topic upstream-prs --from-beginning</tspan></text>",
        text(24, 55, summary, 11, t["muted"]),
    ]
    for row, (org, records) in enumerate(partitions.items()):
        y = top + row * row_h
        records = sorted(records, key=lambda pr: pr["createdAt"])  # offsets in the order they were opened
        older = len(records) - max_boxes + 1 if len(records) > max_boxes else 0
        lag = sum(pr["status"] == "open" for pr in records)
        records = records[older:]
        body.append(text(24, y + 21, f"p{row}", 11, t["faint"]) + text(52, y + 21, fit(org, 13), 12, t["text"], weight=700)
                    + f'<line x1="{label_w}" x2="{width - 90}" y1="{y + 17}" y2="{y + 17}" stroke="{t["line"]}" '
                    'stroke-dasharray="2 4"/>')
        x = label_w
        if older:
            body.append(f'<rect x="{x}" y="{y}" width="{box_w}" height="34" rx="6" fill="{t["panel"]}" stroke="{t["line"]}"/>'
                        + text(x + box_w / 2, y + 21, f"+{older} older", 10.5, t["muted"], "middle"))
            x += box_w + box_gap
        for pr in records:
            status = pr["status"]
            pending = ' class="pending"' if status == "open" else ""
            body.append(f'<g{pending}><rect x="{x}" y="{y}" width="{box_w}" '
                        f'height="34" rx="6" fill="{fill[status]}" stroke="{stroke[status]}"/>'
                        + text(x + box_w / 2, y + 15, f"#{pr['number']}", 11.5, ink[status], "middle", 700)
                        + text(x + box_w / 2, y + 28, fit(pr["repository"]["name"], 13), 9.5, ink[status], "middle") + "</g>")
            x += box_w + box_gap
        body.append(text(width - 24, y + 21, f"lag {lag}", 11, t["blue"] if lag else t["faint"], "end"))
    legend_y, x = height - 18, 24
    for status, label in (("merged", "committed = merged"), ("approved", "acked = approved"),
                          ("open", "lag = waiting for review")):
        body.append(f'<rect x="{x}" y="{legend_y - 10}" width="12" height="12" rx="3" fill="{fill[status]}" '
                    f'stroke="{stroke[status]}"/>' + text(x + 18, legend_y, label, 10.5, t["muted"]))
        x += 34 + width_of(label, 10.5)
    style = ".pending rect{animation:pulse 2.4s ease-in-out infinite}@keyframes pulse{50%{stroke-opacity:.3}}"
    label = (f"Upstream pull requests drawn as a log with one partition per organisation: {len(prs)} pull requests, "
             f"{counts['merged']} merged, {counts['approved']} approved, {counts['open']} in review.")
    return svg(width, height, label, "".join(body), style)


def pr_card_svg(pr: dict, t: dict) -> str:
    width, height = 420, 116
    status, repo = pr["status"], pr["repository"]
    colour = t["accent"] if status == "merged" else t["green"]
    when = (f"merged {parse(pr['mergedAt']):%-d %b %Y}" if status == "merged"
            else f"opened {parse(pr['createdAt']):%-d %b %Y}")
    pill_w = width_of(status, 10.5) + 18
    body = [
        frame(width, height, t),
        f'<rect x="18" y="16" width="{pill_w:.1f}" height="19" rx="9.5" fill="{colour}"/>',
        text(18 + pill_w / 2, 29.5, status, 10.5, t["bg"], "middle", 700),
        text(18 + pill_w + 10, 30, fit(repo["nameWithOwner"], 30), 11.5, t["muted"]),
        text(width - 18, 30, f"★ {short_count(repo['stargazerCount'])}", 11.5, t["orange"], "end"),
    ]
    for i, line in enumerate(wrap(pr["title"], int((width - 36) / (13 * CHAR)), 2)):
        body.append(text(18, 58 + i * 18, line, 13, t["text"], weight=700))
    body.append(f'<text x="18" y="{height - 16}" font-size="11"><tspan fill="{t["green"]}">+{pr["additions"]}</tspan> '
                f'<tspan fill="{t["red"]}">−{pr["deletions"]}</tspan><tspan fill="{t["muted"]}">  #{pr["number"]} · '
                f"{esc(when)}</tspan></text>")
    return svg(width, height, f"{status}: {repo['nameWithOwner']}#{pr['number']} {pr['title']}", "".join(body))


# ---------------------------------------------------------------- shipped: npm packages

def package_svg(pkg: dict, command: str, t: dict) -> str:
    width, height, bars_top, bars_h = 860, 196, 112, 38
    body = [
        frame(width, height, t),
        '<rect x="24" y="20" width="38" height="20" rx="4" fill="#cb3837"/>',
        text(43, 34.5, "npm", 11, "#ffffff", "middle", 700),
        text(74, 36, pkg["name"], 18, t["text"], weight=700),
        text(74 + width_of(pkg["name"], 18) + 10, 36, f"v{pkg['version']}", 12, t["muted"]),
        text(width - 24, 46, f"{pkg['total']:,}", 30, t["text"], "end", 700),
        text(width - 24, 66, "npm downloads, all time", 11, t["muted"], "end"),
        text(width - 24, 84, f"{pkg['last_week']:,} in the last 7 days", 11, t["green"] if pkg["last_week"] else t["faint"], "end"),
    ]
    for i, line in enumerate(wrap(pkg["description"], int(560 / (11.5 * CHAR)), 3)):
        body.append(text(24, 62 + i * 16, line, 11.5, t["muted"]))
    window = 30  # the last 30 days, empty before the first publish
    days = ([("", None)] * window + pkg["daily"])[-window:]
    peak, slot = max((n for _, n in days if n), default=0) or 1, (width - 48) / window
    for i, (day, n) in enumerate(days):
        x = 24 + i * slot
        if n is None:
            body.append(f'<rect x="{x + 1:.1f}" y="{bars_top + bars_h - 1}" width="{slot - 2:.1f}" height="1" fill="{t["line"]}"/>')
            continue
        h = max(2, n / peak * bars_h)
        body.append(f'<rect x="{x + 1:.1f}" y="{bars_top + bars_h - h:.1f}" width="{slot - 2:.1f}" height="{h:.1f}" rx="2" '
                    f'fill="{t["accent"]}"><title>{n:,} on {day}</title></rect>')
    body.append(f'<text x="24" y="{height - 18}" font-size="12.5" fill="{t["pink"]}">$ <tspan fill="{t["text"]}">'
                f"{esc(command)}</tspan></text>")
    body.append(text(width - 24, height - 18, f"daily downloads, last 30 days · published {pkg['created']}", 10.5,
                     t["muted"], "end"))
    label = f"{pkg['name']} on npm: {pkg['total']:,} downloads, {pkg['last_week']:,} in the last 7 days. {pkg['description']}"
    return svg(width, height, label, "".join(body))


# ---------------------------------------------------------------- systems: architecture diagrams

NODE_H = 46


def node_svg(node: dict, t: dict) -> str:
    x, y, w, h, kind = node["x"], node["y"], node["w"], NODE_H, node["kind"]
    colour = {"client": t["blue"], "service": t["accent"], "store": t["orange"], "external": t["muted"],
              "job": t["green"]}[kind]
    if kind == "store":  # a cylinder
        r = 6
        shape = (f'<path d="M{x},{y + r} a{w / 2},{r} 0 0 0 {w},0 v{h - 2 * r} a{w / 2},{r} 0 0 1 -{w},0 z" '
                 f'fill="{t["panel"]}" stroke="{colour}"/>'
                 f'<ellipse cx="{x + w / 2}" cy="{y + r}" rx="{w / 2}" ry="{r}" fill="{t["panel"]}" stroke="{colour}"/>')
        label_y = y + 27
    else:
        dash = {"external": ' stroke-dasharray="5 4"', "job": ' stroke-dasharray="2 3"'}.get(kind, "")
        shape = f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{t["panel"]}" stroke="{colour}"{dash}/>'
        label_y = y + 20
    return (shape + text(x + w / 2, label_y, fit(node["label"], int((w - 12) / (12 * CHAR))), 12, t["text"], "middle", 700)
            + text(x + w / 2, label_y + 15, fit(node["sub"], int((w - 10) / (10 * CHAR))), 10, t["muted"], "middle"))


def edge_path(a: dict, b: dict) -> tuple[str, float, float]:
    """A curve from a's border to b's border, and where its label goes (above the higher node's top)."""
    ax, ay = a["x"] + a["w"] / 2, a["y"] + NODE_H / 2
    bx, by = b["x"] + b["w"] / 2, b["y"] + NODE_H / 2
    if abs(bx - ax) >= abs(by - ay):
        sx, ex = (a["x"] + a["w"], b["x"]) if bx > ax else (a["x"], b["x"] + b["w"])
        mid = (sx + ex) / 2
        return f"M{sx:.1f},{ay:.1f} C{mid:.1f},{ay:.1f} {mid:.1f},{by:.1f} {ex:.1f},{by:.1f}", mid, min(a["y"], b["y"]) - 5
    sy, ey = (a["y"] + NODE_H, b["y"]) if by > ay else (a["y"], b["y"] + NODE_H)
    mid = (sy + ey) / 2
    return f"M{ax:.1f},{sy:.1f} C{ax:.1f},{mid:.1f} {bx:.1f},{mid:.1f} {bx:.1f},{ey:.1f}", (ax + bx) / 2, mid


def system_svg(system: dict, repo: dict, now: datetime, t: dict) -> str:
    width, height = 860, system["height"]
    nodes = {node["id"]: node for node in system["nodes"]}
    title = system.get("title", system["repo"])
    language = repo["primaryLanguage"] or {"name": "-", "color": None}
    stars = f" · ★ {repo['stargazerCount']}" if repo["stargazerCount"] else ""
    meta = f"{language['name']}{stars} · pushed {ago(repo['pushedAt'], now)}"
    body = [
        frame(width, height, t),
        '<defs><marker id="arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" '
        f'orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="{t["faint"]}"/></marker></defs>',
        text(24, 32, title, 15, t["text"], weight=700),
        text(24 + width_of(title, 15) + 12, 32, system["tag"], 11.5, t["muted"]),
        f'<circle cx="{width - 24 - width_of(meta, 11) - 10:.1f}" cy="28" r="5" fill="{language["color"] or t["muted"]}"/>',
        text(width - 24, 32, meta, 11, t["muted"], "end"),
    ]
    labels = []
    for i, edge in enumerate(system["edges"]):
        path, mx, my = edge_path(nodes[edge["from"]], nodes[edge["to"]])
        dash = ' stroke-dasharray="5 4" class="flow"' if edge.get("dashed") else ""
        body.append(f'<path d="{path}" fill="none" stroke="{t["faint"]}" stroke-width="1.3" marker-end="url(#arrow)"{dash}/>')
        if edge.get("flow"):
            body.append(f'<circle class="pkt" r="3.2" fill="{t["pink"]}"><animateMotion dur="2.4s" '
                        f'begin="-{i * 0.45:.2f}s" repeatCount="indefinite" path="{path}"/></circle>')
        if edge.get("label"):
            w = width_of(edge["label"], 10) + 12
            labels.append(f'<rect x="{mx - w / 2:.1f}" y="{my - 17:.1f}" width="{w:.1f}" height="16" rx="4" '
                          f'fill="{t["bg"]}" stroke="{t["line"]}"/>' + text(mx, my - 5.5, edge["label"], 10, t["text"], "middle"))
    body += [node_svg(node, t) for node in system["nodes"]] + labels
    fact_y, fact_w = height - 74, (width - 48 - 2 * 12) / 3
    for i, fact in enumerate(system["facts"]):
        x = 24 + i * (fact_w + 12)
        body.append(f'<rect x="{x:.1f}" y="{fact_y}" width="{fact_w:.1f}" height="58" rx="8" fill="{t["panel"]}" '
                    f'stroke="{t["line"]}"/>' + text(x + 12, fact_y + 19, "▸", 11, t["pink"]))
        for j, line in enumerate(wrap(fact, int((fact_w - 34) / (10.5 * CHAR)), 3)):
            body.append(text(x + 26, fact_y + 19 + j * 15, line, 10.5, t["text"]))
    style = ".flow{animation:dash 1.2s linear infinite}@keyframes dash{to{stroke-dashoffset:-18}}"
    return svg(width, height, f"Architecture of {title}: " + "; ".join(system["facts"]), "".join(body), style)


# ---------------------------------------------------------------- system design concepts

def concepts_svg(t: dict) -> str:
    concepts = CONFIG["concepts"]
    width, top, gap, line_h, cols = 860, 70, 12, 17, 3
    box_w = (width - 48 - (cols - 1) * gap) / cols
    groups = concepts["groups"]
    rows = [groups[i:i + cols] for i in range(0, len(groups), cols)]
    row_h = [34 + max(len(g["items"]) for g in row) * line_h + 8 for row in rows]
    height = top + sum(row_h) + gap * (len(rows) - 1) + 40
    body = [
        frame(width, height, t),
        f'<text x="24" y="32" font-size="13" fill="{t["pink"]}">$ <tspan fill="{t["text"]}">tree ~/system-design</tspan></text>',
        text(24, 54, "concepts I studied; the tag says where I used one", 11, t["muted"]),
    ]
    y = top
    for row, h in zip(rows, row_h):
        for col, group in enumerate(row):
            x = 24 + col * (box_w + gap)
            body.append(f'<rect x="{x:.1f}" y="{y}" width="{box_w:.1f}" height="{h}" rx="8" fill="{t["panel"]}" '
                        f'stroke="{t["line"]}"/>' + text(x + 14, y + 22, group["title"], 12, t["accent"], weight=700))
            for i, item in enumerate(group["items"]):
                iy = y + 42 + i * line_h
                used = item[1] if len(item) > 1 else ""
                room = int((box_w - 40 - width_of(used, 9.5)) / (10.5 * CHAR))
                body.append(text(x + 14, iy, "·", 10.5, t["faint"]) + text(x + 26, iy, fit(item[0], room), 10.5,
                                                                          t["text"] if used else t["muted"]))
                if used:
                    body.append(text(x + box_w - 12, iy, used, 9.5, t["pink"], "end"))
        y += h + gap
    used = sum(len(item) > 1 for g in groups for item in g["items"])
    total = sum(len(g["items"]) for g in groups)
    body.append(text(24, height - 16, f"{total} concepts · {used} used in my projects or upstream work", 10.5, t["muted"]))
    label = "System design concepts: " + "; ".join(
        f"{g['title']}: " + ", ".join(item[0] + (f" (used in {item[1]})" if len(item) > 1 else "") for item in g["items"])
        for g in groups)
    return svg(width, height, label, "".join(body))


# ---------------------------------------------------------------- links

def link_svg(link: dict, t: dict) -> str:
    height, width = 36, int(width_of(link["label"], 12) + 48)
    icon = {"mail": "@", "linkedin": "in", "x": "x"}.get(link["id"], "↗")
    body = (f'<rect x=".5" y=".5" width="{width - 1}" height="{height - 1}" rx="18" fill="{t["bg"]}" stroke="{t["line"]}"/>'
            + text(21, 23, icon, 12, t["accent"], "middle", 700) + text(36, 23, link["label"], 12, t["text"]))
    return svg(width, height, link["label"], body)


# ---------------------------------------------------------------- README block

def picture(name: str, alt: str, width: str = "100%") -> str:
    return (f'<picture><source media="(prefers-color-scheme: dark)" srcset="{RAW}/{name}-dark.svg">'
            f'<img alt="{esc(alt)}" src="{RAW}/{name}-light.svg" width="{width}"></picture>')


def pr_name(pr: dict) -> str:
    return f"pr-{pr['repository']['nameWithOwner'].replace('/', '-')}-{pr['number']}"


def oss_block(prs: list[dict]) -> str:
    search = f"https://github.com/search?q=is%3Apr+author%3A{USER}+-user%3A{USER}&type=pullrequests"
    counts = status_counts(prs)
    alt = (f"{len(prs)} upstream pull requests: {counts['merged']} merged, {counts['approved']} approved, "
           f"{counts['open']} in review")
    lines = [f'<a href="{search}">{picture("upstream-log", alt)}</a>']
    cards = [pr for pr in prs if pr["status"] != "open"][:4]
    if cards:
        lines += ["", "<p>"]
        lines += [f'<a href="{pr["url"]}">' + picture(
            pr_name(pr), f"{pr['status']}: {pr['repository']['nameWithOwner']}#{pr['number']} {pr['title']}", "49%")
            + "</a>" for pr in cards]
        lines.append("</p>")
    return "\n".join(lines)


def update_readme(block: str) -> bool:
    readme = README.read_text()
    updated, replaced = re.subn(r"(<!-- OSS:START -->\n).*?(<!-- OSS:END -->)",
                                lambda m: m.group(1) + block + "\n" + m.group(2), readme, flags=re.DOTALL)
    if replaced != 1:
        sys.exit("README.md needs exactly one <!-- OSS:START --> / <!-- OSS:END --> pair")
    if updated != readme:
        README.write_text(updated)
    return updated != readme


# ---------------------------------------------------------------- main

HEADERS = {
    "upstream": ("upstream", "pull requests to other projects, read as a partitioned log"),
    "shipped": ("shipped", "packages on npm, downloads refreshed daily"),
    "systems": ("systems", "architecture of my projects, from their design docs"),
    "design": ("system design", "what I studied, and where I used it"),
    "reach": ("reach me", "open to backend and SDE internships"),
}


def main() -> None:
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        sys.exit("GITHUB_TOKEN is not set")
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "dist")
    out.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)

    data = fetch(token)
    prs = upstream(data["search"]["nodes"])
    calendar = data["user"]["contributionsCollection"]["contributionCalendar"]
    packages = [npm(pkg["name"], now.date()) for pkg in CONFIG["packages"]]
    info = about(data, prs, packages, now)
    own_stars = sum(repo["stargazerCount"] for repo in data["user"]["repositories"]["nodes"])
    (out / "kartik.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n")
    for name, t in THEMES.items():
        images = {
            "hero": hero_svg(info, t),
            "metrics": metrics_svg(calendar, prs, own_stars, t),
            "upstream-log": log_svg(prs, t),
            **{f"h-{key}": header_svg(title, caption, t) for key, (title, caption) in HEADERS.items()},
            **{pr_name(pr): pr_card_svg(pr, t) for pr in prs if pr["status"] != "open"},
            **{f"sys-{s['repo']}": system_svg(s, repo, now, t) for s, repo in zip(CONFIG["systems"], data["systems"])},
            **{f"link-{link['id']}": link_svg(link, t) for link in CONFIG["links"]},
            "concepts": concepts_svg(t),
            **{f"pkg-{pkg['name']}": package_svg(pkg, cfg["command"], t) for pkg, cfg in zip(packages, CONFIG["packages"])},
        }
        for image, content in images.items():
            (out / f"{image}-{name}.svg").write_text(content)
    print("README.md updated" if update_readme(oss_block(prs)) else "README.md unchanged")


if __name__ == "__main__":
    main()
