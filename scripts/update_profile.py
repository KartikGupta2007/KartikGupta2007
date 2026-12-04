"""Refresh the self-updating parts of the profile from the GitHub API.

- README.md: the open-source table between <!-- OSS:START --> and <!-- OSS:END -->. Pull requests to other
  people's repositories, merged first, then approved, then in review; within each, more stars first.
- <out>/stats-dark.svg and <out>/stats-light.svg: a terminal-style card with contribution totals, the pull request
  counts from the same query, original repositories, a monthly bar chart and a language bar.

Usage: python scripts/update_profile.py [output directory for the SVGs, default "dist"]
"""

import json
import os
import re
import sys
import urllib.request
from datetime import date, timedelta
from html import escape
from pathlib import Path

USER = os.environ.get("PROFILE_USER", "KartikGupta2007")
README = Path(__file__).resolve().parent.parent / "README.md"
# Subdomain registrations for the portfolio, not code contributions.
EXCLUDED_REPOS = {"is-a-dev/register"}
# Leaves out friends' class and team repositories; any public project with this many stars is listed.
MIN_STARS = 10

QUERY = """
query($login: String!, $q: String!) {
  user(login: $login) {
    repositories(first: 100, ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC) {
      totalCount
      nodes { languages(first: 10) { edges { size node { name color } } } }
    }
    contributionsCollection {
      contributionCalendar { totalContributions weeks { contributionDays { date contributionCount } } }
    }
  }
  search(query: $q, type: ISSUE, first: 100) {
    nodes {
      ... on PullRequest {
        title
        url
        state
        merged
        reviewDecision
        repository { nameWithOwner url stargazerCount owner { login } }
      }
    }
  }
}
"""

STATUS = {  # rank, label, badge colour
    "merged": (0, "merged", "8957e5"),
    "approved": (1, "approved", "2ea043"),
    "open": (2, "in review", "0969da"),
}

THEMES = {
    "dark": {"bg": "#0d1117", "panel": "#161b22", "line": "#30363d", "text": "#e6edf3", "muted": "#8b949e",
             "accent": "#d2a8ff", "prompt": "#ff79c6", "bar": ("#a371f7", "#ff79c6")},
    "light": {"bg": "#ffffff", "panel": "#f6f8fa", "line": "#d0d7de", "text": "#1f2328", "muted": "#59636e",
              "accent": "#8250df", "prompt": "#bf3989", "bar": ("#8957e5", "#d946ef")},
}


def fetch(token: str) -> dict:
    variables = {"login": USER, "q": f"author:{USER} is:pr -user:{USER}"}
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": QUERY, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.load(response)
    if data.get("errors"):
        sys.exit(f"GitHub API error: {data['errors']}")
    return data["data"]


def status_of(pr: dict) -> str | None:
    if pr["merged"]:
        return "merged"
    if pr["state"] != "OPEN":
        return None
    return "approved" if pr["reviewDecision"] == "APPROVED" else "open"


def upstream_rows(prs: list[dict]) -> list[tuple[str, dict]]:
    rows = []
    for pr in prs:
        status, repo = status_of(pr), pr["repository"]
        if status is None or repo["nameWithOwner"] in EXCLUDED_REPOS or repo["stargazerCount"] < MIN_STARS:
            continue
        rows.append((STATUS[status][0], -repo["stargazerCount"], status, pr))
    rows.sort(key=lambda row: row[:2])
    return [(status, pr) for _, _, status, pr in rows]


def short_count(n: int) -> str:
    return f"{n / 1000:.1f}k".replace(".0k", "k") if n >= 1000 else str(n)


def render_table(rows: list[tuple[str, dict]]) -> str:
    if not rows:
        return "_No pull requests yet._"
    counts = {key: sum(1 for status, _ in rows if status == key) for key in STATUS}
    orgs = len({pr["repository"]["owner"]["login"] for _, pr in rows})
    summary = " · ".join(f"<b>{counts[key]}</b> {STATUS[key][1]}" for key in STATUS if counts[key])
    lines = [
        f"<p align=\"center\"><b>{len(rows)} pull requests</b> to <b>{orgs} organisations</b> · {summary}</p>",
        "",
        "| Project | Pull request | Status |",
        "|---|---|:---:|",
    ]
    for status, pr in rows:
        repo, (_, label, colour) = pr["repository"], STATUS[status]
        title = pr["title"].replace("|", "\\|").replace("[", "\\[").replace("]", "\\]")
        badge = f"https://img.shields.io/badge/{label.replace(' ', '%20')}-{colour}?style=for-the-badge"
        lines.append(
            f"| <img src=\"https://github.com/{repo['owner']['login']}.png?size=40\" width=\"20\" height=\"20\" alt=\"\"> "
            f"[**{repo['nameWithOwner']}**]({repo['url']}) · ⭐ {short_count(repo['stargazerCount'])} "
            f"| [{title}]({pr['url']}) | <img src=\"{badge}\" alt=\"{label}\"> |"
        )
    return "\n".join(lines)


