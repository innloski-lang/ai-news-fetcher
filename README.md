# ai-news-fetcher

Fetch and filter AI news from public RSS feeds, with cross-source dedup and
per-run quotas. No logins, no API keys — it only reads public RSS.

## Sources (configured in `sources.json`)

| Source | Rule |
| --- | --- |
| Google DeepMind blog | Official source, all new items |
| Hugging Face blog | Official source, all new items |
| Hacker News front page | AI-related items only (keyword filter), max 5/run |
| arXiv cs.AI | Strict score filter (institution / open code / applied value), max 2/run |

Add or remove a source by editing `sources.json`; no code changes needed.

## Rules

- **Freshness window:** only items published within the last 72 hours.
- **Per-run quota:** at most 10 items selected per run.
- **Cross-source same-event merge:** the same story from several sources is
  merged into one item before quota allocation, with the official blog as the
  primary source and the others kept in `merged_from`. Merge is decided by
  normalized URL, title-token subset / Jaccard ≥ 0.4, or a shared distinctive
  model/entity name in the title; generic words, vendor names and model-family
  names alone never merge two items, and conflicting version numbers block a
  merge (e.g. Qwen 4 vs Qwen 2.5).
- **Dedup boundary:** `seen.json` only records items that were finally
  selected *and* confirmed imported. Quota-cut candidates and stale items
  never enter it. The script only reads `seen.json` during a run; use
  `--mark-seen` / `--mark-urls` after confirming an import.
- **Full-text backfill:** official-source items with a short/empty RSS summary
  get their article text fetched (readability-lxml, max 8/run); items without
  readable full text are marked RSS-summary-only. The script stores only the
  original title / summary / link / publish time — it never invents scores or
  parameters.

## Usage

```bash
pip install scrapling readability-lxml
python fetch_ai_news.py
```

Each run archives its raw records and selection to
`archive/YYYY-MM-DD/run-HHMMSS.json` and appends a status line to
`fetch_status.log`.

```bash
# after confirming the selected items were imported:
python fetch_ai_news.py --mark-seen archive/2026-12-08/run-081500.json

# mark items found by other means (e.g. news search) as seen:
python fetch_ai_news.py --mark-urls urls.json
# urls.json format: [{"url": ..., "title": ..., "source": ...}, ...]
```

## Tests

```bash
python test_merge.py   # merge-rule regression tests, 9 cases
```

## Requirements

- Python 3.11+
- [Scrapling](https://github.com/D4Vinci/Scrapling) (HTTP fetching)
- readability-lxml (full-text extraction)

## License

MIT — see `LICENSE`.
