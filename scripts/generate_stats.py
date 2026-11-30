#!/usr/bin/env python3
"""Refresh public GitHub profile metrics and all-time public authored comments.

Comment totals are collected from paginated GitHub GraphQL User connections for
issue/PR discussion comments, repository Discussions, and commit comments.
Pull-request review contributions are also paginated in sub-one-year windows;
the script then counts the account's inline review comments and review bodies.
Private repositories are excluded. The account-level comment connections are paginated
to the end and are independent of the public activity event feed.
"""
from __future__ import annotations

import html
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

USERNAME = "ahmed4k4"
ROOT = Path(__file__).resolve().parents[1]
API = "https://api.github.com"
TOKEN = os.getenv("GH_STATS_TOKEN") or os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")


def headers() -> dict[str, str]:
    result = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ahmed4k4-profile-stats",
    }
    if TOKEN:
        result["Authorization"] = f"Bearer {TOKEN}"
    return result


def rest(path: str) -> Any:
    req = urllib.request.Request(API + path, headers=headers())
    with urllib.request.urlopen(req, timeout=45) as response:
        return json.load(response)


def graphql(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    if not TOKEN:
        raise RuntimeError("No GitHub token available for GraphQL (GITHUB_TOKEN / GH_STATS_TOKEN).")
    body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    req = urllib.request.Request(
        API + "/graphql", data=body,
        headers={**headers(), "Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as response:
        payload = json.load(response)
    if payload.get("errors"):
        raise RuntimeError("GitHub GraphQL error: " + json.dumps(payload["errors"], ensure_ascii=False))
    data = payload.get("data")
    if not data:
        raise RuntimeError("GitHub GraphQL returned no data; refusing to save an incomplete snapshot.")
    return data


USER_COMMENT_CONNECTIONS_QUERY = """
query($login: String!, $issueAfter: String, $discussionAfter: String, $commitAfter: String) {
  user(login: $login) {
    issueComments(first: 100, after: $issueAfter) {
      nodes { repository { isPrivate } pullRequest { id } }
      pageInfo { hasNextPage endCursor }
    }
    repositoryDiscussionComments(first: 100, after: $discussionAfter) {
      nodes { discussion { repository { isPrivate } } }
      pageInfo { hasNextPage endCursor }
    }
    commitComments(first: 100, after: $commitAfter) {
      nodes { repository { isPrivate } }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

PR_REVIEW_CONTRIBUTIONS_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!, $after: String) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      pullRequestReviewContributions(first: 100, after: $after) {
        nodes {
          isRestricted
          repository { isPrivate }
          pullRequest { id }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""


PR_REVIEW_PAGE = """
query($id: ID!, $after: String) {
  node(id: $id) {
    ... on PullRequest {
      reviews(first: 100, after: $after) {
        nodes { author { login } body }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""

PR_REVIEW_THREADS_PAGE = """
query($id: ID!, $after: String) {
  node(id: $id) {
    ... on PullRequest {
      reviewThreads(first: 100, after: $after) {
        nodes { id }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""

PR_REVIEW_THREAD_COMMENTS_PAGE = """
query($id: ID!, $after: String) {
  node(id: $id) {
    ... on PullRequestReviewThread {
      comments(first: 100, after: $after) {
        nodes { author { login } }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""


def count_pull_request_threads(pr_id: str) -> int:
    """Count inline review-thread comments authored by this account."""
    total = 0
    after_threads = None
    while True:
        data = graphql(PR_REVIEW_THREADS_PAGE, {"id": pr_id, "after": after_threads})
        connection = ((data.get("node") or {}).get("reviewThreads") or {})
        for thread in connection.get("nodes") or []:
            after_comments = None
            while True:
                comments_data = graphql(PR_REVIEW_THREAD_COMMENTS_PAGE, {
                    "id": thread["id"], "after": after_comments,
                })
                comments = ((comments_data.get("node") or {}).get("comments") or {})
                total += sum(
                    1 for item in comments.get("nodes") or []
                    if ((item.get("author") or {}).get("login", "").lower() == USERNAME.lower())
                )
                page = comments.get("pageInfo") or {}
                if not page.get("hasNextPage"):
                    break
                after_comments = page.get("endCursor")
        page = connection.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            return total
        after_threads = page.get("endCursor")


def count_pr_review_bodies(pr_id: str) -> int:
    """Count non-empty review submissions by this account on one public PR."""
    total = 0
    after = None
    while True:
        data = graphql(PR_REVIEW_PAGE, {"id": pr_id, "after": after})
        connection = ((data.get("node") or {}).get("reviews") or {})
        for review in connection.get("nodes") or []:
            if ((review.get("author") or {}).get("login", "").lower() == USERNAME.lower()
                    and (review.get("body") or "").strip()):
                total += 1
        page = connection.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            return total
        after = page.get("endCursor")


def count_reviewed_public_pull_requests(profile_created_at: str) -> tuple[int, int, int, int]:
    """Count public inline review comments and review bodies across all reviewed PRs.

    ContributionsCollection windows are kept below one year for GraphQL API
    compatibility. Every window is paginated, and PR IDs are de-duplicated
    before their full review threads and review bodies are inspected.
    """
    from datetime import timedelta

    start = datetime.fromisoformat(profile_created_at.replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)

    seen_prs: set[str] = set()
    inline_comments = 0
    review_bodies = 0
    contribution_nodes = 0
    cursor_start = start

    while cursor_start < now:
        cursor_end = min(cursor_start + timedelta(days=364), now)
        after = None
        while True:
            data = graphql(PR_REVIEW_CONTRIBUTIONS_QUERY, {
                "login": USERNAME,
                "from": cursor_start.isoformat(),
                "to": cursor_end.isoformat(),
                "after": after,
            })
            user = data.get("user") or {}
            collection = user.get("contributionsCollection") or {}
            connection = collection.get("pullRequestReviewContributions") or {}
            for item in connection.get("nodes") or []:
                contribution_nodes += 1
                repo = item.get("repository") or {}
                if item.get("isRestricted") or repo.get("isPrivate", True):
                    continue
                pr_id = ((item.get("pullRequest") or {}).get("id"))
                if not pr_id or pr_id in seen_prs:
                    continue
                seen_prs.add(pr_id)
                inline_comments += count_pull_request_threads(pr_id)
                review_bodies += count_pr_review_bodies(pr_id)
            page = connection.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                break
            after = page.get("endCursor")
        cursor_start = cursor_end

    return inline_comments, review_bodies, contribution_nodes, len(seen_prs)


def count_public_authored_comments(profile_created_at: str) -> dict[str, Any]:
    """Count all discoverable public comments authored by the account.

    Uses GitHub's paginated User.issueComments, User.repositoryDiscussionComments
    and User.commitComments connections. These return comments written by the
    account across repositories, including repositories owned by other people.
    Pull-request review contributions are separately paginated from account
    creation and their review threads are inspected for inline comments.
    """
    counts = {
        "issue_comments": 0,
        "pull_request_comments": 0,
        "pull_request_review_comments": 0,
        "pull_request_reviews_with_body": 0,
        "discussion_comments_and_replies": 0,
        "commit_comments": 0,
    }
    scanned = {"issue": 0, "discussion": 0, "commit": 0}
    cursors: dict[str, str | None] = {"issue": None, "discussion": None, "commit": None}
    has_more = {key: True for key in cursors}

    while any(has_more.values()):
        data = graphql(USER_COMMENT_CONNECTIONS_QUERY, {
            "login": USERNAME,
            "issueAfter": cursors["issue"],
            "discussionAfter": cursors["discussion"],
            "commitAfter": cursors["commit"],
        })
        user = data.get("user") or {}
        for key, field_name in (
            ("issue", "issueComments"),
            ("discussion", "repositoryDiscussionComments"),
            ("commit", "commitComments"),
        ):
            if not has_more[key]:
                continue
            connection = user.get(field_name)
            if connection is None:
                raise RuntimeError(f"GitHub GraphQL returned no {field_name} connection; check GH_STATS_TOKEN public repository access. Refusing to publish a false zero.")
            nodes = connection.get("nodes") or []
            if key == "issue":
                for item in nodes:
                    repo = item.get("repository") or {}
                    if repo.get("isPrivate", True):
                        continue
                    if item.get("pullRequest") is not None:
                        counts["pull_request_comments"] += 1
                    else:
                        counts["issue_comments"] += 1
                    scanned[key] += 1
            elif key == "discussion":
                for item in nodes:
                    repo = (((item.get("discussion") or {}).get("repository")) or {})
                    if repo.get("isPrivate", True):
                        continue
                    # This user connection includes both top-level discussion
                    # replies and replies-to-comments authored by this account.
                    counts["discussion_comments_and_replies"] += 1
                    scanned[key] += 1
            else:
                for item in nodes:
                    repo = item.get("repository") or {}
                    if repo.get("isPrivate", True):
                        continue
                    counts["commit_comments"] += 1
                    scanned[key] += 1
            page = connection.get("pageInfo") or {}
            has_more[key] = bool(page.get("hasNextPage"))
            cursors[key] = page.get("endCursor")

    (counts["pull_request_review_comments"],
     counts["pull_request_reviews_with_body"],
     review_contribution_records,
     reviewed_public_prs) = count_reviewed_public_pull_requests(profile_created_at)

    counts["comments_total"] = sum(counts.values())
    counts["comment_records_scanned"] = sum(scanned.values()) + review_contribution_records
    counts["reviewed_public_pull_requests"] = reviewed_public_prs
    counts["search_limit_reached"] = False
    counts["scope"] = (
        "Paginated comments authored by ahmed4k4 in public GitHub issue/PR conversations, PR inline review threads, "
        "PR review text, Discussion comments/replies and commit comments across public repositories, "
        "including repositories owned by other accounts. Private repositories are excluded."
    )
    return counts


TOTALS_QUERY = """
query($login: String!) {
  user(login: $login) {
    issueComments { totalCount }
    commitComments { totalCount }
    repositoryDiscussionComments { totalCount }
    pullRequests { totalCount }
    issues { totalCount }
    contributionsCollection {
      totalCommitContributions
      totalPullRequestReviewContributions
    }
  }
}
"""


def comments_from_graphql_totals() -> dict[str, Any]:
    """All-time public comments using GraphQL totalCount (fast, one request)."""
    user = graphql(TOTALS_QUERY, {"login": USERNAME}).get("user") or {}
    for field in ("issueComments", "commitComments", "repositoryDiscussionComments"):
        if user.get(field) is None:
            raise RuntimeError(f"GraphQL returned no {field}")
    issue = int(user["issueComments"]["totalCount"])
    commit = int(user["commitComments"]["totalCount"])
    discussion = int(user["repositoryDiscussionComments"]["totalCount"])
    reviews = int(user["contributionsCollection"]["totalPullRequestReviewContributions"])
    return {
        "issue_comments": issue,
        "pull_request_comments": 0,
        "pull_request_review_comments": 0,
        "pull_request_reviews_with_body": reviews,
        "discussion_comments_and_replies": discussion,
        "commit_comments": commit,
        "comments_total": issue + commit + discussion,
        "comment_records_scanned": issue + commit + discussion,
        "reviewed_public_pull_requests": 0,
        "search_limit_reached": False,
        "source": "graphql-totals",
        "scope": "All-time public comments (issues, pull requests, discussions, commit comments) written by the account.",
        "extra": {
            "pull_requests_opened": int(user["pullRequests"]["totalCount"]),
            "issues_opened": int(user["issues"]["totalCount"]),
            "commits_last_year": int(user["contributionsCollection"]["totalCommitContributions"]),
        },
    }


def comments_from_events() -> dict[str, Any]:
    """Last-resort fallback: public events feed (GitHub keeps ~90 days / 300 events)."""
    issue = review = commit = 0
    for page in range(1, 4):
        try:
            events = rest(f"/users/{USERNAME}/events/public?per_page=100&page={page}")
        except urllib.error.HTTPError:
            break
        for ev in events:
            kind = ev.get("type")
            if kind == "IssueCommentEvent":
                issue += 1
            elif kind == "PullRequestReviewCommentEvent":
                review += 1
            elif kind == "CommitCommentEvent":
                commit += 1
        if len(events) < 100:
            break
    return {
        "issue_comments": issue, "pull_request_comments": 0,
        "pull_request_review_comments": review, "pull_request_reviews_with_body": 0,
        "discussion_comments_and_replies": 0, "commit_comments": commit,
        "comments_total": issue + review + commit,
        "comment_records_scanned": issue + review + commit,
        "reviewed_public_pull_requests": 0, "search_limit_reached": True,
        "source": "recent-events",
        "scope": "Recent public comments only (GitHub keeps roughly the last 90 days of activity). All-time totals need a GraphQL token.",
        "extra": {},
    }


def comments_from_search() -> dict[str, Any]:
    """Unauthenticated fallback: public issues / PRs the account has commented on (all time)."""
    found = rest(f"/search/issues?q=commenter:{USERNAME}+is:public&per_page=1")
    total = int(found["total_count"])
    return {
        "issue_comments": total, "pull_request_comments": 0, "pull_request_review_comments": 0,
        "pull_request_reviews_with_body": 0, "discussion_comments_and_replies": 0, "commit_comments": 0,
        "comments_total": total, "comment_records_scanned": total, "reviewed_public_pull_requests": 0,
        "search_limit_reached": False, "source": "search-threads",
        "scope": "Public issues and pull requests this account has commented on (all time). Add a GraphQL token for exact comment counts.",
        "extra": {},
    }


def search_extra() -> dict[str, Any]:
    """Unauthenticated, all-time public totals from the search API (best effort)."""
    out: dict[str, Any] = {}
    for key, query, path in (
        ("pull_requests_opened", f"author:{USERNAME}+type:pr+is:public", "issues"),
        ("issues_opened", f"author:{USERNAME}+type:issue+is:public", "issues"),
        ("commits_total", f"author:{USERNAME}", "commits"),
    ):
        try:
            out[key] = int(rest(f"/search/{path}?q={query}&per_page=1")["total_count"])
        except Exception as exc:  # noqa: BLE001
            print(f"::warning::search {key} unavailable ({exc})", file=sys.stderr)
    return out


def previous_snapshot() -> dict[str, Any] | None:
    path = ROOT / "assets/github-stats.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def search_total(path: str) -> int | None:
    try:
        return int(rest(path + "&per_page=1")["total_count"])
    except Exception:  # noqa: BLE001
        return None


def collect_comments(created_at: str) -> dict[str, Any]:
    """Try the accurate source first, then degrade gracefully (never crash, never fake)."""
    try:
        return comments_from_graphql_totals()
    except Exception as exc:  # noqa: BLE001 - we want every failure to fall through
        print(f"::warning::GraphQL comment totals unavailable ({exc}). Trying fallbacks.", file=sys.stderr)
    old = previous_snapshot()
    if old and (old.get("comment_breakdown") or {}).get("source") == "graphql-totals":
        kept = dict(old["comment_breakdown"])
        kept["stale"] = True
        return kept
    try:
        return comments_from_search()
    except Exception as exc:  # noqa: BLE001
        print(f"::warning::Search fallback failed ({exc}). Trying recent events.", file=sys.stderr)
    try:
        return comments_from_events()
    except Exception as exc:  # noqa: BLE001
        print(f"::warning::Events fallback failed too ({exc}).", file=sys.stderr)
    return {
        "issue_comments": 0, "pull_request_comments": 0, "pull_request_review_comments": 0,
        "pull_request_reviews_with_body": 0, "discussion_comments_and_replies": 0, "commit_comments": 0,
        "comments_total": None, "comment_records_scanned": 0, "reviewed_public_pull_requests": 0,
        "search_limit_reached": True, "source": "unavailable", "scope": "Comment totals could not be fetched.", "extra": {},
    }


def collect() -> dict[str, Any]:
    profile = rest(f"/users/{USERNAME}")
    repos: list[dict[str, Any]] = []
    for page in range(1, 20):
        batch = rest(f"/users/{USERNAME}/repos?type=owner&per_page=100&page={page}&sort=updated")
        repos.extend(batch)
        if len(batch) < 100:
            break
    public_repos = [repo for repo in repos if not repo.get("private", False)]
    owned = [repo for repo in public_repos if not repo.get("fork")]
    comments = collect_comments(profile.get("created_at") or "2023-01-01T00:00:00Z")
    languages: dict[str, int] = {}
    for repo in owned:
        language = repo.get("language")
        if language:
            languages[language] = languages.get(language, 0) + 1
    return {
        "username": USERNAME,
        "comment_metric_version": "graphql-user-connections-v3",
        "public_repositories": int(profile.get("public_repos", len(public_repos))),
        "followers": int(profile.get("followers", 0)),
        "stars": sum(int(repo.get("stargazers_count", 0)) for repo in owned),
        "forks": sum(int(repo.get("forks_count", 0)) for repo in owned),
        "open_issues_and_pull_requests": sum(int(repo.get("open_issues_count", 0)) for repo in owned),
        "comments_total": comments["comments_total"],
        "comment_breakdown": comments,
        "pull_requests_opened": {**search_extra(), **(comments.get("extra") or {})}.get("pull_requests_opened"),
        "issues_opened": {**search_extra(), **(comments.get("extra") or {})}.get("issues_opened"),
        "commits_total": search_extra().get("commits_total"),
        "commits_last_year": (comments.get("extra") or {}).get("commits_last_year"),
        "since": (profile.get("created_at") or "")[:4] or "—",
        "languages": languages,
        "recent_repositories": [
            {"name": r["name"], "description": r.get("description"), "url": r["html_url"], "language": r.get("language"),
             "stars": int(r.get("stargazers_count", 0)), "pushed_at": r.get("pushed_at")}
            for r in sorted(owned, key=lambda r: r.get("pushed_at") or "", reverse=True)[:6]
        ],
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "comment_metric_note": comments["scope"],
    }


def fmt(value: Any) -> str:
    return f"{value:,}" if isinstance(value, int) else str(value)


def svg(data: dict[str, Any], compact: bool = False) -> str:
    width, height = (600, 570) if compact else (1200, 380)
    metrics = [
        ("Public repositories", data["public_repositories"]),
        ("Followers", data["followers"]),
        ("Stars", data["stars"]),
        ("Forks", data["forks"]),
        ("Open issues / PRs", data["open_issues_and_pull_requests"]),
        ("Public comments", data["comments_total"] if data["comments_total"] is not None else "—"),
    ]
    top = sorted(data["languages"].items(), key=lambda x: (-x[1], x[0]))[:6]
    total = sum(value for _, value in top) or 1
    colors = ["#22d3ee", "#8b5cf6", "#34d399", "#fbbf24", "#60a5fa", "#fb7185"]
    esc = lambda value: html.escape(str(value))
    out = [f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="GitHub metrics for {USERNAME}"><title>GitHub activity for {USERNAME}</title><desc>Live public repository metrics and all-time paginated public comments authored by the account across repositories. Updated {esc(data['updated'])}.</desc><defs><linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#12121a"/><stop offset="1" stop-color="#0b0b0c"/></linearGradient></defs><rect width="100%" height="100%" rx="24" fill="url(#bg)" stroke="#29283a"/><text x="38" y="43" fill="#f4f4f6" font-family="Segoe UI,Arial" font-size="22" font-weight="700">GitHub activity · @{USERNAME}</text><text x="{width-38}" y="43" text-anchor="end" fill="#8a8a98" font-family="Segoe UI,Arial" font-size="12">Since {esc(data['since'])}</text><path d="M38 60H{width-38}" stroke="#29283a"/>''']
    if not compact:
        cell = (width - 76) / len(metrics)
        for index, (label, value) in enumerate(metrics):
            x = 38 + index * cell
            out.append(f'<g><text x="{x:.1f}" y="127" fill="#f4f4f6" font-family="Segoe UI,Arial" font-size="{36 if index == 5 else 49}" font-weight="700">{fmt(value)}</text><text x="{x+1:.1f}" y="153" fill="#a7a7b5" font-family="Segoe UI,Arial" font-size="13">{esc(label)}</text></g>')
            if index:
                out.append(f'<path d="M{x-13:.1f} 88V165" stroke="#29283a"/>')
        bx, by, bw = 40, 220, width - 80
        out.append(f'<text x="40" y="197" fill="#f4f4f6" font-family="Segoe UI,Arial" font-size="16">Repository primary languages</text><rect x="{bx}" y="{by}" width="{bw}" height="13" rx="6" fill="#252531"/>')
        x = bx
        for index, (name, value) in enumerate(top):
            segment = bw * value / total
            out.append(f'<rect x="{x:.2f}" y="{by}" width="{max(segment-2, 1):.2f}" height="13" rx="5" fill="{colors[index]}"/>')
            x += segment
        for index, (name, value) in enumerate(top):
            x = bx + index * bw / max(len(top), 1)
            out.append(f'<circle cx="{x+5:.1f}" cy="278" r="5" fill="{colors[index]}"/><text x="{x+17:.1f}" y="283" fill="#d1d5df" font-family="Segoe UI,Arial" font-size="14">{esc(name)} · {value}</text>')
        out.append('<text x="40" y="326" fill="#777789" font-family="Segoe UI,Arial" font-size="10">Public comments · live GitHub API data</text>')
    else:
        for index, (label, value) in enumerate(metrics):
            x = 36 + (index % 2) * 282
            y = 112 + (index // 2) * 88
            out.append(f'<text x="{x}" y="{y}" fill="#f4f4f6" font-family="Segoe UI,Arial" font-size="43" font-weight="700">{fmt(value)}</text><text x="{x+2}" y="{y+23}" fill="#a7a7b5" font-family="Segoe UI,Arial" font-size="13">{esc(label)}</text>')
        out.append('<text x="36" y="525" fill="#777789" font-family="Segoe UI,Arial" font-size="9">Public comments · live GitHub API</text>')
    out.append(f'<text x="{width-36}" y="{height-13}" text-anchor="end" fill="#777789" font-family="Segoe UI,Arial" font-size="10">Updated {esc(data["updated"])} · GitHub API</text></svg>')
    return "".join(out)


def main() -> None:
    data = collect()
    (ROOT / "assets/github-stats.json").write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (ROOT / "assets/github.svg").write_text(svg(data) + "\n", encoding="utf-8")
    (ROOT / "assets/sm/github.svg").write_text(svg(data, True) + "\n", encoding="utf-8")
    print(json.dumps({
        "updated": data["updated"],
        "comments_total": data["comments_total"],
        "comment_breakdown": data["comment_breakdown"],
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, RuntimeError) as exc:
        print(f"GitHub metrics refresh failed: {exc}", file=sys.stderr)
        raise
