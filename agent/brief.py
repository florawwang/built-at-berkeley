#!/usr/bin/env python3
"""Company brief — founder backgrounds + market, pulled up in one command.

Think "VC case interview prep": for a company, run a fixed set of searches
(team, company/traction, market, competition), pull out hard signals
(funding amounts, prior employers, market-size figures) and keep every one
next to the URL it came from. Nothing is inferred or invented — a signal
with no source isn't shown.

    python agent/brief.py "Editpep"            # one company (DB or not)
    python agent/brief.py "Acme" --founders "Jane Doe,John Roe" --about "AI for freight"
    python agent/brief.py --all                # every confirmed company in data/
    python agent/landing.py                    # bake briefs into all.html

Briefs are written to data/briefs/<slug>.json (gitignored — private) and
printed as markdown. Needs BRAVE_API_KEY (free) or SERPAPI_KEY for real
results; keyless DuckDuckGo usually gets a bot challenge.
"""

import argparse
import datetime
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import search  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BRIEF_DIR = os.path.join(ROOT, "data", "briefs")

PER_QUERY = 6
# Brave free tier is 1 req/s. Keyless DuckDuckGo throws a bot challenge after
# a burst, so it gets a slower cadence (search.py backs off on the challenge).
PAUSE = 1.1 if (os.environ.get("BRAVE_API_KEY") or os.environ.get("SERPAPI_KEY")) else 4.0


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "company"


# --- Looking up what the database already knows ------------------------------

def find_company(name):
    """Return the stored record for `name` from any data/state_*.json, or None."""
    want = name.strip().lower()
    for p in sorted(glob.glob(os.path.join(ROOT, "data", "state*.json"))):
        with open(p) as f:
            st = json.load(f)
        for c in st.get("companies", {}).values():
            if c.get("name", "").lower() == want:
                return c
    return None


def all_confirmed():
    out = []
    for p in sorted(glob.glob(os.path.join(ROOT, "data", "state*.json"))):
        with open(p) as f:
            st = json.load(f)
        out += [c for c in st.get("companies", {}).values() if c.get("tier") == "confirmed"]
    return out


def about_from_note(note):
    """The product one-liner hiding in a note — the sentences that aren't
    founder bios or batch labels ("Peptides that deliver CRISPR enzymes…")."""
    keep = []
    # Don't split after a one-letter abbreviation ("B.A.", "Ph.D."), so
    # "B.A. Computer Science." doesn't yield a stray "Computer Science."
    for s in re.split(r"(?<!\b[A-Z])\.\s+", note or ""):
        s = s.strip()
        if not s or "Berkeley" in s or "—" in s or "Batch" in s or len(s.split()) < 4:
            continue
        keep.append(s if s.endswith(".") else s + ".")
    return " ".join(keep)


# --- Queries ------------------------------------------------------------------

def build_plan(company, founders, about, cluster):
    topic = about or (cluster if cluster and cluster != "unknown" else "")
    plan = {"team": [], "company": [], "market": [], "competition": []}
    for f in founders:
        plan["team"] += [
            f'"{f}" "{company}"',
            f'"{f}" linkedin {company}',
            f'"{f}" previously OR formerly OR "ex-" engineer OR founder',
        ]
    plan["company"] += [
        f'"{company}" startup {topic}'.strip(),
        f'"{company}" raises OR funding OR seed OR "pre-seed" OR "Series A"',
        f'"{company}" customers OR launch OR revenue',
    ]
    if topic:
        plan["market"] += [
            f"{topic} market size billion",
            f"{topic} market growth CAGR",
            f"{topic} industry trends 2026",
        ]
        plan["competition"] += [
            f"{topic} startups",
            f"{topic} companies funding 2026",
        ]
    plan["competition"].append(f'"{company}" competitors OR alternatives')
    # What users say in public — the diligence step that reads sentiment, not
    # the deck. Only forums and review sites, so a hit means a real user.
    plan["sentiment"] = [
        f'"{company}" site:reddit.com OR site:news.ycombinator.com',
        f'"{company}" review OR "we tried" OR "switched to" {topic}'.strip(),
        f'"{company}" site:producthunt.com OR site:g2.com OR site:trustpilot.com',
    ]
    return plan


# --- Signal extraction (regex only — every hit keeps its source) ---------------

MONEY = re.compile(
    r"(?:raise[sd]?|raising|funding|round|seed|series [a-d]|backed)[^.]{0,60}?"
    r"(\$\s?\d+(?:\.\d+)?\s?(?:million|billion|[mb])\b)"
    r"|(\$\s?\d+(?:\.\d+)?\s?(?:million|[m])\b)[^.]{0,40}?(?:seed|round|raise|funding|series)",
    re.I)
