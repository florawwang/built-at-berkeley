#!/usr/bin/env python3
"""Eval harness for the UC Berkeley scorer.

Runs every case in evals/cases.json through the regex scorer and, when
credentials are configured, the Claude scorer, and prints them side by side.

  python agent/evals.py                  # regex, plus Claude if a key is set
  python agent/evals.py --scorer regex   # regex only (what CI runs with no key)
  python agent/evals.py --scorer claude  # require Claude; error if unavailable
  python agent/evals.py --no-cache       # ignore data/claude_cache.json

Exit code is 0 only if:
  - regex passes every case not marked llm_only (those are its known misses), and
  - Claude, when it ran, passes every case.
A Claude case that fell back to regex (API error, refusal) counts as a failure,
never a pass.

Also runs offline checks on the guardrails in claude_scorer.py, which need no
API access.
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import claude_scorer  # noqa: E402
import scoring        # noqa: E402

CASES_PATH = os.path.join(ROOT, "evals", "cases.json")


def load_cases():
    with open(CASES_PATH) as f:
        cases = json.load(f)["cases"]
    for c in cases:
        if isinstance(c["want"], str):
            c["want"] = [c["want"]]
    return cases


def guardrail_checks():
    """The parts of the Claude scorer that are plain code. No API needed."""
    g = claude_scorer.apply_guardrails
    v = lambda verdict, conf, quote="": {"verdict": verdict, "confidence": conf,
                                         "evidence_quote": quote, "reasoning": ""}
    text = "B.S. from UC Berkeley, lives in Oakland"
    checks = [
        ("clear verdict passes through",
         g(text, v("affiliated", "high", "B.S. from UC Berkeley"), "confirmed")[0], "confirmed"),
        ("invented quote is capped at review",
         g(text, v("affiliated", "high", "PhD from UC Berkeley"), "confirmed")[0], "review"),
        ("empty quote is capped at review",
         g(text, v("affiliated", "high", ""), "confirmed")[0], "review"),
        ("quote match ignores case and spacing",
         g(text, v("affiliated", "high", "b.s.  from uc berkeley"), "confirmed")[0], "confirmed"),
        ("regex none can rise to review at most",
         g(text, v("affiliated", "high", "B.S. from UC Berkeley"), "none")[0], "review"),
        ("regex review can rise to medium at most",
         g(text, v("affiliated", "high", "B.S. from UC Berkeley"), "review")[0], "medium"),
        ("model can demote a regex confirmed to none",
         g(text, v("not_affiliated", "high"), "confirmed")[0], "none"),
        ("unclear lands in review",
         g(text, v("unclear", "medium"), "confirmed")[0], "review"),
        ("low confidence lands in review",
         g(text, v("affiliated", "low", "B.S. from UC Berkeley"), "confirmed")[0], "review"),
        ("no Berkeley token never reaches the model",
         claude_scorer.judge("graduated from Berklee College of Music")["source"], "prefilter"),
    ]
    ok = True
    print("Guardrail checks (offline)")
    for name, got, want in checks:
        good = got == want
        ok &= good
        print(f"  {'ok  ' if good else 'FAIL'} {name}" + ("" if good else f": got {got}, want {want}"))
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scorer", default="auto", choices=["auto", "regex", "claude"])
    ap.add_argument("--no-cache", action="store_true",
                    help="call the API for every case even if cached")
    args = ap.parse_args()

    use_claude = args.scorer == "claude" or (
        args.scorer == "auto" and claude_scorer.available())
    if args.scorer == "claude" and not claude_scorer.available():
        sys.exit("--scorer claude: install the SDK (pip install anthropic) and "
                 "sign in (ant auth login, or set ANTHROPIC_API_KEY)")
    if args.no_cache:
        claude_scorer._cache = {}

    guards_ok = guardrail_checks()
    cases = load_cases()

    rows, regex_fail, regex_known, claude_fail = [], 0, 0, 0
    for c in cases:
        r_tier = scoring.score_text(c["text"])[0]
        r_ok = r_tier in c["want"]
        if not r_ok:
            if c.get("llm_only"):
                regex_known += 1
            else:
                regex_fail += 1
        j = None
        if use_claude:
            j = claude_scorer.judge(c["text"])
            j["ok"] = j["tier"] in c["want"] and j["source"] != "regex-fallback"
            claude_fail += not j["ok"]
        rows.append((c, r_tier, r_ok, j))

    print(f"\n{'case':24} {'want':17} {'regex':15}" + (" claude" if use_claude else ""))
    for c, r_tier, r_ok, j in rows:
        r_mark = "ok" if r_ok else ("miss*" if c.get("llm_only") else "FAIL")
        line = f"{c['id']:24} {'/'.join(c['want']):17} {r_tier:10}{r_mark:5}"
        if j:
            line += f" {j['tier']:10}{'ok' if j['ok'] else 'FAIL'}"
        print(line)

    if use_claude and claude_scorer.disabled_reason():
        print(f"\nClaude scorer could not run: {claude_scorer.disabled_reason()}")
    elif use_claude:
        failures = [(c, j) for c, _, _, j in rows if not j["ok"]]
        if failures:
            print("\nClaude failures (edit skills/berkeley-verification/SKILL.md, rerun):")
        for c, j in failures:
            print(f"  {c['id']}: {c['text']!r}")
            if j["source"] == "regex-fallback":
                print(f"    no model verdict: {j['fallback']}")
            else:
                print(f"    {j['verdict']}/{j['confidence']} -> {j['tier']}"
                      f"  quote={j['evidence_quote']!r}")
                print(f"    {j['reasoning']}")
                for h in j["hits"]:
                    if h.startswith("claude:") and "/" not in h:
                        print(f"    {h}")

    n = len(cases)
    n_base = sum(1 for c in cases if not c.get("llm_only"))
    print(f"\nregex : {n - regex_fail - regex_known}/{n} "
          f"({n_base - regex_fail}/{n_base} on its own cases, "
          f"{regex_known} known misses marked *)")
    if use_claude:
        s = claude_scorer.stats
        print(f"claude: {n - claude_fail}/{n}  model={claude_scorer.MODEL}  "
              f"api_calls={s['api_calls']} cache_hits={s['cache_hits']} "
              f"prefiltered={s['prefiltered']} fallbacks={s['fallbacks']}")
    else:
        print("claude: not run (no SDK or credentials)")

    failed = (not guards_ok) or regex_fail or (use_claude and claude_fail)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
