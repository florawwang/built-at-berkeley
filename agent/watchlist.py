#!/usr/bin/env python3
"""Builders to watch — the monthly note.

Reads what the campus engine (agent/campus.py) and the hard-signal collector
(agent/signals.py) have accumulated and writes one note a month:

  * Still building   — hackathon winners whose repo is still being pushed
                       90+ days after the event (the signal)
  * Rising           — winners whose repo gained stars or new commits since
                       the last note, before the 90-day mark
  * Became a company — winners now in a YC batch or our roster
  * Berkeley teams   — winners whose project page says Berkeley (intro list)
  * Companies moving — roster companies whose team size / hiring / GitHub
                       changed since the last note

Every line carries its evidence link. Output: data/notes/<YYYY-MM>.json (the
page reads this) and data/notes/<YYYY-MM>.md (to paste anywhere). "New this
month" is computed against the previous note, so the second note onward says
what changed, not just what is.

    python agent/watchlist.py            # writes this month's note if missing
    python agent/watchlist.py --force    # rewrite this month's note
"""

import argparse
import datetime
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import brief    # noqa: E402
import campus   # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOTES_DIR = os.path.join(ROOT, "data", "notes")


def today():
    return datetime.date.today()


# --- Gather -------------------------------------------------------------------------

def load_events():
    evs = []
    for p in glob.glob(os.path.join(campus.CAMPUS_DIR, "*.json")):
        with open(p) as f:
            evs.append(json.load(f))
    return sorted(evs, key=lambda e: e.get("end", ""), reverse=True)


def previous_note(month):
    notes = sorted(glob.glob(os.path.join(NOTES_DIR, "*.json")))
    notes = [n for n in notes if not n.endswith(month + ".json")]
    if not notes:
        return None
    with open(notes[-1]) as f:
        return json.load(f)


def _team(p, ev):
    g = p.get("github") or {}
    return {
        "name": p["name"], "url": p["url"], "event": ev["title"], "event_url": ev["url"],
        "event_end": ev["end"], "snippet": p.get("snippet", ""),
        "repo": g.get("repo"), "repo_url": g.get("url"), "stars": g.get("stars"),
        "last_push": g.get("last_push"), "days_active": p.get("days_active"),
        "company": p.get("company"), "company_candidate": p.get("company_candidate"),
        "berkeley": bool(p.get("berkeley")), "prize": p.get("prize"),
        "score": p["score"]["total"], "team": (p.get("team") or []) + (g.get("team") or []),
    }


def _delta(hist):
    """(stars gained, pushed since) between the first and last snapshot."""
    if len(hist) < 2:
        return 0, False
    a, b = hist[0], hist[-1]
    stars = (b.get("stars") or 0) - (a.get("stars") or 0)
    pushed = bool(b.get("last_push")) and (b.get("last_push") or "") > (a.get("last_push") or "")
    return stars, pushed


def gather(events):
    still, rising, became, berkeley, candidates = [], [], [], [], []
    for ev in events:
        for p in ev.get("projects", []):
            t = _team(p, ev)
            stars, pushed = _delta(ev.get("history", {}).get(p["url"], []))
            t["stars_gained"], t["pushed_recently"] = stars, pushed
            if (t["days_active"] or -1) >= campus.STILL_BUILDING_DAYS:
                still.append(t)
            elif t["repo"] and (stars > 0 or pushed):
                rising.append(t)
            if t["company"]:
                became.append(t)
            elif t["company_candidate"]:
                candidates.append(t)
            if t["berkeley"]:
                berkeley.append(t)
    still.sort(key=lambda t: (-(t["days_active"] or 0), -(t["stars"] or 0)))
    rising.sort(key=lambda t: (-t["stars_gained"], t["last_push"] or ""), reverse=False)
    return {"still_building": still, "rising": rising, "became_company": became,
            "berkeley": berkeley, "candidates": candidates}


def companies_moving():
    """Roster companies whose hard signals changed between first and last snapshot."""
    import signals
    out = []
    for p in glob.glob(os.path.join(signals.SIG_DIR, "*.json")):
        with open(p) as f:
            s = json.load(f)
        h = s.get("history", [])
        if len(h) < 2:
            continue
        a, b = h[0], h[-1]
        changes = []
        if a.get("team_size") != b.get("team_size") and b.get("team_size") is not None:
            changes.append(f"team {a.get('team_size')} → {b.get('team_size')}")
        if a.get("is_hiring") != b.get("is_hiring") and b.get("is_hiring") is not None:
            changes.append("started hiring" if b["is_hiring"] else "stopped hiring")
        if (b.get("stars") or 0) - (a.get("stars") or 0) >= 10:
            changes.append(f"+{(b.get('stars') or 0) - (a.get('stars') or 0)} GitHub stars")
        if changes:
            y = s.get("yc") or {}
            out.append({"name": s["company"], "changes": changes,
                        "url": y.get("yc_url") or y.get("website") or "",
                        "since": a.get("ts", "")[:10]})
    return sorted(out, key=lambda c: c["name"].lower())