MARKET = re.compile(
    r"\$\s?\d+(?:\.\d+)?\s?(?:billion|trillion|bn|b)\b[^.]{0,60}?(?:by|in)\s20\d\d"
    r"|(?:CAGR|compound annual growth rate)[^.]{0,40}?\d+(?:\.\d+)?\s?%"
    r"|\d+(?:\.\d+)?\s?%\s?(?:CAGR|compound annual growth rate)",
    re.I)
PRIOR = re.compile(
    r"\b(?:ex-|formerly (?:at|of)\s|previously (?:at|worked at|led)\s|"
    r"former\s(?:\w+\s){0,2}at\s)([A-Z][\w&.\-]+(?:\s[A-Z][\w&.\-]+){0,2})")
INVESTOR = re.compile(
    r"(?:led by|backed by|participation from|investors include)\s+"
    r"([A-Z][\w&.\-]+(?:\s[A-Z][\w&.\-]+){0,3})")


def _signals(text, pattern, group=None):
    out = []
    for m in pattern.finditer(text):
        if group:
            val = m.group(group)
        else:   # first matched group, or the whole match for group-less patterns
            val = next((g for g in m.groups() if g), m.group(0))
        val = val.strip(" ,;.")
        if val and val not in out:
            out.append(val)
    return out


def extract(results, company, founders):
    sig = {"funding": [], "investors": [], "prior_roles": [], "market_figures": []}
    seen = set()

    def add(kind, val, r, who=None):
        key = (kind, val.lower(), who)
        if key in seen:
            return
        seen.add(key)
        item = {"value": val, "url": r["url"], "title": r["title"]}
        if who:
            item["founder"] = who
        sig[kind].append(item)

    for sec, rs in results.items():
        for r in rs:
            text = f'{r["title"]}. {r["snippet"]}'
            low = text.lower()
            if sec in ("company", "team") and company.lower() in low:
                for v in _signals(text, MONEY):
                    add("funding", v, r)
                for v in _signals(text, INVESTOR, 1):
                    add("investors", v, r)
            if sec == "team":
                for f in founders:
                    if f.split()[0].lower() in low:
                        for v in _signals(text, PRIOR, 1):
                            add("prior_roles", v, r, f)
            if sec == "market":
                for v in _signals(text, MARKET):
                    add("market_figures", v, r)
    return sig


# --- The brief ------------------------------------------------------------------

def make_brief(company, founders=None, about="", verbose=True):
    rec = find_company(company) or {}
    name = rec.get("name", company)
    founders = founders or [f["name"] for f in rec.get("founders", []) if f.get("name")]
    about = about or about_from_note(rec.get("note", ""))
    cluster = rec.get("cluster", "")
    plan = build_plan(name, founders, about, cluster)

    backend, _ = search.active_backend()
    if verbose:
        print(f"[brief] {name} · {sum(map(len, plan.values()))} searches via {backend}",
              file=sys.stderr)
    results = {}
    for sec, queries in plan.items():
        hits, urls = [], set()
        for q in queries:
            for r in search.search(q, PER_QUERY):
                if r["url"] and r["url"] not in urls:
                    urls.add(r["url"])
                    hits.append({**r, "q": q})
            time.sleep(PAUSE)
        results[sec] = hits

    return {
        "company": name,
        "founders": founders,
        "about": about,
        "cluster": cluster,
        "backend": backend,
        "generated": datetime.datetime.now(datetime.timezone.utc)
                     .replace(microsecond=0).isoformat(),
        "signals": extract(results, name, founders),
        "results": results,
    }


SECTION_TITLES = [("team", "Team"), ("company", "Company & traction"),
                  ("market", "Market"), ("competition", "Competition"),
                  ("sentiment", "Customer sentiment")]


def to_markdown(b):
    s = b["signals"]
    L = [f"# {b['company']}", ""]
    if b["about"]:
        L += [f"_{b['about']}_", ""]
    L += [f"Founders: {', '.join(b['founders']) or '—'}  ",
          f"Generated {b['generated']} via {b['backend']}"]
    ch = b.get("changes")
    if ch:
        L += ["", f"## Since last brief ({ch['since'][:10]})"]
        items = [(k, s) for k, v in ch["new"].items() for s in v]
        L += [f"- NEW {k.replace('_', ' ')}: {s.get('founder', '') + ' — ' if s.get('founder') else ''}"
              f"{s['value']} — {s['url']}" for k, s in items] or ["- nothing new"]
    L += ["", "## Key signals"]
    for kind, label in [("funding", "Funding"), ("investors", "Investors"),
                        ("prior_roles", "Prior roles"), ("market_figures", "Market figures")]:
        items = s.get(kind, [])
        if not items:
            L.append(f"- **{label}:** none found")
            continue
        for it in items[:6]:
            who = f"{it['founder']}: " if it.get("founder") else ""
            L.append(f"- **{label}:** {who}{it['value']} — [{it['title'][:60]}]({it['url']})")
    for key, title in SECTION_TITLES:
        L += ["", f"## {title}"]
        rs = b["results"].get(key, [])
        if not rs:
            L.append("- no results")
        for r in rs[:8]:
            snip = f" — {r['snippet'][:180]}" if r["snippet"] else ""
            L.append(f"- [{r['title'][:90]}]({r['url']}){snip}")
    L += ["", "## Diligence checklist"] + [f"- [ ] {q}" for q in DILIGENCE]
    return "\n".join(L)


