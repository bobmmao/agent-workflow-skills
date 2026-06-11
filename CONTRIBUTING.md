# Contributing

Contributions should keep skills reusable and safe to publish.

## Rules

- Do not commit secrets, local credentials, cookies, browser sessions, or personal logs.
- Prefer placeholders such as `operator@example.com`, `~/.openclaw`, and `BRAVE_API_KEY`.
- Keep each skill focused on one workflow.
- Document required binaries, environment variables, and external services in `SKILL.md`.
- For script-backed skills, keep network behavior explicit and avoid hidden side effects.

## Review Checklist

- `rg` finds no real API keys, tokens, passwords, private emails, or local absolute paths.
- Commands are either relative to the repository or clearly marked as examples.
- Skill instructions do not require access to private user data unless that is explicit and local-only.
- Any outbound messaging, file upload, or account-changing action requires user confirmation in the skill instructions.

