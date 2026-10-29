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

Nothing fancy, and nothing runs on a server:

```
a seed list → a search sweep to find more → scoring that only counts real
UC Berkeley (ignores traps like "Berkeley College" or Berkeley Lab) → rebuild the pages
```

## Running it

```bash
python agent/landing.py     # rebuild the pages
open index.html             # view it
```

That's it.
