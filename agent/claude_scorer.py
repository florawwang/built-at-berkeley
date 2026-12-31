"""Claude-backed UC Berkeley scorer. Drop-in for scoring.score_text().

    tier, score, hits = claude_scorer.score_text(snippet)

The regex scorer (scoring.py) still runs first on every snippet. Claude is a
second opinion layered on top of it, with four guardrails:

  1. Pre-filter. A snippet with no Berkeley-ish token never reaches the API.
  2. Evidence gate. Claude must quote the words its verdict rests on. If that
     quote is not literally in the snippet, the verdict is capped at 'review'.
  3. One-tier cap. Claude can demote freely (that is how traps get removed) but
     can promote at most one tier above the regex result, so a snippet regex
     scored 'none' can never jump straight to 'confirmed' on the model's say-so.
  4. Fail closed. No credentials, a refusal, an API error or malformed output
     all fall back to the regex tier and say so in `hits`.

The rules Claude follows live in skills/berkeley-verification/SKILL.md, not here.
Results are cached in data/claude_cache.json keyed by model + rules + snippet,
so a re-run of the same sweep costs nothing.

Env:  CLAUDE_MODEL   override the model (default claude-opus-5-6)
"""

import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import scoring  # noqa: E402

MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-6")
SKILL_PATH = os.path.join(ROOT, "skills", "berkeley-verification", "SKILL.md")
CACHE_PATH = os.path.join(ROOT, "data", "claude_cache.json")

ORDER = ["none", "review", "medium", "confirmed"]
PREFILTER = re.compile(r"berkeley|\bhaas\b|\bcal\b|\blbnl\b", re.I)

VERDICTS = ("affiliated", "not_affiliated", "unclear")
CONFIDENCES = ("high", "medium", "low")
SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "confidence": {"type": "string", "enum": list(CONFIDENCES)},
        "evidence_quote": {"type": "string"},
        "reasoning": {"type": "string"},
    },
    "required": ["verdict", "confidence", "evidence_quote", "reasoning"],
    "additionalProperties": False,
}

stats = {"api_calls": 0, "cache_hits": 0, "prefiltered": 0, "fallbacks": 0}

_client = None
_disabled = None      # set to a reason string once the API is known unusable
_skill = None
_cache = None


# --- setup -----------------------------------------------------------------

