# Agent Workflow Skills

Reusable agent skills and workflow templates for research, growth, browser automation, content, and operational governance.

This repository is the open-source version of a local agent workflow library. Local paths, private emails, service state, browser sessions, logs, and runtime credentials have been removed or replaced with placeholders.

## Skill Groups

| Area | Skills |
| --- | --- |
| Content | `copywriting`, `social-content`, `community-marketing` |
| Growth | `apple-mail-sales`, `company-brain`, `lead-handoff`, `scrapling-lead-search` |
| Research | `market-environment-analysis`, `stock-analysis`, `us-stock-radar`, `xquik-social-research` |
| Tools | `agent-browser`, `find-skills`, `github`, `summarize` |
| Governance | `memory-dream`, `memory-triage`, `search-budget-policy`, `skill-vetter` |

## Use

Each skill is kept in its own directory with a `SKILL.md` entrypoint. Copy the skills you need into your agent runtime, then adapt the local commands and paths to your environment.

For script-backed skills:

```bash
python3 skills/growth/scrapling-lead-search/tools/scrapling_lead_search.py --query "pet supplies distributor Texas direct email"
python3 skills/research/us-stock-radar/scripts/us_stock_radar.py --mode screener --json
```

## Security Boundary

- Do not commit `.env` files, service-account JSON, browser cookies, session tokens, private API keys, or local logs.
- Treat `AUTH_TOKEN`, `CT0`, `BRAVE_API_KEY`, and provider API keys as local-only values.
- Review every third-party skill with `skills/governance/skill-vetter` before installing it.
- Keep company-specific data in a private overlay or a private fork unless it is intended to be public.

## Catalog

See [docs/SKILLS_CATALOG.md](docs/SKILLS_CATALOG.md) for the categorized inventory.

