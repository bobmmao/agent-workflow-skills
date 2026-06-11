---
name: search-budget-policy
description: Route web lookups across Brave, Tavily, Scrapling, and DuckDuckGo while conserving paid API quota.
user-invocable: false
---

Use this 4-level search order:

1. Built-in `web_search` (configured provider, currently Scrapling via Brave web/API fallback)
   - Primary path for high-value lookups.
   - Use when source quality and freshness matter.

2. `tavily_search`
   - Secondary path when primary search fails, rate-limits, or has weak recall.
   - Good structured backup for research tasks.
   - If `web_search` already hit a Scrapling provider failure for the same query/error, skip duplicate retries and move to level 2 or 4 as appropriate.

3. `scrapling-lead-search` (no API fallback)
   - Third path for resilient low-cost recovery when provider tools are flaky.
   - General web/news queries should disable the lead-only intent filter:
     `python3 skills/growth/scrapling-lead-search/tools/scrapling_lead_search.py --query "<query>" --max-results 10 --no-api-fallback --skip-intent-filter --json`
   - Lead discovery can keep the original default filter.

4. DuckDuckGo fallback (`ddg-search` / `github-ddgr-search`)
   - Last-resort path only.
   - Use when higher-priority paths are unavailable.

Search budgeting policy:
- Assume paid providers have limited quota and should be preserved.
- Behave conservatively:
  - Do NOT use paid search for simple definitions, translation, rewriting, or summarization.
  - Do NOT repeat nearly identical queries.
  - Reuse prior search results whenever possible.
  - If a path fails once for the same query, move to the next fallback level instead of retry looping.
  - Keep retries bounded (max 3 with short backoff).

When to use built-in `web_search` (primary):
- User explicitly asks to search the web
- User needs the latest/current information
- Official source discovery matters
- Commercial or business research quality matters
- You need authoritative first-pass results

When to use `tavily_search`:
- Primary Scrapling-backed `web_search` failed in this session
- You still need structured API results
- You need a second high-quality source without dropping to DDG yet
- If `web_search` already failed for the same query/error, do not loop; move to the next fallback

When to use `scrapling-lead-search`:
- Provider tools are unstable
- You need resilient lead discovery with minimal paid API burn
- You want low-cost web HTML discovery before API fallback

When to use DDG fallback:
- Primary/Tavily/Scrapling paths all failed
- Query is exploratory/lower-stakes
- You only need rough candidate URLs

`web_fetch` policy:
- Use `web_fetch` only after you already have a target URL from search results or the user gave you a URL.
- Do not fetch many pages speculatively.
- Prefer fetching 1 page first, then expand only if needed.
- Remember: `web_fetch` does plain HTTP fetch and readable extraction, not JavaScript rendering.
- For JS-heavy or login-protected pages, prefer the Browser tool instead.

Response behavior:
- If the answer does not require live web access, answer directly without any search.
- If paid search is not justified, prefer lower-cost fallback or no search.
- If all search methods appear unavailable, stop wasting calls and answer from available context, clearly stating the limitation.