def available():
    """True when the SDK is installed and some credential is configured."""
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    if any(os.environ.get(k) for k in
           ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")):
        return True
    # `ant auth login` profile
    return os.path.isdir(os.path.expanduser("~/.config/anthropic"))


def load_skill():
    """The verification rules, minus the YAML frontmatter."""
    global _skill
    if _skill is None:
        with open(SKILL_PATH) as f:
            text = f.read()
        if text.startswith("---"):
            text = text.split("---", 2)[2]
        _skill = text.strip()
    return _skill


def _load_cache():
    global _cache
    if _cache is None:
        try:
            with open(CACHE_PATH) as f:
                _cache = json.load(f)
        except (OSError, ValueError):
            _cache = {}
    return _cache


def _save_cache():
    os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
    tmp = CACHE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(_cache, f, indent=1, ensure_ascii=False)
    os.replace(tmp, CACHE_PATH)


def _cache_key(text):
    h = hashlib.sha256()
    for part in (MODEL, load_skill(), text):
        h.update(part.encode())
        h.update(b"\0")
    return h.hexdigest()


# --- the model call --------------------------------------------------------

def _ask_claude(text):
    """One structured-output call. Returns (verdict dict, None) or (None, reason)."""
    global _client, _disabled
    import anthropic

    if _client is None:
        _client = anthropic.Anthropic()

    try:
        resp = _client.beta.messages.create(
            model=MODEL,
            max_tokens=2048,
            system=load_skill(),
            messages=[{"role": "user",
                       "content": f"<snippet>\n{text}\n</snippet>"}],
            output_config={
                "effort": "low",
                "format": {"type": "json_schema", "schema": SCHEMA},
            },
            # If a safety classifier declines the request, the API re-runs it
            # on a fallback model inside the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
        _disabled = f"auth: {e.message}"
        return None, _disabled
    except anthropic.RateLimitError:
        return None, "rate-limited"
    except anthropic.APIStatusError as e:
        if e.status_code == 400:
            # Same request shape every time, so it will keep failing.
            _disabled = f"bad request: {e.message}"
            return None, _disabled
        return None, f"api {e.status_code}"
    except anthropic.APIConnectionError:
        return None, "network"

    stats["api_calls"] += 1
    if resp.stop_reason != "end_turn":      # refusal, max_tokens, schema failure
        return None, f"stop_reason={resp.stop_reason}"
    raw = next((b.text for b in reversed(resp.content) if b.type == "text"), "")
    try:
        out = json.loads(raw)
    except ValueError:
        return None, "unparseable output"
    if (not isinstance(out, dict)
            or out.get("verdict") not in VERDICTS
            or out.get("confidence") not in CONFIDENCES
            or not isinstance(out.get("evidence_quote"), str)
            or not isinstance(out.get("reasoning"), str)):
        return None, "output failed validation"
    return out, None


# --- guardrails ------------------------------------------------------------

def _norm(s):
    return re.sub(r"\s+", " ", s).strip().lower()


def quote_in_source(quote, text):
    q = _norm(quote)
    return bool(q) and q in _norm(text)


def verdict_tier(verdict, confidence):
    if verdict == "not_affiliated":
        return "none"
    if verdict == "unclear" or confidence == "low":
        return "review"
    return "confirmed" if confidence == "high" else "medium"


def apply_guardrails(text, out, regex_tier):
    """Model verdict -> final tier. Pure function, tested without the API."""
    notes = []
    tier = verdict_tier(out["verdict"], out["confidence"])

    if (out["verdict"] == "affiliated"
            and not quote_in_source(out["evidence_quote"], text)):
        notes.append("claude:quote-not-in-source")
        tier = min(tier, "review", key=ORDER.index)

    ceiling = ORDER[min(ORDER.index(regex_tier) + 1, len(ORDER) - 1)]
    if ORDER.index(tier) > ORDER.index(ceiling):
        notes.append(f"claude:capped {tier}->{ceiling}")
        tier = ceiling
    return tier, notes


# --- public API ------------------------------------------------------------

def judge(text):
    """Full detail for one snippet. Used by the eval harness.

    Returns {tier, score, hits, source, regex_tier, verdict?, confidence?,
             evidence_quote?, reasoning?, fallback?}
    where source is 'prefilter' | 'claude' | 'cache' | 'regex-fallback'.
    """
    regex_tier, regex_score, regex_hits = scoring.score_text(text)
    base = {"tier": regex_tier, "score": regex_score, "hits": list(regex_hits),
            "regex_tier": regex_tier}

    if not text or not PREFILTER.search(text):
        stats["prefiltered"] += 1
        return dict(base, source="prefilter")

    cache = _load_cache()
    key = _cache_key(text)
    out, source = cache.get(key), "cache"
    if out is not None:
        stats["cache_hits"] += 1
    else:
        reason = _disabled
        if reason is None:
            out, reason = _ask_claude(text)
        if out is None:
            stats["fallbacks"] += 1
            return dict(base, source="regex-fallback", fallback=reason,
                        hits=base["hits"] + [f"claude:fallback({reason})"])
        source = "claude"
        cache[key] = out
        _save_cache()

    tier, notes = apply_guardrails(text, out, regex_tier)
    hits = list(regex_hits) + [f"claude:{out['verdict']}/{out['confidence']}"] + notes
    if out["evidence_quote"]:
        hits.append(f'quote:"{out["evidence_quote"]}"')
    return dict(base, tier=tier, score=ORDER.index(tier), hits=hits,
                source=source, **out)


def score_text(text):
    """Same signature as scoring.score_text: (tier, score, hits)."""
    r = judge(text)
    return r["tier"], r["score"], r["hits"]


def disabled_reason():
    return _disabled


if __name__ == "__main__":
    # python agent/claude_scorer.py "co-founder, UC Berkeley EECS"
    for arg in sys.argv[1:]:
        print(json.dumps(judge(arg), indent=2, ensure_ascii=False))