def calendar_stats(calendar: dict) -> dict:
    days = [(date.fromisoformat(d["date"]), d["contributionCount"])
            for week in calendar["weeks"] for d in week["contributionDays"]]
    days.sort()
    last_day = days[-1][0] if days else date.today()
    months: dict[tuple[int, int], int] = {}
    for day, count in days:
        months[(day.year, day.month)] = months.get((day.year, day.month), 0) + count
    return {
        "total": calendar["totalContributions"],
        "last_30": sum(count for day, count in days if day > last_day - timedelta(days=30)),
        "months": sorted(months.items())[-12:],
    }


def language_shares(repositories: dict, top: int = 6) -> list[tuple[str, str, float]]:
    sizes: dict[str, int] = {}
    colours: dict[str, str] = {}
    for repo in repositories["nodes"]:
        for edge in repo["languages"]["edges"]:
            name = edge["node"]["name"]
            sizes[name] = sizes.get(name, 0) + edge["size"]
            colours[name] = edge["node"]["color"] or "#8b949e"
    total = sum(sizes.values()) or 1
    ranked = sorted(sizes.items(), key=lambda item: -item[1])
    shares = [(name, colours[name], size / total) for name, size in ranked[:top]]
    rest = sum(size for _, size in ranked[top:])
    if rest:
        shares.append(("Other", "#8b949e", rest / total))
    return shares