# --- Note -----------------------------------------------------------------------------

def build_note(month):
    events = load_events()
    sections = gather(events)
    prev = previous_note(month)
    seen = set()
    if prev:
        for k in ("still_building", "rising", "became_company"):
            seen |= {t["url"] for t in prev["sections"].get(k, [])}
    for k in ("still_building", "rising", "became_company"):
        for t in sections[k]:
            t["new"] = t["url"] not in seen
    return {
        "month": month,
        "generated": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
        "previous": prev["month"] if prev else None,
        "events": [{"title": e["title"], "url": e["url"], "dates": e.get("dates", ""),
                    "winners": len(e.get("projects", [])),
                    "repos": sum(1 for p in e.get("projects", []) if p.get("github"))}
                   for e in events],
        "sections": sections,
        "companies_moving": companies_moving(),
        "still_building_days": campus.STILL_BUILDING_DAYS,
    }


def _line(t):
    bits = [f"**[{t['name']}]({t['url']})** — {t['event']}"]
    if t.get("repo"):
        bits.append(f"[{t['repo']}]({t['repo_url']}) ★{t['stars']} · last push {t['last_push']}")
    if t.get("team"):
        bits.append("by " + ", ".join(f"[{m}](https://github.com/{m})" for m in t["team"][:4]))
    if t.get("days_active") is not None:
        bits.append(f"{t['days_active']}d after the event")
    if t.get("stars_gained"):
        bits.append(f"+{t['stars_gained']} stars since last note")
    if t.get("company"):
        bits.append(f"now **{t['company']}**")
    if t.get("berkeley"):
        bits.append("Berkeley")
    if t.get("new"):
        bits.append("NEW")
    s = " · ".join(bits)
    if t.get("snippet"):
        s += f"\n  _{t['snippet'][:140]}_"
    return "- " + s


def to_markdown(n):
    s = n["sections"]
    L = [f"# Builders to watch — {n['month']}", "",
         f"_Generated {n['generated'][:10]}"
         + (f" · changes vs {n['previous']}" if n["previous"] else " · first note") + "_", "",
         "Events tracked: " + ", ".join(f"[{e['title']}]({e['url']}) ({e['winners']} winners, "
                                        f"{e['repos']} repos)" for e in n["events"]), ""]

    def section(title, items, empty):
        L.extend(["", f"## {title}", ""])
        L.extend([_line(t) for t in items] or [f"_{empty}_"])

    section(f"Still building {n['still_building_days']}+ days later — intro candidates",
            s["still_building"], "nobody yet — the newest events are too recent to judge")
    section("Rising — new commits or stars since the last note", s["rising"],
            "no movement since the last note")
    section("Became a company", s["became_company"], "none verified")
    section("Berkeley teams", s["berkeley"], "no project page mentioned Berkeley")
    if s["candidates"]:
        section("Same name on YC — unverified, check before assuming", s["candidates"], "")
    L.extend(["", "## Berkeley companies moving", ""])
    L.extend([f"- **{c['name']}** — {', '.join(c['changes'])} (since {c['since']})"
              + (f" · [source]({c['url']})" if c["url"] else "")
              for c in n["companies_moving"]] or ["_no signal changes since the last note_"])
    L.extend(["", "## Decisions", "",
              "For each intro candidate: intro'd / passed / watching — mark them on watch.html "
              "(copied into next month's note)."])
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--force", action="store_true", help="rewrite this month's note")
    ap.add_argument("--month", default=today().strftime("%Y-%m"))
    a = ap.parse_args()
    os.makedirs(NOTES_DIR, exist_ok=True)
    jpath = os.path.join(NOTES_DIR, a.month + ".json")
    if os.path.exists(jpath) and not a.force:
        print(f"[watchlist] {a.month} note exists — use --force to rewrite", file=sys.stderr)
        return
    n = build_note(a.month)
    with open(jpath, "w") as f:
        json.dump(n, f, ensure_ascii=False, indent=1)
    with open(os.path.join(NOTES_DIR, a.month + ".md"), "w") as f:
        f.write(to_markdown(n))
    s = n["sections"]
    print(f"[watchlist] {a.month}: {len(s['still_building'])} still building · "
          f"{len(s['rising'])} rising · {len(s['became_company'])} companies · "
          f"{len(s['berkeley'])} Berkeley · {len(n['companies_moving'])} companies moving "
          f"-> data/notes/{a.month}.md", file=sys.stderr)


if __name__ == "__main__":
    main()
