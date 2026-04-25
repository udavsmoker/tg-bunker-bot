---
applyTo: "bot/**/*.py,database/**/*.py,alembic/**/*.py"
description: "Use when editing bunker-bot Python code. Enforce aiogram-style handler layering, repository/service separation, and safe config/env handling."
---

# Bunker Bot Python Conventions

Follow these rules when implementing or changing Python code in this repository.

## Architecture and boundaries

- Keep Telegram update handling in `bot/handlers/` only.
- Keep keyboard markup construction in `bot/keyboards/` only.
- Keep middleware behavior in `bot/middlewares/` only.
- Keep business/game logic in `bot/services/` only.
- Keep DB table definitions in `database/models.py`.
- Keep persistence access in `database/repositories/`; avoid raw SQLAlchemy session usage from handlers.
- Handlers should orchestrate calls to services/repositories and formatting of replies, but not own game logic.

## Data and configuration safety

- Read configuration from environment variables via the existing config module pattern; do not hardcode secrets or tokens.
- Treat `.env.example` as the source of expected env keys and update it when introducing new required variables.
- Use clear, explicit names for env keys and keep defaults safe.

## Style and change discipline

- Prefer minimal, targeted edits over broad refactors.
- Preserve existing public function signatures unless change is required by the task.
- Keep imports organized and avoid introducing unused dependencies.
- Add concise comments only when logic is non-obvious.

## Quality checks after edits

- Run relevant tests if present.
- If no tests exist for changed behavior, add targeted tests when practical.
- Run lint/type checks when configured before finalizing substantial changes.
