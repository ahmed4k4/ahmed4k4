#!/usr/bin/env python3
"""Refresh the GitHub numbers used by the profile README and the portfolio website.

Writes three files (all inside ./assets):
  github-stats.json   read by https://ahmed4k4.vercel.app (see lib/github-stats.ts)
  github.svg          desktop card shown in the README
  sm/github.svg       compact card for phones

Design rules (these are what make it reliable):
  * Standard library only, no setup. Works with the built-in GITHUB_TOKEN or without any token.
  * Every number is fetched on its own and wrapped in retry/back-off, so one rate-limited
    call can never wipe the others.
  * If a number cannot be fetched, the LAST KNOWN value from the previous snapshot (or the
    built-in baseline) is kept. A number is never replaced by 0 or "-" because of an API hiccup.
  * The script never exits with an error because of the network, so the workflow stays green
    and the profile never loses its card.

    python scripts/generate_stats.py            # live run
    python scripts/generate_stats.py --offline  # re-render the cards from the last snapshot
"""
from __future__ import annotations

import html
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

USERNAME = os.getenv("GH_STATS_USER", "ahmed4k4")
ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
API = "https://api.github.com"
STARTED = time.time()
BUDGET = 200  # seconds; after this every remaining call is skipped and last known values are kept
TOKEN = os.getenv("GH_STATS_TOKEN") or os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")

# Only numbers that were actually confirmed on the live site are listed here (184 public commits).
# Everything else is None until the first successful run, and is shown as an em dash, never as an invented figure.
BASELINE: dict[str, Any] = {"commits_total": 184}


def log(message: str) -> None:
    print(message, file=sys.stderr)


def request(path: str, *, graphql: dict[str, Any] | None = None, tries: int = 3) -> Any:
    """GET (or GraphQL POST) with retry. Honors Retry-After / rate-limit reset, max ~30 s of waiting."""
    if time.time() - STARTED > BUDGET:
        raise RuntimeError("time budget exhausted")
    url = path if path.startswith("http") else API + path
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": f"{USERNAME}-profile-stats",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    data = None
    if graphql is not None:
        data = json.dumps(graphql).encode()
        headers["Content-Type"] = "application/json"
    last: Exception | None = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (403, 429):
                wait = exc.headers.get("Retry-After")
                reset = exc.headers.get("X-RateLimit-Reset")
                delay = int(wait) if wait and wait.isdigit() else (
                    max(1, int(reset) - int(time.time())) if reset and reset.isdigit() else 8 * (attempt + 1))
                time.sleep(min(delay, 30))
            elif exc.code >= 500:
                time.sleep(2 * (attempt + 1))
            else:
                break  # 401/404/422: retrying will not help
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            last = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{path}: {last}")


def search_count(kind: str, query: str) -> int | None:
    """Total of a search query. Spaced out so the search limit (10/min anonymous, 30/min with a token) is respected."""
    time.sleep(2.2)
    try:
        return int(request(f"/search/{kind}?q={urllib.parse.quote(query, safe=':+')}&per_page=1")["total_count"])
    except Exception as exc:  # noqa: BLE001
        log(f"::warning::{kind} search '{query}' unavailable: {exc}")
        return None


def graphql_totals() -> dict[str, int | None]:
    """Exact all-time comment counts. Only works when a token is available; always optional."""
    if not TOKEN:
        return {}
    query = """query($login:String!){user(login:$login){
      issueComments{totalCount} commitComments{totalCount} repositoryDiscussionComments{totalCount}
      contributionsCollection{totalCommitContributions totalPullRequestReviewContributions}}}"""
    try:
        reply = request("/graphql", graphql={"query": query, "variables": {"login": USERNAME}})
        user = (reply.get("data") or {}).get("user")
        if not user or reply.get("errors"):
            raise RuntimeError(json.dumps(reply.get("errors") or "no user"))
        return {
            "comments_total": (user["issueComments"]["totalCount"] + user["commitComments"]["totalCount"]
                               + user["repositoryDiscussionComments"]["totalCount"]),
            "commits_last_year": user["contributionsCollection"]["totalCommitContributions"],
        }
    except Exception as exc:  # noqa: BLE001
        log(f"::warning::GraphQL totals unavailable (REST numbers are used instead): {exc}")
        return {}


def load_snapshot() -> dict[str, Any]:
    try:
        data = json.loads((ASSETS / "github-stats.json").read_text(encoding="utf-8"))
        if data.get("username") == USERNAME:
            return data
    except (OSError, ValueError):
        pass
    return {}


