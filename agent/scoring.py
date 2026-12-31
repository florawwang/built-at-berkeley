"""UC Berkeley scoring.

Per spec: score UC BERKELEY ONLY. Haas counts. The following are traps that
must NOT count as a UC Berkeley affiliation:
  - "Berkeley College"        (unrelated college in NJ/NY)
  - "Berkeley Lights"         (a company)
  - "located in Berkeley, CA" (an address, not an education line)
  - "Berkeley Lab" / "LBNL"   (national lab, not the university — treated as
                               ambiguous: it downgrades rather than confirms,
                               because e.g. Madrone's founder was a real
                               master's student whose text also mentioned the lab)

score_text() returns (tier, score, hits) where tier is one of
confirmed / medium / review / none.
"""

import re

# Strong positive signals — an education affiliation to the university itself.
POSITIVE = [
    r"uc berkeley",
    r"u\.?c\.? berkeley",
    r"university of california,?\s+berkeley",
    r"berkeley eecs",
    r"berkeley\s+(?:computer science|cs\b)",
    r"@berkeley\.edu",
    # (?![a-z]) so "Berkeley BART" / "Berkeley basketball" / "Berkeley MSA" don't
    # read as "Berkeley B.A." / "Berkeley M.S." degrees.
    r"berkeley\s+(?:m\.?s\.?|b\.?s\.?|b\.?a\.?|ph\.?d\.?|master'?s|bachelor'?s|undergrad)(?![a-z])",
    r"\bhaas\b",                       # Haas School of Business — counts
    r"cal\s+(?:eecs|berkeley)",
]

# Trap phrases — presence should block a naive "berkeley" substring match.
TRAPS = [
    r"berkeley college",
    r"berkeley lights",
    r"berkeley, ca",                   # address form
    r"berkeley, california",
    r"in berkeley\b",                  # "located in Berkeley"
]

# Ambiguous — mentions the lab, not clearly the university. Downgrades.
AMBIGUOUS = [
    r"berkeley lab",
    r"\blbnl\b",
    r"lawrence berkeley",
]

# A bare "berkeley" with no qualifier: weak, only meaningful near education words.
# Anchored on both sides so short tokens can't match inside other words
# ("cs" in "physics", "ms" in "systems", "bs" in "labs").
EDU_CONTEXT = r"(?<![a-z])(?:stud(?:ied|ying|ent|ents)|degrees?|alum(?:ni|na|nus|s)?|" \
              r"grad(?:uate[ds]?|s)?|major(?:ed|s)?|education|" \
              r"b\.?s\.?|m\.?s\.?|ph\.?d\.?|undergrad(?:uate)?|master(?:'?s)?|" \
              r"bachelor(?:'?s)?|eecs|cs)(?![a-z])"


def _find(patterns, text):
    return [p for p in patterns if re.search(p, text, re.I)]


def score_text(text):
    """Score a blob of text (a search snippet, headline, or bio).

    Returns (tier, score, hits: list[str]).
    """
    if not text:
        return "none", 0, []
    t = text.lower()

    traps = _find(TRAPS, t)
    positives = _find(POSITIVE, t)
    ambiguous = _find(AMBIGUOUS, t)

    score = 0
    hits = []

    for p in positives:
        score += 3
        hits.append(f"+{p}")

    # A bare "berkeley" that sits next to education words but isn't already a
    # strong positive: weak evidence.
    if not positives and re.search(r"\bberkeley\b", t):
        if re.search(EDU_CONTEXT, t):
            score += 1
            hits.append("~berkeley+edu-context")
        # else: a lone "berkeley" with no education context — ignore.

    for p in ambiguous:
        score -= 1
        hits.append(f"?{p}")

    for p in traps:
        # If the ONLY berkeley-ish text is a trap, kill it. If there's also a
        # strong positive, the trap just adds noise (someone can be a Berkeley
        # grad AND live in Berkeley, CA).
        if not positives:
            score -= 3
        hits.append(f"-{p}")

    tier = _tier(score)
    return tier, score, hits


def _tier(score):
    if score >= 3:
        return "confirmed"
    if score == 2:
        return "medium"
    if score == 1:
        return "review"
    return "none"


def merge_tier(current, incoming):
    """Never silently downgrade a human/seed 'confirmed'. Take the max."""
    order = {"none": 0, "review": 1, "medium": 2, "confirmed": 3}
    return current if order[current] >= order[incoming] else incoming


if __name__ == "__main__":
    # Trap / signal self-test — run: python agent/scoring.py
    cases = [
        ("co-founder, UC Berkeley EECS", "confirmed"),
        ("Haas School of Business", "confirmed"),
        ("studied at Berkeley College", "none"),
        ("Berkeley Lights alum", "none"),
        ("startup located in Berkeley, CA", "none"),
        ("researcher at Berkeley Lab", "none"),
        ("MS at UC Berkeley, previously at Berkeley Lab", "confirmed"),
        ("graduated from Berkeley, CS major", "review"),
        ("lives in Berkeley", "none"),
        ("two blocks from the Downtown Berkeley BART station", "none"),
        ("Berkeley startup building robotics systems for labs", "none"),
    ]
    ok = True
    for text, want in cases:
        tier, score, hits = score_text(text)
        flag = "OK " if tier == want else "XX "
        if tier != want:
            ok = False
        print(f"{flag}{tier:9} (want {want:9}) score={score:+d}  {text!r}  {hits}")
    print("\nALL PASS" if ok else "\nFAILURES ABOVE")
