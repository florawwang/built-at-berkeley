#!/usr/bin/env python3
"""Berkeley-in-P26 watch agent.

One run =  load prior state -> live search sweep -> score & merge ->
           forecast the backlog -> diff vs prior -> persist -> rewrite dashboard.

Usage:
  python agent/sweep.py                 # full run (search + everything)
  python agent/sweep.py --no-search     # re-score/forecast/diff on stored data only
  python agent/sweep.py --reseed        # rebuild companies from batch.py seed
  python agent/sweep.py --backlog N     # also probe N 'founders-not-found' companies
  python agent/sweep.py --scorer regex  # skip Claude even if credentials are set
  python agent/scoring.py               # regex scorer self-test
  python agent/evals.py                 # eval set: regex vs Claude, side by side

Scoring: every snippet goes through the regex scorer (scoring.py). With
--scorer auto (default) and Anthropic credentials configured, Claude then
verifies each Berkeley-ish snippet against skills/berkeley-verification/SKILL.md
(see claude_scorer.py for the guardrails). No credentials = regex only.

Search backend is chosen by env (see search.py): BRAVE_API_KEY > SERPAPI_KEY >
keyless DuckDuckGo fallback. No key still runs; results are just thinner.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import importlib     # noqa: E402
import claude_scorer  # noqa: E402
import scoring        # noqa: E402
import search         # noqa: E402

# Dataset registry: --dataset key -> (module, state file, dashboard file).
DATASETS = {
    "p26": ("batch", "data/state.json", "berkeley_watch.html"),
    "s26": ("batch_s26", "data/state_s26.json", "berkeley_watch_s26.html"),
    "w26": ("batch_w26", "data/state_w26.json", "berkeley_watch_w26.html"),
    "sr006": ("batch_sr006", "data/state_sr006.json", "berkeley_watch_sr006.html"),
    # Curated Berkeley-only accelerator lists (no full-batch dashboard).
    "housefund": ("batch_housefund", "data/state_housefund.json", "berkeley_watch_housefund.html"),
    "skydeck": ("batch_skydeck", "data/state_skydeck.json", "berkeley_watch_skydeck.html"),
}

# Defaults (P26); select_dataset() rebinds these for other batches.
batch = importlib.import_module("batch")
STATE_PATH = os.path.join(ROOT, "data", "state.json")
DASH_PATH = os.path.join(ROOT, "berkeley_watch.html")
DATA_START = "<!--DATA_START-->"
DATA_END = "<!--DATA_END-->"


def select_dataset(key):
    global batch, STATE_PATH, DASH_PATH
    modname, state_rel, dash_rel = DATASETS[key]
    batch = importlib.import_module(modname)
    STATE_PATH = os.path.join(ROOT, state_rel)
    DASH_PATH = os.path.join(ROOT, dash_rel)


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).replace(
        microsecond=0).isoformat()


# --- slots: spread named companies across the 195-tick strip ---------------

def assign_slot(name, taken):
    h = int(hashlib.sha1(name.encode()).hexdigest(), 16)
    slot = (h % batch.BATCH_SIZE) + 1
    while slot in taken:
        slot = (slot % batch.BATCH_SIZE) + 1
    taken.add(slot)
    return slot


# --- state -----------------------------------------------------------------

def blank_company(seed):
    # Attach known UC Berkeley graduation years from the module's YEARS map,
    # so we don't have to hand-edit every founder dict.
    years = getattr(batch, "YEARS", {})
    founders = []
    for f in seed.get("founders", []):
        f = dict(f)
        yr = years.get(f.get("name"))
        if yr:
            f["year"] = yr
        founders.append(f)
    return {
        "name": seed["name"],
        "tier": seed["tier"],
        "score": {"confirmed": 5, "medium": 3, "review": 1, "none": 0}[seed["tier"]],
        "full_team": seed.get("full_team"),
        "cluster": seed.get("cluster", "unknown"),
        "founders": founders,
        "note": seed.get("note", ""),
        "evidence": [],
        "slot": None,
    }


def seed_state():
    taken = set()
    companies = {}
    # Every unique batch company gets a real, named tick (tier 'none' until
    # scored). Alias spellings are dropped so the denominator is honest.
    roster = getattr(batch, "UNIQUE_COMPANIES", None) or batch.ALL_COMPANIES
    for i, name in enumerate(roster):
        companies[name] = {
            "name": name, "tier": "none", "score": 0, "full_team": None,
            "cluster": "unknown", "founders": [], "note": "",
            "evidence": [], "slot": i + 1,  # published order = strip position
        }
    # Overlay the seed companies (confirmed/medium/review + founder detail).
    for s in batch.SEED:
        existing_slot = companies.get(s["name"], {}).get("slot")
        c = blank_company(s)
        c["slot"] = existing_slot or assign_slot(c["name"], taken)
        companies[c["name"]] = c
    return {
        "batch_size": batch.BATCH_SIZE,
        "updated": now_iso(),
        "notes": batch.NOTES,
        "known_false_positives": batch.KNOWN_FALSE_POSITIVES,
        "companies": companies,
        "unattributed_hits": [],
        "forecast": {},
        "history": [{"ts": now_iso(), "event": "seeded from batch.py"}],
    }


def load_state(reseed=False):
    if reseed or not os.path.exists(STATE_PATH):
        return seed_state()
    with open(STATE_PATH) as f:
        return json.load(f)


def save_state(state):
    state["updated"] = now_iso()
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


# --- sweep -----------------------------------------------------------------

def attribute(text, companies):
    """Which known company (if any) does this result mention?"""
    t = text.lower()
    for name in companies:
        # word-boundary match to avoid 'Ara' matching 'parameter' etc.
        if re.search(r"\b" + re.escape(name.lower()) + r"\b", t):
            return name
    return None


def run_sweep(state, backlog=0, score_text=scoring.score_text):
    companies = state["companies"]
    fp = set(n.lower() for n in state.get("known_false_positives", []))

    # order backlog probes after the broad sweep
    names = list(companies) if backlog else None
    if backlog:
        names = names[:backlog]
    queries = search.build_queries(names)

    backend, _ = search.active_backend()
    print(f"Sweep via '{backend}' — {len(queries)} queries")

    seen_urls = set()
    unattributed = []
    hit_count = 0

    for q in queries:
        results = search.search(q, count=10)
        print(f"  {len(results):2d} results  {q}")
        for r in results:
            blob = f"{r.get('title','')} {r.get('snippet','')}"
            tier, score, hits = score_text(blob)
            if tier == "none":
                continue
            hit_count += 1
            name = attribute(blob, companies)
            ev = {"title": r.get("title", ""), "snippet": r.get("snippet", ""),
                  "url": r.get("url", ""), "tier": tier, "score": score,
                  "hits": hits, "ts": now_iso()}
            if name:
                c = companies[name]
                c["tier"] = scoring.merge_tier(c["tier"], tier)
                if not any(e["url"] == ev["url"] and ev["url"] for e in c["evidence"]):
                    c["evidence"].append(ev)
            else:
                if any(f in blob.lower() for f in fp):
                    continue  # known false positive, don't resurface
                key = r.get("url", "") or blob[:80]
                if key in seen_urls:
                    continue
                seen_urls.add(key)
                unattributed.append(ev)

    # keep unattributed list bounded and most-confident first
    unattributed.sort(key=lambda e: -e["score"])
    state["unattributed_hits"] = unattributed[:40]
    print(f"  {hit_count} Berkeley-positive hits; "
          f"{len(unattributed)} unattributed for human review")

    if hit_count == 0 and backend == "duckduckgo":
        print("\n  ⚠  Keyless DuckDuckGo returned nothing — its endpoint challenges\n"
              "     automated requests, so the live sweep can't see results. Set a\n"
              "     search key to actually sweep:  export BRAVE_API_KEY=...  (free tier,\n"
              "     https://brave.com/search/api/ ). Seed data is preserved regardless.")
    return state


# --- forecast --------------------------------------------------------------

def forecast(state):
    """Estimate the TRUE Berkeley count now that the whole batch is swept.

    The confirmed count is an airtight floor. The ceiling is informed by two
    things the sweep can't resolve directly: the review-tier companies whose
    Berkeley signal exists but can't be primary-source verified, and the
    LinkedIn wall — where a YC bio names no school, a founder's Berkeley degree
    is simply invisible to us. We anchor the ceiling on YC's W26 enriched data
    (Berkeley #1 school, 30 founders) scaled to P26.
    """
    companies = state["companies"]
    confirmed = [c for c in companies.values() if c["tier"] == "confirmed"]
    medium = [c for c in companies.values() if c["tier"] == "medium"]
    review = [c for c in companies.values() if c["tier"] == "review"]
    notes = state["notes"]

    floor = len(confirmed)                       # verified, airtight
    plausible = floor + len(medium) + len(review)  # + unverifiable signals

    # W26 benchmark -> companies, when available (YC batches only). ~30 Berkeley
    # founders, assume ~1.4 per Berkeley company, scaled by batch size. Batches
    # without this enriched benchmark (e.g. a16z Speedrun) fall back to plausible.
    w26_founders = notes.get("w26_berkeley_founders")
    if w26_founders:
        w26_companies = round(w26_founders / 1.4)
        ceiling = max(plausible, round(w26_companies * batch.BATCH_SIZE / 199))
    else:
        ceiling = plausible

    state["forecast"] = {
        "confirmed": floor,
        "medium": len(medium),
        "review": len(review),
        "batch_fully_swept": notes.get("batch_fully_swept", False),
        "floor_verified": floor,
        "plausible_with_review": plausible,
        "benchmark_ceiling": ceiling,
        "projected_total_range": [floor, ceiling],
        "method": "floor = primary-source verified; ceiling = W26 Berkeley rate "
                  "(enriched data) scaled to P26. Gap = founders whose Berkeley "
                  "degree is only on LinkedIn, which is auth-walled to the sweep.",
    }
    return state


# --- diff ------------------------------------------------------------------

def diff_states(old, new):
    changes = []
    oc = (old or {}).get("companies", {})
    nc = new["companies"]
    for name, c in nc.items():
        before = oc.get(name)
        if before is None:
            changes.append(f"NEW company tracked: {name} ({c['tier']})")
            continue
        if before["tier"] != c["tier"]:
            changes.append(f"{name}: tier {before['tier']} -> {c['tier']}")
        nb, ob = len(c["evidence"]), len(before.get("evidence", []))
        if nb > ob:
            changes.append(f"{name}: +{nb - ob} evidence snippet(s)")
    if len(new.get("unattributed_hits", [])) > len(old.get("unattributed_hits", []) if old else []):
        changes.append(
            f"{len(new['unattributed_hits'])} unattributed Berkeley hits to triage")
    return changes


# --- dashboard rewrite -----------------------------------------------------

def dashboard_payload(state):
    """Compact JSON the HTML reads to draw itself."""
    comps = []
    for c in state["companies"].values():
        comps.append({
            "name": c["name"], "tier": c["tier"], "slot": c["slot"],
            "cluster": c["cluster"], "full_team": c["full_team"],
            "note": c["note"], "founders": c["founders"],
            "evidence_count": len(c["evidence"]),
        })
    comps.sort(key=lambda c: (["confirmed", "medium", "review"].index(c["tier"])
                              if c["tier"] in ("confirmed", "medium", "review") else 9,
                              c["name"]))
    return {
        "updated": state["updated"],
        "batch_size": state["batch_size"],
        "companies": comps,
        "notes": state["notes"],
        "forecast": state.get("forecast", {}),
        "unattributed_count": len(state.get("unattributed_hits", [])),
    }


def write_dashboard(state):
    if not os.path.exists(DASH_PATH):
        print("  (no berkeley_watch.html yet — skipping dashboard rewrite)")
        return
    with open(DASH_PATH) as f:
        html = f.read()
    payload = json.dumps(dashboard_payload(state), ensure_ascii=False, indent=2)
    block = (f'{DATA_START}\n<script id="berkeley-data" type="application/json">\n'
             f'{payload}\n</script>\n{DATA_END}')
    if DATA_START in html and DATA_END in html:
        html = re.sub(re.escape(DATA_START) + r".*?" + re.escape(DATA_END),
                      lambda _: block, html, flags=re.S)
    else:
        print("  (dashboard markers missing — leaving HTML untouched)")
        return
    with open(DASH_PATH, "w") as f:
        f.write(html)
    print("  dashboard data block updated")


# --- main ------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="p26", choices=list(DATASETS),
                    help="which batch to run (p26 = Spring, s26 = Summer)")
    ap.add_argument("--no-search", action="store_true")
    ap.add_argument("--reseed", action="store_true")
    ap.add_argument("--backlog", type=int, default=0,
                    help="also probe this many companies from the backlog")
    ap.add_argument("--scorer", default="auto", choices=["auto", "regex", "claude"],
                    help="auto = Claude when credentials are set, else regex")
    args = ap.parse_args()

    use_claude = args.scorer == "claude" or (
        args.scorer == "auto" and claude_scorer.available())
    if args.scorer == "claude" and not claude_scorer.available():
        sys.exit("--scorer claude: install the SDK (pip install anthropic) and "
                 "sign in (ant auth login, or set ANTHROPIC_API_KEY)")
    score_text = claude_scorer.score_text if use_claude else scoring.score_text

    select_dataset(args.dataset)
    print(f"Dataset: {args.dataset}  ({batch.BATCH_SIZE} unique companies)")
    print("Scorer: " + (f"regex + Claude ({claude_scorer.MODEL})" if use_claude
                        else "regex"))

    prior = None
    if os.path.exists(STATE_PATH) and not args.reseed:
        with open(STATE_PATH) as f:
            prior = json.load(f)

    state = load_state(reseed=args.reseed)

    if not args.no_search:
        state = run_sweep(state, backlog=args.backlog, score_text=score_text)
        if use_claude:
            s = claude_scorer.stats
            print(f"  Claude: {s['api_calls']} API calls, {s['cache_hits']} cached, "
                  f"{s['prefiltered']} skipped by pre-filter, "
                  f"{s['fallbacks']} fell back to regex")
            if claude_scorer.disabled_reason():
                print(f"  ⚠  Claude scorer stopped mid-run "
                      f"({claude_scorer.disabled_reason()}); remaining snippets "
                      f"were scored by regex only.")

    state = forecast(state)

    changes = diff_states(prior, state)
    if changes:
        state["history"].append({"ts": now_iso(), "event": "; ".join(changes)})
    print("\nChanges this run:")
    for ch in (changes or ["  (none)"]):
        print(f"  - {ch}")

    fc = state["forecast"]
    print(f"\nForecast: {fc['confirmed']} confirmed (verified floor), "
          f"{fc['medium']} medium, {fc['review']} review | full batch swept | "
          f"true count projected {fc['projected_total_range'][0]}-"
          f"{fc['projected_total_range'][1]} "
          f"(LinkedIn-walled founders hidden between floor and ceiling)")

    save_state(state)
    write_dashboard(state)
    print(f"\nState -> {os.path.relpath(STATE_PATH, ROOT)}")


if __name__ == "__main__":
    main()