def render_stats_svg(
    stats: dict, rows: list[tuple[str, dict]], repo_count: int, languages: list[tuple[str, str, float]], theme: dict
) -> str:
    t = theme
    counts = {key: sum(1 for status, _ in rows if status == key) for key in STATUS}
    pr_detail = " · ".join(f"{counts[key]} {STATUS[key][1]}" for key in STATUS if counts[key]) or "none yet"
    owners = list(dict.fromkeys(pr["repository"]["owner"]["login"] for _, pr in rows))
    owner_note = " · ".join(owners[:3]) + (f" +{len(owners) - 3}" if len(owners) > 3 else "")
    top_name, _, top_share = languages[0] if languages else ("-", "", 0.0)
    tiles = [
        ("contributions", f"{stats['total']:,}", "in the last year"),
        ("last 30 days", f"{stats['last_30']:,}", "contributions"),
        ("upstream PRs", f"{len(rows)}", pr_detail),
        ("organisations", f"{len(owners)}", owner_note or "none yet"),
        ("original repos", f"{repo_count}", "public, not forks"),
        ("top language", top_name, f"{top_share:.0%} of the code in them"),
    ]
    width, height, tile_w, tile_h, gap, top = 860, 500, 266, 86, 14, 70
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'font-family="ui-monospace,SFMono-Regular,Menlo,Consolas,monospace">',
        "<defs>"
        f'<linearGradient id="bar" x1="0" y1="1" x2="0" y2="0"><stop offset="0" stop-color="{t["bar"][0]}"/>'
        f'<stop offset="1" stop-color="{t["bar"][1]}"/></linearGradient>'
        "<style>.tile{animation:fade .6s ease-out both}.b{transform-origin:bottom;transform-box:fill-box;"
        "animation:grow .8s ease-out both}@keyframes fade{from{opacity:0}}@keyframes grow{from{transform:scaleY(0)}}"
        "</style></defs>",
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" fill="{t["bg"]}" stroke="{t["line"]}"/>',
        f'<path d="M0.5 36h{width - 1}" stroke="{t["line"]}"/>',
        '<circle cx="20" cy="18" r="6" fill="#ff5f57"/><circle cx="40" cy="18" r="6" fill="#febc2e"/>'
        '<circle cx="60" cy="18" r="6" fill="#28c840"/>',
        f'<text x="{width / 2}" y="23" text-anchor="middle" font-size="12" fill="{t["muted"]}">'
        f"{escape(USER.lower())}@github: ~/stats</text>",
        f'<text x="24" y="58" font-size="13" fill="{t["prompt"]}">$ <tspan fill="{t["text"]}">gh stats --last-year</tspan></text>',
    ]
    for i, (label, value, note) in enumerate(tiles):
        x, y = 24 + (i % 3) * (tile_w + gap), top + (i // 3) * (tile_h + gap)
        parts.append(
            f'<g class="tile" style="animation-delay:{i * 0.08:.2f}s">'
            f'<rect x="{x}" y="{y}" width="{tile_w}" height="{tile_h}" rx="8" fill="{t["panel"]}" stroke="{t["line"]}"/>'
            f'<text x="{x + 14}" y="{y + 22}" font-size="12" fill="{t["prompt"]}">$ <tspan fill="{t["muted"]}">{escape(label)}</tspan></text>'
            f'<text x="{x + 14}" y="{y + 56}" font-size="28" font-weight="700" fill="{t["accent"]}">{escape(value)}</text>'
            f'<text x="{x + 14}" y="{y + 75}" font-size="11" fill="{t["muted"]}">{escape(note)}</text></g>'
        )
    chart_y, chart_h = top + 2 * (tile_h + gap) + 6, 112
    parts.append(f'<text x="24" y="{chart_y + 4}" font-size="12" fill="{t["prompt"]}">$ <tspan fill="{t["muted"]}">'
                 "contributions / month</tspan></text>")
    peak = max((count for _, count in stats["months"]), default=0) or 1
    bar_w, span = 48, (width - 48) / max(len(stats["months"]), 1)
    for i, ((year, month), count) in enumerate(stats["months"]):
        h = max(2, round(count / peak * (chart_h - 44)))
        x = 24 + i * span + (span - bar_w) / 2
        base = chart_y + chart_h - 16
        parts.append(
            f'<rect class="b" style="animation-delay:{0.3 + i * 0.05:.2f}s" x="{x:.1f}" y="{base - h}" width="{bar_w}" '
            f'height="{h}" rx="3" fill="url(#bar)"><title>{count} in {date(year, month, 1):%b %Y}</title></rect>'
            f'<text x="{x + bar_w / 2:.1f}" y="{base + 14}" text-anchor="middle" font-size="10" fill="{t["muted"]}">'
            f"{date(year, month, 1):%b}</text>"
        )
    lang_y = chart_y + chart_h + 28
    parts.append(f'<text x="24" y="{lang_y}" font-size="12" fill="{t["prompt"]}">$ <tspan fill="{t["muted"]}">'
                 "languages in my repos</tspan></text>")
    x, bar_y, bar_span = 24.0, lang_y + 12, width - 48
    parts.append(f'<clipPath id="lang"><rect x="24" y="{bar_y}" width="{bar_span}" height="10" rx="5"/></clipPath><g clip-path="url(#lang)">')
    for name, colour, share in languages:
        parts.append(f'<rect x="{x:.1f}" y="{bar_y}" width="{share * bar_span:.1f}" height="10" fill="{colour}"/>')
        x += share * bar_span
    parts.append("</g>")
    x = 24.0
    for name, colour, share in languages:
        label = f"{name} {share:.0%}"
        parts.append(f'<circle cx="{x + 5:.1f}" cy="{bar_y + 30}" r="5" fill="{colour}"/>'
                     f'<text x="{x + 14:.1f}" y="{bar_y + 34}" font-size="11" fill="{t["text"]}">{escape(label)}</text>')
        x += 22 + len(label) * 7
    parts.append("</svg>")
    return "".join(parts)


def update_readme(table: str) -> bool:
    readme = README.read_text()
    updated, replaced = re.subn(
        r"(<!-- OSS:START -->\n).*?(<!-- OSS:END -->)",
        lambda match: match.group(1) + table + "\n" + match.group(2),
        readme,
        flags=re.DOTALL,
    )
    if replaced != 1:
        sys.exit("README.md needs exactly one <!-- OSS:START --> / <!-- OSS:END --> pair")
    if updated != readme:
        README.write_text(updated)
    return updated != readme


def main() -> None:
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        sys.exit("GITHUB_TOKEN is not set")
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "dist")
    out.mkdir(parents=True, exist_ok=True)

    data = fetch(token)
    rows = upstream_rows(data["search"]["nodes"])
    user = data["user"]
    stats = calendar_stats(user["contributionsCollection"]["contributionCalendar"])
    languages = language_shares(user["repositories"])
    for name, theme in THEMES.items():
        svg = render_stats_svg(stats, rows, user["repositories"]["totalCount"], languages, theme)
        (out / f"stats-{name}.svg").write_text(svg)
    print("README.md updated" if update_readme(render_table(rows)) else "README.md unchanged")


if __name__ == "__main__":
    main()
