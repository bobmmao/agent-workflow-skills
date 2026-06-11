---
name: scrapling-lead-search
description: Stable lead discovery search for research agent using Scrapling with non-Brave-first routing. Primary path uses free Jina/DDG, then Brave web, then RSS fallbacks; quota-limited Brave API is last fallback.
---

# Scrapling Lead Search

Use this skill for B2B lead discovery when Google/DDG are blocked or noisy.

Primary command:

```bash
python3 skills/growth/scrapling-lead-search/tools/scrapling_lead_search.py \
  --query "pet supplies distributor Texas direct email" \
  --max-results 12
```

Behavior:
- Uses free `r.jina.ai + DuckDuckGo Lite` results first (no Brave dependency).
- If that path is blocked, uses Scrapling fetcher to query `https://search.brave.com/search?...`.
- Then tries news RSS fallbacks (`bing news rss`, `google news rss`) when needed.
- Last resort is Brave Search API (if key exists and monthly budget allows).
- Brave API usage is tracked at:
  - `~/.openclaw/shared/leads/brave_api_usage.json`

Flags:
- `--query <text>` required
- `--max-results <n>` default 12
- `--no-api-fallback` disable Brave API fallback
- `--json` print compact JSON only

Output JSON fields:
- `ok`
- `engine` (`brave_web`, `jina_ddg_lite`, `bing_news_rss`, `google_news_rss`, or `brave_api`)
- `results` list of `{url, title}`
- `brave_api_remaining`
- `error` when failed

Notes:
- If you use a proxy, configure it with your local environment or wrapper script.
- Keep queries focused: industry + state + buyer intent.