def collect(previous: dict[str, Any]) -> dict[str, Any]:
    def keep(key: str) -> Any:
        """Last known value: previous snapshot first, then the baseline."""
        return previous.get(key) if previous.get(key) is not None else BASELINE.get(key)

    out: dict[str, Any] = {"username": USERNAME}
    notes: list[str] = []

    # 1. profile + repositories (cheap, not search-limited)
    try:
        profile = request(f"/users/{USERNAME}")
        repos: list[dict[str, Any]] = []
        for page in range(1, 11):
            batch = request(f"/users/{USERNAME}/repos?type=owner&per_page=100&page={page}&sort=pushed")
            repos += batch
            if len(batch) < 100:
                break
        own = [r for r in repos if not r.get("fork") and not r.get("private")]
        languages: dict[str, int] = {}
        for repo in own:
            if repo.get("language"):
                languages[repo["language"]] = languages.get(repo["language"], 0) + 1
        out.update({
            "public_repositories": int(profile.get("public_repos", len(own))),
            "followers": int(profile.get("followers", 0)),
            "stars": sum(int(r.get("stargazers_count", 0)) for r in own),
            "forks": sum(int(r.get("forks_count", 0)) for r in own),
            "since": (profile.get("created_at") or "")[:4],
            "languages": languages or keep("languages"),
            "recent_repositories": [
                {"name": r["name"], "description": r.get("description"), "url": r["html_url"],
                 "language": r.get("language"), "stars": int(r.get("stargazers_count", 0)), "pushed_at": r.get("pushed_at")}
                for r in own[:6]
            ],
        })
    except Exception as exc:  # noqa: BLE001
        log(f"::warning::profile/repositories unavailable, keeping last known values: {exc}")
        for key in ("public_repositories", "followers", "stars", "forks", "languages"):
            out[key] = keep(key)
        out["since"] = previous.get("since", "")
        out["recent_repositories"] = previous.get("recent_repositories", [])
        notes.append("profile")

    # 2. all-time public totals from the search API (one call each, spaced out, independent of each other)
    searches = {
        "commits_total": ("commits", f"author:{USERNAME}"),
        "pull_requests_opened": ("issues", f"author:{USERNAME} type:pr is:public"),
        "issues_opened": ("issues", f"author:{USERNAME} type:issue is:public"),
        "threads_commented": ("issues", f"commenter:{USERNAME} is:public"),
    }
    for key, (kind, query) in searches.items():
        value = search_count(kind, query)
        if value is None:
            value = keep(key) if key != "threads_commented" else previous.get(key)
            notes.append(key)
        out[key] = value

    # 3. exact comment totals (token only) -> otherwise the public count of threads commented on
    exact = graphql_totals()
    out["commits_last_year"] = exact.get("commits_last_year", previous.get("commits_last_year"))
    if "comments_total" in exact:
        out["comments_total"] = exact["comments_total"]
        source = "graphql-totals"
    elif out.get("threads_commented") is not None:
        out["comments_total"] = out["threads_commented"]
        source = "search-threads"
    elif previous.get("comments_total") is not None:
        out["comments_total"] = previous["comments_total"]
        source = (previous.get("comment_breakdown") or {}).get("source", "search-threads")
    else:
        out["comments_total"] = None
        source = "unavailable"
    out["comment_breakdown"] = {"source": source}
    out["stale_fields"] = notes
    out["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return out


# ----------------------------------------------------------------------------- SVG cards
LANG_COLORS = ["#22d3ee", "#a78bfa", "#34d399", "#fbbf24", "#60a5fa", "#fb7185"]
FONT = "Segoe UI, Helvetica, Arial, sans-serif"


def fmt(value: Any) -> str:
    return f"{value:,}" if isinstance(value, int) else "\u2014"


def card(data: dict[str, Any], compact: bool = False) -> str:
    esc = lambda v: html.escape(str(v))
    W, H = (600, 560) if compact else (1200, 340)
    cells = [("Public repositories", data.get("public_repositories")), ("Public commits", data.get("commits_total")),
             ("Pull requests", data.get("pull_requests_opened")), ("Public comments", data.get("comments_total")),
             ("Stars earned", data.get("stars")), ("Followers", data.get("followers"))]
    langs = sorted((data.get("languages") or {}).items(), key=lambda kv: (-kv[1], kv[0]))[:6]
    total = sum(v for _, v in langs) or 1
    p = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" '
         f'aria-label="GitHub in numbers for {esc(USERNAME)}"><title>GitHub in numbers · {esc(USERNAME)}</title>'
         '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#22d3ee"/><stop offset="1" stop-color="#a78bfa"/></linearGradient>'
         '<radialGradient id="glow" cx="1" cy="0" r="1"><stop offset="0" stop-color="#22d3ee" stop-opacity=".18"/><stop offset="1" stop-color="#22d3ee" stop-opacity="0"/></radialGradient>'
         f'<style>@keyframes up{{from{{opacity:0;transform:translateY(8px)}}to{{opacity:1;transform:none}}}}'
         '.n{animation:up .7s ease both}@media (prefers-reduced-motion:reduce){.n{animation:none}}</style></defs>'
         f'<rect width="{W}" height="{H}" rx="14" fill="#0e0f14"/><rect width="{W}" height="{H}" rx="14" fill="url(#glow)"/>'
         f'<rect x=".5" y=".5" width="{W-1}" height="{H-1}" rx="13.5" fill="none" stroke="#262836"/>']
    if compact:
        for i, (label, value) in enumerate(cells):
            x, y = 36 + (i % 2) * 276, 78 + (i // 2) * 84
            p.append(f'<g class="n" style="animation-delay:{i*.08:.2f}s"><text x="{x}" y="{y}" fill="#f4f4f6" font-family="{FONT}" font-size="40" font-weight="700">{fmt(value)}</text>'
                     f'<text x="{x+2}" y="{y+22}" fill="#9a9cab" font-family="{FONT}" font-size="15">{label}</text></g>')
        by, bw = 360, W - 72
        p.append(f'<text x="36" y="{by-14}" fill="#f4f4f6" font-family="{FONT}" font-size="16" font-weight="600">Main languages</text>')
    else:
        colw = (W - 80) / len(cells)
        for i, (label, value) in enumerate(cells):
            x = 40 + i * colw
            p.append(f'<g class="n" style="animation-delay:{i*.08:.2f}s"><text x="{x}" y="100" fill="#f4f4f6" font-family="{FONT}" font-size="46" font-weight="700">{fmt(value)}</text>'
                     f'<text x="{x+2}" y="128" fill="#9a9cab" font-family="{FONT}" font-size="15">{label}</text></g>')
            if i:
                p.append(f'<path d="M{x-14:.1f} 62V138" stroke="#262836"/>')
        by, bw = 214, W - 80
        p.append(f'<text x="40" y="190" fill="#f4f4f6" font-family="{FONT}" font-size="16" font-weight="600">Main languages</text>')
    bx = 36 if compact else 40
    p.append(f'<rect x="{bx}" y="{by}" width="{bw}" height="12" rx="6" fill="#1b1c26"/>')
    x = float(bx)
    for i, (_, v) in enumerate(langs):
        seg = bw * v / total
        p.append(f'<rect x="{x:.1f}" y="{by}" width="{max(seg-3, 2):.1f}" height="12" rx="5" fill="{LANG_COLORS[i]}"/>')
        x += seg
    for i, (name, v) in enumerate(langs):
        lx = bx + (i % 2) * 276 if compact else bx + i * bw / max(len(langs), 1)
        ly = by + 40 + (i // 2) * 28 if compact else by + 42
        p.append(f'<circle cx="{lx+5:.1f}" cy="{ly-5}" r="5" fill="{LANG_COLORS[i]}"/><text x="{lx+16:.1f}" y="{ly}" fill="#d6d8e2" font-family="{FONT}" font-size="14">{esc(name)} <tspan fill="#7c7e91">{v/total*100:.0f}%</tspan></text>')
    p.append(f'<text x="{W-bx}" y="{H-16}" text-anchor="end" fill="#6d6f82" font-family="{FONT}" font-size="11">github.com/{esc(USERNAME)} · updated {esc(data.get("updated", ""))}</text></svg>')
    return "".join(p)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def main() -> None:
    previous = load_snapshot()
    if "--offline" in sys.argv:
        data = {**BASELINE, **previous}
        data.setdefault("updated", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    else:
        data = collect(previous)
    write(ASSETS / "github-stats.json", json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    write(ASSETS / "github.svg", card(data) + "\n")
    write(ASSETS / "sm" / "github.svg", card(data, True) + "\n")
    print(json.dumps({k: data.get(k) for k in (
        "public_repositories", "commits_total", "pull_requests_opened", "comments_total", "followers", "stars", "stale_fields", "updated")},
        indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
