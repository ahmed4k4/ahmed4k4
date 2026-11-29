#!/usr/bin/env python3
'''Refresh public GitHub metrics and authored comment totals for Ahmed4k4.

Comment totals are counted from GitHub REST comment endpoints across every
public repository owned by the account, filtering each returned comment by
its author login. This is a reproducible public-repository total, not the
limited 300-event activity feed.
'''
from __future__ import annotations
import html, json, os, re, sys, time, urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path
USERNAME = "ahmed4k4"
ROOT = Path(__file__).resolve().parents[1]
API = "https://api.github.com"
TOKEN = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")

def request(path: str):
    headers = {"Accept":"application/vnd.github+json", "X-GitHub-Api-Version":"2022-11-28", "User-Agent":"ahmed4k4-profile-stats"}
    if TOKEN: headers["Authorization"] = f"Bearer {TOKEN}"
    req = urllib.request.Request(API + path, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.load(response), response.headers.get("Link", "")

def api(path: str): return request(path)[0]

def count_authored_comments(repos: list[dict]) -> dict:
    totals = {"issue_comments":0, "pull_request_review_comments":0, "commit_comments":0}
    endpoints = (("issues/comments", "issue_comments"), ("pulls/comments", "pull_request_review_comments"), ("comments", "commit_comments"))
    scanned = 0
    for repo in repos:
        full = repo["full_name"]
        for endpoint, key in endpoints:
            page = 1
            while True:
                batch, link = request(f"/repos/{full}/{endpoint}?per_page=100&page={page}")
                scanned += len(batch)
                totals[key] += sum(1 for item in batch if (item.get("user") or {}).get("login", "").lower() == USERNAME.lower())
                if len(batch) < 100: break
                # Continue sequentially: this avoids trusting missing/malformed Link headers.
                page += 1
    totals["comments_total"] = sum(totals.values())
    totals["comment_records_scanned"] = scanned
    totals["scope"] = "Comments authored by ahmed4k4 in public repositories owned by ahmed4k4"
    return totals

def collect() -> dict:
    profile = api(f"/users/{USERNAME}")
    repos=[]
    for page in range(1,20):
        batch=api(f"/users/{USERNAME}/repos?type=owner&per_page=100&page={page}&sort=updated")
        repos.extend(batch)
        if len(batch)<100: break
    owned=[r for r in repos if not r.get("fork")]
    # Include owned forks for comment totals; exclude forks only from portfolio star/language totals.
    comments=count_authored_comments(repos)
    languages={}
    for repo in owned:
        language=repo.get("language")
        if language: languages[language]=languages.get(language,0)+1
    return {
      "username":USERNAME,"public_repositories":int(profile.get("public_repos",len(repos))),
      "followers":int(profile.get("followers",0)),"stars":sum(int(r.get("stargazers_count",0)) for r in owned),
      "forks":sum(int(r.get("forks_count",0)) for r in owned),
      "open_issues_and_pull_requests":sum(int(r.get("open_issues_count",0)) for r in owned),
      "comments_total":comments["comments_total"],"comment_breakdown":comments,
      "since":(profile.get("created_at") or "")[:4] or "—","languages":languages,
      "updated":datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
      "comment_metric_note":"Comments authored by ahmed4k4 in public repositories owned by this account; excludes other owners' repositories."
    }

def svg(data:dict,compact:bool=False)->str:
    width,height=(600,570) if compact else (1200,380)
    metrics=[("Public repositories",data["public_repositories"]),("Followers",data["followers"]),("Stars",data["stars"]),("Forks",data["forks"]),("Open issues / PRs",data["open_issues_and_pull_requests"]),("Comments authored",data["comments_total"])]
    top=sorted(data["languages"].items(),key=lambda x:(-x[1],x[0]))[:6]; total=sum(v for _,v in top) or 1
    colors=["#22d3ee","#8b5cf6","#34d399","#fbbf24","#60a5fa","#fb7185"]
    esc=lambda x:html.escape(str(x))
    out=[f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="GitHub metrics for {USERNAME}"><title>GitHub activity for {USERNAME}</title><desc>Public repositories, followers, stars, forks, open issues and comments authored by the account in its public repositories. Updated {esc(data['updated'])}.</desc><defs><linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#12121a"/><stop offset="1" stop-color="#0b0b0c"/></linearGradient></defs><rect width="100%" height="100%" rx="24" fill="url(#bg)" stroke="#29283a"/><text x="38" y="43" fill="#f4f4f6" font-family="Segoe UI,Arial" font-size="22" font-weight="700">GitHub activity · @{USERNAME}</text><text x="{width-38}" y="43" text-anchor="end" fill="#8a8a98" font-family="Segoe UI,Arial" font-size="12">Since {esc(data['since'])}</text><path d="M38 60H{width-38}" stroke="#29283a"/>''']
    if not compact:
        cell=(width-76)/len(metrics)
        for i,(label,value) in enumerate(metrics):
            x=38+i*cell; out.append(f'<g><text x="{x:.1f}" y="127" fill="#f4f4f6" font-family="Segoe UI,Arial" font-size="{39 if i==5 else 49}" font-weight="700">{value:,}</text><text x="{x+1:.1f}" y="153" fill="#a7a7b5" font-family="Segoe UI,Arial" font-size="13">{esc(label)}</text></g>')
            if i: out.append(f'<path d="M{x-13:.1f} 88V165" stroke="#29283a"/>')
        bx,by,bw=40,220,width-80; out.append(f'<text x="40" y="197" fill="#f4f4f6" font-family="Segoe UI,Arial" font-size="16">Repository primary languages</text><rect x="{bx}" y="{by}" width="{bw}" height="13" rx="6" fill="#252531"/>')
        x=bx
        for i,(name,value) in enumerate(top):
            seg=bw*value/total; out.append(f'<rect x="{x:.2f}" y="{by}" width="{max(seg-2,1):.2f}" height="13" rx="5" fill="{colors[i]}"/>'); x+=seg
        for i,(name,value) in enumerate(top):
            x=bx+i*bw/max(len(top),1); out.append(f'<circle cx="{x+5:.1f}" cy="278" r="5" fill="{colors[i]}"/><text x="{x+17:.1f}" y="283" fill="#d1d5df" font-family="Segoe UI,Arial" font-size="14">{esc(name)} · {value}</text>')
        out.append(f'<text x="40" y="326" fill="#777789" font-family="Segoe UI,Arial" font-size="11">{esc(data["comment_metric_note"])}</text>')
    else:
        for i,(label,value) in enumerate(metrics):
            x=36+(i%2)*282; y=112+(i//2)*88; out.append(f'<text x="{x}" y="{y}" fill="#f4f4f6" font-family="Segoe UI,Arial" font-size="43" font-weight="700">{value:,}</text><text x="{x+2}" y="{y+23}" fill="#a7a7b5" font-family="Segoe UI,Arial" font-size="13">{esc(label)}</text>')
        out.append(f'<text x="36" y="525" fill="#777789" font-family="Segoe UI,Arial" font-size="10">{esc(data["comment_metric_note"])}</text>')
    out.append(f'<text x="{width-36}" y="{height-13}" text-anchor="end" fill="#777789" font-family="Segoe UI,Arial" font-size="10">Updated {esc(data["updated"])} · GitHub REST API</text></svg>')
    return ''.join(out)

def main():
    data=collect(); (ROOT/"assets/github-stats.json").write_text(json.dumps(data,indent=2)+"\n")
    (ROOT/"assets/github.svg").write_text(svg(data)+"\n"); (ROOT/"assets/sm/github.svg").write_text(svg(data,True)+"\n")
    print(json.dumps({"updated":data["updated"],"comments_total":data["comments_total"],"breakdown":data["comment_breakdown"]},indent=2))
if __name__=="__main__":
    try: main()
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as exc:
        print(f"GitHub metrics refresh failed: {exc}",file=sys.stderr); raise
