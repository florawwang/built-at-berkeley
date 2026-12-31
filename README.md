# Built at Berkeley

A little tool I built to keep track of UC Berkeley founders and builders — who's
starting companies (across YC, a16z Speedrun, The House Fund, SkyDeck) and who's
shipping notable open-source or research work. Basically a searchable list so I
don't lose track of people.

![builders view](assets/screenshot.svg)

<sub>Sample data above — the real list of people is private and not in this repo.</sub>

**Heads up on data:** this repo is just the code. The actual roster (the data
files and the generated HTML pages) is gitignored and stays on my machine —
nothing is published online.

## What's in it

- **Companies** — Berkeley-founded startups, filterable by source, searchable by founder.
- **Builders** — notable Berkeley people (founders, open-source authors, lab folks),
  tagged by lab/accelerator (BAIR, Sky Lab, RISELab, …).

Both have search and a spreadsheet view. Every entry has a source link — I try not
to add anyone I can't verify actually went to Berkeley.

## How it works

Nothing runs on a server. One sweep is:

```
seed list → search sweep → score each snippet → diff against last run →
save → rebuild the pages
```

Scoring is the part that matters, because "Berkeley" shows up in a lot of text
that has nothing to do with the university. It happens in two layers:

1. **Regex** ([agent/scoring.py](agent/scoring.py)) scores every snippet. It only
   counts real UC Berkeley and knows the obvious traps: Berkeley College,
   Berkeley Lights, "located in Berkeley, CA", Berkeley Lab.
2. **Claude** ([agent/claude_scorer.py](agent/claude_scorer.py)) then checks each
   Berkeley-ish snippet against the rules in
   [skills/berkeley-verification/SKILL.md](skills/berkeley-verification/SKILL.md)
   and returns a structured verdict. This catches what regex can't: "Haas" the
   F1 team, a hackathon judge who studied somewhere else, Berkeley City College.

The model doesn't get the last word. It has to quote the words its verdict
rests on, and if that quote isn't literally in the snippet the result is sent to
review. It can throw a snippet out, but it can only raise one a single tier
above what regex gave it. Anything unclear is parked for me to look at. With no
API credentials, the whole thing runs on regex alone.

### Evals

[evals/cases.json](evals/cases.json) is a set of made-up snippets (clear
positives, false-positive traps, one prompt injection) with the tier each should
get. `python agent/evals.py` runs both scorers over it side by side, and
[the workflow](.github/workflows/watch.yml) runs it on every push and weekly.
Regex passes 21 of the 29 cases; the other 8 are its known misses and are the
reason the second layer exists.

## Running it

```bash
python agent/landing.py     # rebuild the pages
open index.html             # view it
```

The Claude layer is optional:

```bash
pip install anthropic
ant auth login              # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
python agent/evals.py       # regex vs Claude on the eval set
python agent/sweep.py       # a sweep, scored by regex + Claude
```
