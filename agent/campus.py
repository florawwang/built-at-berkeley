#!/usr/bin/env python3
"""Campus signal engine — hackathon winners, and who is still building.

The origin story as a tool: the best early founder signal on a campus is a
team that won a hackathon and then *kept going*. This script, per event:

  1. finds the latest finished edition on Devpost's public hackathon API
     (keyless JSON — the only Devpost endpoint that serves scripts; the
     project galleries themselves refuse non-browser requests, and we don't
     pretend to be one, so winners come from step 2),
  2. finds winning projects through web search (devpost.com project pages
     and organizer / press write-ups — every project keeps its source URL),
  3. looks for the team's GitHub repo: a repo with the project's name created
     within a week of the event (the hackathon repo), then its last push,
  4. flags "still building" when the repo was pushed 90+ days after the
     event, and "became a company" when the project name is in our
     confirmed-company roster or on YC's company list,
  5. scores each team on prize tier, repo, persistence, company, Berkeley.

Every run appends a snapshot per project (last push), so persistence is
measured over time rather than guessed. Output: data/campus/<slug>.json,
rendered by agent/landing.py into campus.html.

    python agent/campus.py                       # the default event list
    python agent/campus.py "Cal Hacks" "LA Hacks"
    python agent/campus.py --import cal-hacks-13-0 winners.json
        # hand-curated winners (a Devpost gallery copied in a browser):
        # [{"name": ..., "url": ..., "prize": "grand|track", "team": [...]}]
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
import brief    # noqa: E402
import search   # noqa: E402
import signals  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAMPUS_DIR = os.path.join(ROOT, "data", "campus")
DEVPOST_API = "https://devpost.com/api/hackathons?search="

# The campus hackathons a Berkeley-focused scout cares about, as Devpost
# search terms. Add a term, get an event.
DEFAULT_EVENTS = ["Cal Hacks", "TreeHacks", "HackMIT", "PennApps", "LA Hacks",
                  "HackHarvard", "HackPrinceton", "Hack the North"]
MAX_PROJECTS = 8        # per event; keeps the keyless GitHub search inside its limit
SEARCH_PAUSE = brief.PAUSE
STILL_BUILDING_DAYS = 90

WEIGHTS = {
    "Grand / overall prize": 3,
    "Track or sponsor prize": 2,
    "Winner (tier unknown)": 1,
    "Hackathon repo found": 1,
    f"Still building {STILL_BUILDING_DAYS}+ days later": 3,
    "Became a company": 3,
    "Berkeley team": 1,
}


def today():
    return datetime.date.today()


# --- 1. Events -----------------------------------------------------------------

_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def _end_date(period):
    """'Oct 23 - 25, 2026' / 'Feb 14 - 15, 2026' / 'Sep 29 - Oct 1, 2025' → date."""
    m = re.search(r"(?:([A-Z][a-z]{2}) )?(\d{1,2}),? (\d{4})\s*$", period or "")
    if not m:
        return None
    mon = m.group(1) or re.match(r"([A-Z][a-z]{2})", period).group(1)
    return datetime.date(int(m.group(3)), _MONTHS[mon], int(m.group(2)))


def discover(term):
    """Latest finished edition of `term` with winners announced, or None."""
    raw = search._http_get(DEVPOST_API + urllib.parse.quote(term),
                           {"User-Agent": search.USER_AGENT, "Accept": "application/json"})
    best = None
    for h in json.loads(raw).get("hackathons", []):
        if term.lower().replace(" ", "") not in h["title"].lower().replace(" ", ""):
            continue
        if h.get("open_state") != "ended" or not h.get("winners_announced"):
            continue
        end = _end_date(h.get("submission_period_dates"))
        if end and (best is None or end > best["end"]):
            best = {"title": h["title"], "url": h["url"], "end": end,
                    "dates": h["submission_period_dates"],
                    "slug": urllib.parse.urlparse(h["url"]).netloc.split(".")[0],
                    "org": h.get("organization_name", ""),
                    "registrations": h.get("registrations_count"),
                    "src": DEVPOST_API + urllib.parse.quote(term)}
    return best


# --- 2. Winners via search -------------------------------------------------------

GRAND = re.compile(r"grand prize|overall|1st place|first place|best overall|winner of", re.I)
TRACK = re.compile(r"track|best use of|sponsor|category|honorable|2nd|3rd|second place|third place", re.I)


def find_winners(ev):
    queries = [
        f'site:devpost.com "{ev["title"]}" winner',
        f'site:{ev["slug"]}.devpost.com',
        f'"{ev["title"]}" winners',
        f'"{ev["title"]}" "grand prize" OR "first place" project',
    ]
    projects, coverage, seen = {}, [], set()
    for q in queries:
        for r in search.search(q, 10):
            u = r["url"].split("?")[0].rstrip("/")
            if u in seen or not u:
                continue
            seen.add(u)
            text = f'{r["title"]} {r["snippet"]}'
            m = re.match(r"https?://devpost\.com/software/([^/]+)", u)
            if m:
                name = re.sub(r"\s*[|\-–]\s*Devpost\s*$", "", r["title"]).strip()
                tier = ("grand" if GRAND.search(text) else
                        "track" if TRACK.search(text) else "unknown")
                projects[u] = {"name": name, "url": u, "slug": m.group(1), "prize": tier,
                               "snippet": r["snippet"][:300],
                               "berkeley": bool(re.search(r"\bberkeley\b", text, re.I)),
                               "team": []}
            elif re.search(r"winner|prize|place", text, re.I):
                coverage.append({"title": r["title"], "url": u, "snippet": r["snippet"][:200]})
        time.sleep(SEARCH_PAUSE)
    ranked = sorted(projects.values(),
                    key=lambda p: {"grand": 0, "track": 1, "unknown": 2}[p["prize"]])
    return ranked[:MAX_PROJECTS], coverage[:10]


# --- 3. GitHub: the hackathon repo and its last push -----------------------------

def hackathon_repo(name, end):
    """A repo named like the project, created within a week of the event.
    The creation-date window is what makes a name match believable."""
    q = re.sub(r"[^\w\s-]", " ", name).strip()
    if len(q) < 3:
        return None
    try:
        items = signals._gh("/search/repositories?" + urllib.parse.urlencode(
            {"q": f"{q} in:name", "sort": "updated", "per_page": 10})).get("items", [])
    except Exception as e:
        print(f"  [github] {name!r}: {e}", file=sys.stderr)
        return None
    finally:
        time.sleep(signals.GH_SEARCH_PAUSE)
    lo, hi = end - datetime.timedelta(days=7), end + datetime.timedelta(days=7)
    want = signals._norm(q)
    for it in items:
        created = datetime.date.fromisoformat(it["created_at"][:10])
        # GitHub's in:name search is a substring match ("Movement" finds
        # "Guild-Movements"); require the repo name to be the project name,
        # allowing an event suffix like "AdSensei-CalHacks".
        rn = signals._norm(it["name"])
        if lo <= created <= hi and (rn == want or (rn.startswith(want) and "hack" in rn)):
            return {"repo": it["full_name"], "url": it["html_url"],
                    "created": created.isoformat(), "stars": it.get("stargazers_count", 0),
                    "last_push": (it.get("pushed_at") or "")[:10],
                    "team": [it["owner"]["login"]]}
    return None


# --- 4 & 5. Flags and score ----------------------------------------------------------

def company_index():
    names = {brief.slug(c["name"]): c["name"] for c in brief.all_confirmed()}
    try:
        yc = signals.yc_index()
    except Exception:
        yc = {}
    return names, yc


_SEASON = {"winter": 1, "spring": 4, "summer": 6, "fall": 9}
_STOP = {"with", "that", "your", "from", "into", "their", "using", "based", "powered",
         "platform", "startup", "company", "agent", "agents", "which", "about", "every"}


def _batch_date(batch):
    m = re.match(r"(Winter|Spring|Summer|Fall) (\d{4})", batch or "")
    return datetime.date(int(m.group(2)), _SEASON[m.group(1).lower()], 1) if m else None


def _words(text):
    return {w for w in re.findall(r"[a-z]{5,}", (text or "").lower()) if w not in _STOP}


def yc_match(p, ev, yc):
    """A YC company this project plausibly became. Name alone is not evidence
    ("Haven", "Iris", "Jarvis" all collide), so it also needs the YC batch to
    be at or after the hackathon and the two descriptions to share words.
    Returns (confirmed_name, candidate_name)."""
    c = yc.get(signals._norm(p["name"]))
    if not c or signals._norm(c["name"]) != signals._norm(p["name"]):
        return None, None            # former-name hits are never accepted
    bd = _batch_date(c.get("batch"))
    if bd and bd < ev["end"] - datetime.timedelta(days=31):
        return None, None            # company predates the hackathon
    shared = _words(p.get("snippet")) & _words(
        (c.get("one_liner") or "") + " " + (c.get("long_description") or ""))
    if len(shared) >= 2:
        return c["name"], None
    return None, c["name"]


def assess(p, ev, roster, yc):
    end = ev["end"]
    hit = []
    hit.append({"grand": "Grand / overall prize", "track": "Track or sponsor prize",
                "unknown": "Winner (tier unknown)"}[p["prize"]])
    gh = p.get("github")
    if gh:
        hit.append("Hackathon repo found")
        if gh.get("last_push"):
            pushed = datetime.date.fromisoformat(gh["last_push"])
            p["days_active"] = (pushed - end).days
            if p["days_active"] >= STILL_BUILDING_DAYS:
                hit.append(f"Still building {STILL_BUILDING_DAYS}+ days later")
    key = brief.slug(p["name"])
    company = roster.get(key)          # our own verified roster: exact slug match
    candidate = None
    if not company:
        company, candidate = yc_match(p, ev, yc)
    p["company"] = company
    p["company_candidate"] = candidate   # same name on YC, unverified — no points
    if company:
        hit.append("Became a company")
    if p.get("berkeley"):
        hit.append("Berkeley team")
    p["score"] = {"total": sum(WEIGHTS[h] for h in hit), "parts": [(h, WEIGHTS[h]) for h in hit]}
    p["matured"] = (today() - end).days >= STILL_BUILDING_DAYS   # old enough to judge
    return p


# --- Persistence --------------------------------------------------------------------

def load_event(slug):
    p = os.path.join(CAMPUS_DIR, slug + ".json")
    if os.path.exists(p):
        with open(p) as f:
            return json.load(f)
    return None


def save_event(ev, projects, coverage):
    os.makedirs(CAMPUS_DIR, exist_ok=True)
    p = os.path.join(CAMPUS_DIR, ev["slug"] + ".json")
    prev = load_event(ev["slug"]) or {}
    ts = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    hist = prev.get("history", {})
    for pr in projects:
        hist.setdefault(pr["url"], []).append({
            "ts": ts, "last_push": (pr.get("github") or {}).get("last_push"),
            "stars": (pr.get("github") or {}).get("stars"), "score": pr["score"]["total"]})
    doc = {**ev, "end": ev["end"].isoformat(), "updated": ts,
           "projects": projects, "coverage": coverage, "history": hist}
    with open(p, "w") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1, default=str)
    return p


def run_event(ev, roster, yc, projects=None):
    """Score and save an event's winners. On a re-run, projects already on
    file (imported or found earlier) are kept and re-checked, and anything
    new from search is added — a weak search day never erases an import."""
    prev = load_event(ev["slug"]) or {}
    known = {p["url"]: p for p in prev.get("projects", [])}
    coverage = prev.get("coverage", [])
    if projects is None:
        found, coverage = find_winners(ev)
        for p in found:
            known.setdefault(p["url"], p)
        projects = list(known.values())
    else:
        for p in projects:   # import: carry over what an earlier run found
            old = known.get(p["url"], {})
            p.setdefault("github", old.get("github"))
            if old.get("repo_checked"):
                p.setdefault("repo_checked", old["repo_checked"])
    for p in projects:
        gh = p.get("github")
        if gh:          # known repo: just refresh its last push (1 cheap call)
            try:
                r = signals._gh("/repos/" + gh["repo"])
                gh["last_push"] = (r.get("pushed_at") or "")[:10]
                gh["stars"] = r.get("stargazers_count", gh.get("stars", 0))
            except Exception:
                pass
        elif (today() - datetime.date.fromisoformat(p.get("repo_checked", "2000-01-01"))).days >= 30:
            # no repo yet: look again at most monthly (keyless GitHub search is slow)
            p["github"] = hackathon_repo(p["name"], ev["end"])
            p["repo_checked"] = today().isoformat()
        assess(p, ev, roster, yc)
    projects.sort(key=lambda p: -p["score"]["total"])
    path = save_event(ev, projects, coverage)
    sb = sum(1 for p in projects if p.get("days_active", -1) >= STILL_BUILDING_DAYS)
    co = sum(1 for p in projects if p.get("company"))
    print(f"{ev['title']:24} {ev['dates']:22} {len(projects)} winners · "
          f"{sum(1 for p in projects if p.get('github'))} repos · {sb} still building · "
          f"{co} became companies", file=sys.stderr)
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("events", nargs="*", help="Devpost search terms (default: the campus list)")
    ap.add_argument("--import", dest="imp", nargs=2, metavar=("SLUG", "FILE"),
                    help="hand-curated winners JSON for a Devpost hackathon slug")
    a = ap.parse_args()
    roster, yc = company_index()

    if a.imp:
        slug, path = a.imp
        ev = load_event(slug)
        if not ev:
            ev = discover(slug.replace("-", " "))
            if not ev:
                sys.exit(f"unknown event {slug!r} — run it once first or check the slug")
        ev["end"] = datetime.date.fromisoformat(str(ev["end"]))
        with open(path) as f:
            projects = [{"prize": "unknown", "team": [], "berkeley": False, "snippet": "",
                         **p, "url": p.get("url", "import:" + brief.slug(p["name"]))}
                        for p in json.load(f)]
        run_event(ev, roster, yc, projects)
        return

    for term in (a.events or DEFAULT_EVENTS):
        try:
            ev = discover(term)
        except Exception as e:
            print(f"[campus] {term}: devpost lookup failed: {e}", file=sys.stderr)
            continue
        if not ev:
            print(f"[campus] {term}: no finished edition with winners on Devpost", file=sys.stderr)
            continue
        run_event(ev, roster, yc)
    print(f"[campus] -> data/campus/ · run agent/landing.py to build campus.html", file=sys.stderr)


if __name__ == "__main__":
    main()
