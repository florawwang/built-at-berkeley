#!/usr/bin/env python3
"""Hard signals — the traction numbers you can measure, not read about.

Two free, keyless sources:

  * YC's open-source company list (yc-oss.github.io): website, one-liner,
    team size, hiring flag, launch date, status and tags for every YC company.
  * GitHub: the company's org, found by matching its website domain to the
    org's `blog` field (a name match alone is not accepted — too many
    "Harbor"s). Then stars, repos and last push across its public repos.

Every run appends a snapshot to data/signals/<slug>.json, so team size and
stars become series — a team going 2 → 6 or a repo gaining 400 stars in a
month is the signal, not the number itself.

    python agent/signals.py            # all confirmed companies
    python agent/signals.py "Editpep"  # one
    python agent/landing.py            # show them

Companies outside YC with no sourced website get no GitHub lookup — nothing
is guessed.
"""

import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import brief   # noqa: E402  (find_company / all_confirmed / slug)
import search  # noqa: E402  (_http_get with the CA fix)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIG_DIR = os.path.join(ROOT, "data", "signals")
YC_OSS = "https://yc-oss.github.io/api/companies/all.json"
GH_SEARCH_PAUSE = 6.5     # keyless GitHub search: 10 req/min


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _domain(url):
    host = urllib.parse.urlparse(url if "://" in (url or "") else "https://" + (url or "")).netloc
    return re.sub(r"^www\.", "", host.lower())


# --- YC ------------------------------------------------------------------------

_YC = None


def yc_index():
    global _YC
    if _YC is None:
        rows = json.loads(search._http_get(YC_OSS))
        _YC = {}
        for c in rows:
            for n in [c["name"]] + list(c.get("former_names") or []):
                _YC.setdefault(_norm(n), c)
    return _YC


def yc_lookup(name):
    c = yc_index().get(_norm(name))
    if not c:
        return None
    launched = c.get("launched_at")
    return {
        "website": c.get("website") or "",
        "one_liner": c.get("one_liner") or "",
        "team_size": c.get("team_size"),
        "is_hiring": bool(c.get("isHiring")),
        "status": c.get("status") or "",
        "batch": c.get("batch") or "",
        "tags": c.get("tags") or [],
        "industry": c.get("industry") or "",
        "launched": datetime.datetime.fromtimestamp(
            launched, datetime.timezone.utc).date().isoformat() if launched else "",
        "yc_url": c.get("url") or "",
        "src": YC_OSS,
    }


# --- GitHub --------------------------------------------------------------------

def _gh(path):
    return json.loads(search._http_get("https://api.github.com" + path, {
        "User-Agent": search.USER_AGENT, "Accept": "application/vnd.github+json",
        **({"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]}
           if os.environ.get("GITHUB_TOKEN") else {}),
    }))


def gh_lookup(name, website):
    """The company's GitHub org, accepted only when the org's website matches
    the company's domain. Returns None rather than a guess."""
    dom = _domain(website)
    if not dom:
        return None
    try:
        found = _gh("/search/users?" + urllib.parse.urlencode(
            {"q": f"{name} type:org", "per_page": 5})).get("items", [])
    except Exception as e:
        print(f"  [github] search failed for {name!r}: {e}", file=sys.stderr)
        return None
    time.sleep(GH_SEARCH_PAUSE)
    for it in found:
        try:
            org = _gh(f"/orgs/{it['login']}")
        except Exception:
            continue
        if _domain(org.get("blog") or "") != dom:
            continue
        repos = _gh(f"/orgs/{it['login']}/repos?per_page=100&sort=pushed")
        pub = [r for r in repos if not r.get("fork")]
        return {
            "org": it["login"],
            "url": org.get("html_url"),
            "public_repos": len(pub),
            "stars": sum(r.get("stargazers_count", 0) for r in pub),
            "top_repo": max(pub, key=lambda r: r.get("stargazers_count", 0))["name"] if pub else "",
            "last_push": max((r.get("pushed_at") or "" for r in pub), default="")[:10],
        }
    return None


# --- Snapshots -------------------------------------------------------------------

def collect(name, website=""):
    yc = yc_lookup(name)
    website = website or (yc or {}).get("website", "")
    gh = gh_lookup(name, website) if website else None
    ts = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    snap = {"ts": ts,
            "team_size": (yc or {}).get("team_size"),
            "is_hiring": (yc or {}).get("is_hiring"),
            "stars": (gh or {}).get("stars"),
            "last_push": (gh or {}).get("last_push")}
    return {"company": name, "updated": ts, "yc": yc, "github": gh, "snapshot": snap}


def save(sig):
    os.makedirs(SIG_DIR, exist_ok=True)
    p = os.path.join(SIG_DIR, brief.slug(sig["company"]) + ".json")
    hist = []
    if os.path.exists(p):
        with open(p) as f:
            hist = json.load(f).get("history", [])
    sig["history"] = hist + [sig.pop("snapshot")]
    with open(p, "w") as f:
        json.dump(sig, f, ensure_ascii=False, indent=1)
    return p


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("company", nargs="?")
    ap.add_argument("--website", default="", help="for non-YC companies")
    a = ap.parse_args()
    targets = ([a.company] if a.company
               else [c["name"] for c in brief.all_confirmed()])
    yc_n = gh_n = 0
    for name in targets:
        sig = collect(name, a.website)
        yc_n += bool(sig["yc"])
        gh_n += bool(sig["github"])
        y, g = sig["yc"], sig["github"]
        print(f"{name:28} yc={'team ' + str(y['team_size']) + (' hiring' if y['is_hiring'] else '') if y else '—':14} "
              f"gh={(g['org'] + ' ★' + str(g['stars'])) if g else '—'}", file=sys.stderr)
        save(sig)
    print(f"[signals] {len(targets)} companies · {yc_n} on YC · {gh_n} GitHub orgs matched "
          f"-> data/signals/", file=sys.stderr)


if __name__ == "__main__":
    main()
