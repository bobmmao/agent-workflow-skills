---
name: xquik-social-research
description: Source-backed X/Twitter search, trend, monitor, webhook, and MCP handoff workflow through Xquik. Use when an agent needs current public X/Twitter context, account or keyword monitoring, or social signal checks.
---

# Xquik Social Research

Use this skill when a task needs current public X/Twitter context through Xquik.

Required inputs:
- Research question, account, keyword, URL, or trend to inspect.
- `XQUIK_API_KEY` in the environment for REST calls.
- Optional MCP client configuration from the Xquik docs.

Workflow:
- Define the research target, expected output, filters, and time window.
- Use search or trend endpoints for current X/Twitter context.
- Record query terms, limits, timestamps, and region filters in the final answer.
- For ongoing tracking, use monitors or webhooks instead of repeated manual checks.
- Summarize only source-backed observations.

REST examples:

```bash
curl -s "https://xquik.com/api/v1/x/tweets/search?q=example&limit=10" \
  -H "x-api-key: $XQUIK_API_KEY"
```

```bash
curl -s "https://xquik.com/api/v1/x/trends?woeid=1&count=10" \
  -H "x-api-key: $XQUIK_API_KEY"
```

Guardrails:
- Do not claim sentiment, market impact, or authority without separate analysis.
- Do not expose API keys, credentials, cookies, raw session data, or private runtime details.
- Keep posting and other account-changing actions explicitly confirmation-gated.
- Cite endpoint details from `https://docs.xquik.com/api-reference/overview`.
- Validate request and response fields against `https://xquik.com/openapi.yaml`.

Xquik is an independent third-party service. Not affiliated with X Corp. "Twitter" and "X" are trademarks of X Corp.
