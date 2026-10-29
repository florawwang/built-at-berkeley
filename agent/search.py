"""Pluggable web search for the sweep agent.

The agent runs as a standalone scheduled job, so it can't borrow the host's
search tool — it needs its own backend. Priority order, first one configured wins:

  1. Brave Search API   env BRAVE_API_KEY      (free tier, key you own)
  2. SerpAPI            env SERPAPI_KEY         (Google results, paid)
  3. DuckDuckGo HTML    no key                  (best-effort fallback)

All backends return a list of {title, snippet, url}. The scorer only ever sees
snippets/titles — we never store full pages, and we never touch auth-walled
sites (LinkedIn is read only via whatever a public search engine has indexed).

Query design (from the research): the single highest-yield query is
    "(YC P26)" co-founder "Berkeley"
because that token sits in nearly every founder's headline. build_queries()
also emits per-company probes for the "founders not found" backlog.
"""

import json
import os
import ssl
import time
import urllib.parse
import urllib.request

USER_AGENT = "built-at-berkeley/1.0 (research; contact via repo)"
TIMEOUT = 20

# Common system CA bundles, tried in order. Fixes machines (e.g. some macOS
# Pythons behind a corporate proxy) where ssl's default verify path is empty.
_CA_CANDIDATES = [
    "/etc/ssl/cert.pem",                       # macOS / BSD
    "/etc/ssl/certs/ca-certificates.crt",      # Debian/Ubuntu
    "/etc/pki/tls/certs/ca-bundle.crt",        # RHEL/Fedora
]


def _ssl_context():
    # 1) explicit override, 2) certifi if present, 3) known system bundles.
    cafile = os.environ.get("SSL_CERT_FILE")
    if not cafile:
        try:
            import certifi
            cafile = certifi.where()
        except Exception:
            cafile = next((p for p in _CA_CANDIDATES if os.path.exists(p)), None)
    try:
        ctx = ssl.create_default_context(cafile=cafile)
    except Exception:
        ctx = ssl.create_default_context()
    # Opt-in only: for machines behind a TLS-intercepting proxy. Never on by
    # default, and never in CI.
    if os.environ.get("BERKELEY_WATCH_INSECURE_SSL") == "1":
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


_SSL = _ssl_context()


def _http_get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=_SSL) as r:
        return r.read().decode("utf-8", "replace")


# --- Backends --------------------------------------------------------------

def _brave(query, count=10):
    key = os.environ["BRAVE_API_KEY"]
    url = "https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode(
        {"q": query, "count": count}
    )
    raw = _http_get(url, {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "X-Subscription-Token": key,
    })
    data = json.loads(raw)
    out = []
    for item in (data.get("web", {}) or {}).get("results", []):
        out.append({
            "title": item.get("title", ""),
            "snippet": item.get("description", ""),
            "url": item.get("url", ""),
        })
    return out


def _serpapi(query, count=10):
    key = os.environ["SERPAPI_KEY"]
    url = "https://serpapi.com/search.json?" + urllib.parse.urlencode(
        {"q": query, "num": count, "api_key": key, "engine": "google"}
    )
    data = json.loads(_http_get(url))
    out = []
    for item in data.get("organic_results", []):
        out.append({
            "title": item.get("title", ""),
            "snippet": item.get("snippet", ""),
            "url": item.get("link", ""),
        })
    return out


def _ddg_lite(query, count=10):
    # DuckDuckGo's "lite" endpoint (a POST form). The html.duckduckgo.com one
    # now answers scripted requests with a bot challenge; lite still serves
    # plain results, so it is tried first.
    import re
    from html import unescape
    req = urllib.request.Request(
        "https://lite.duckduckgo.com/lite/",
        data=urllib.parse.urlencode({"q": query}).encode(),
        headers={"User-Agent": "Mozilla/5.0 " + USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=_SSL) as r:
        html = r.read().decode("utf-8", "replace")
    if "result-link" not in html and ("challenge" in html or "anomaly" in html
                                      or "<title>\n        DuckDuckGo" in html):
        # Bot challenge after a burst of queries. Raise so search() retries
        # with backoff instead of treating it as "no results".
        raise RuntimeError("duckduckgo rate-limited (bot challenge)")
    links = re.findall(r"<a[^>]*href=\"(.*?)\"[^>]*class='result-link'[^>]*>(.*?)</a>", html, re.S)
    snips = re.findall(r"class='result-snippet'[^>]*>(.*?)</td>", html, re.S)
    out = []
    for i, (href, title) in enumerate(links[:count]):
        snip = snips[i] if i < len(snips) else ""
        out.append({"title": unescape(re.sub(r"<.*?>", "", title)).strip(),
                    "snippet": unescape(re.sub(r"<.*?>", "", snip)).strip(),
                    "url": href})
    return out


def _ddg(query, count=10):
    try:
        res = _ddg_lite(query, count)
        if res:
            return res
    except Exception:
        pass
    # DuckDuckGo's keyless HTML endpoint. Fragile by nature; best-effort.
    import re
    from html import unescape
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    html = _http_get(url)
    out = []
    # Result anchors: <a class="result__a" href="...">title</a>
    for m in re.finditer(r'result__a"[^>]*href="(.*?)".*?>(.*?)</a>', html, re.S):
        href, title = m.group(1), re.sub(r"<.*?>", "", m.group(2))
        out.append({"title": unescape(title).strip(), "snippet": "", "url": href})
        if len(out) >= count:
            break
    # Snippets: <a class="result__snippet">...</a>
    snips = [re.sub(r"<.*?>", "", s) for s in
             re.findall(r'result__snippet"[^>]*>(.*?)</a>', html, re.S)]
    for i, s in enumerate(snips[:len(out)]):
        out[i]["snippet"] = unescape(s).strip()
    return out


def active_backend():
    if os.environ.get("BRAVE_API_KEY"):
        return "brave", _brave
    if os.environ.get("SERPAPI_KEY"):
        return "serpapi", _serpapi
    return "duckduckgo", _ddg


RATE_LIMIT_BACKOFF = 45   # seconds; keyless DuckDuckGo lifts its challenge in about a minute


def search(query, count=10, retries=2):
    name, fn = active_backend()
    last = None
    for attempt in range(retries + 1):
        try:
            return fn(query, count)
        except Exception as e:          # network / parse / rate-limit
            last = e
            wait = RATE_LIMIT_BACKOFF * (attempt + 1) if "rate-limited" in str(e) \
                else 1.5 * (attempt + 1)
            time.sleep(wait)
    print(f"  [search:{name}] failed for {query!r}: {last}")
    return []


# --- Query construction ----------------------------------------------------

HIGH_YIELD = '"(YC P26)" co-founder "Berkeley"'


def build_queries(company_names=None):
    """Return an ordered list of queries.

    Broad sweep first (catches new/unknown founders), then targeted per-company
    probes for the backlog we're trying to burn down.
    """
    queries = [
        HIGH_YIELD,
        '"YC P26" founder "UC Berkeley"',
        '"Spring 2026" "Y Combinator" founder "Berkeley EECS"',
        'site:ycombinator.com P26 Berkeley founder',
    ]
    for name in (company_names or []):
        queries.append(f'"{name}" "YC" founder Berkeley')
    return queries