# The diligence pass an associate runs on a live deal — architecture through
# unit economics — as questions, so a brief ends as a checklist, not a feed.
DILIGENCE = [
    "Team — why these founders? Founder–market fit, unfair insight, prior exits?",
    "Product & architecture — what is actually built, what is a wrapper, what is defensible?",
    "Customer use cases — who uses it today and for what? Talk to two of them.",
    "GTM motion — PLG, sales-led, partner? What does the pipeline look like?",
    "Cohort data — retention / expansion by signup cohort; is usage compounding?",
    "Unit economics — gross margin, CAC payback, inference cost per user.",
    "Market — bottom-up TAM (# customers × ACV); why now?",
    "Competitive landscape — incumbents, adjacent startups, and why this one wins.",
    "Customer sentiment — what do forums, reviews and churned users say?",
    "Deal — round size, valuation, cap table cleanliness, pro rata.",
    "Risks — what has to be true for a 100× outcome? What kills it?",
]


SIGNAL_KINDS = ("funding", "investors", "prior_roles", "market_figures")


def diff_signals(prev, cur):
    """What a re-run surfaced that the previous brief didn't — the signals
    that are new since `prev`. A traction change (new round, new investor)
    says more than any single snapshot."""
    new = {}
    for kind in SIGNAL_KINDS:
        seen = {(s["value"].lower(), s.get("founder")) for s in prev.get("signals", {}).get(kind, [])}
        fresh = [s for s in cur.get("signals", {}).get(kind, [])
                 if (s["value"].lower(), s.get("founder")) not in seen]
        if fresh:
            new[kind] = fresh
    return {"since": prev.get("generated", ""), "new": new,
            "result_count": sum(map(len, cur.get("results", {}).values()))}


def save(b):
    """Write the brief, keeping the run history: `changes` is the diff against
    the previous run (if any) and `history` is one line per run."""
    os.makedirs(BRIEF_DIR, exist_ok=True)
    p = os.path.join(BRIEF_DIR, slug(b["company"]) + ".json")
    prev = None
    if os.path.exists(p):
        with open(p) as f:
            prev = json.load(f)
    if prev:
        b["changes"] = diff_signals(prev, b)
    b["history"] = (prev.get("history", []) if prev else []) + [{
        "generated": b["generated"],
        "counts": {k: len(b["signals"].get(k, [])) for k in SIGNAL_KINDS},
        "new": sum(len(v) for v in b.get("changes", {}).get("new", {}).values()),
    }]
    with open(p, "w") as f:
        json.dump(b, f, ensure_ascii=False, indent=1)
    return p


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("company", nargs="?", help="company name (in the DB or not)")
    ap.add_argument("--founders", default="", help="comma-separated, overrides DB")
    ap.add_argument("--about", default="", help="one-line product description")
    ap.add_argument("--all", action="store_true", help="brief every confirmed company")
    ap.add_argument("--skip-existing", action="store_true", help="with --all")
    a = ap.parse_args()

    if search.active_backend()[0] == "duckduckgo":
        print("[brief] no BRAVE_API_KEY / SERPAPI_KEY — DuckDuckGo often blocks "
              "scripted queries, so results may be empty.", file=sys.stderr)

    if a.all:
        for c in all_confirmed():
            if a.skip_existing and os.path.exists(
                    os.path.join(BRIEF_DIR, slug(c["name"]) + ".json")):
                continue
            print(f"  -> {save(make_brief(c['name']))}", file=sys.stderr)
        return
    if not a.company:
        ap.error("give a company name or --all")
    founders = [x.strip() for x in a.founders.split(",") if x.strip()]
    b = make_brief(a.company, founders, a.about)
    path = save(b)
    print(to_markdown(b))
    print(f"\n[brief] saved {os.path.relpath(path, ROOT)} — run agent/landing.py "
          f"to show it on all.html", file=sys.stderr)


if __name__ == "__main__":
    main()
