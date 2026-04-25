# Bunker Bot

A Telegram bot for playing the social deduction game "Bunker".

## Description

This bot orchestrates the "Bunker" tabletop game directly via Telegram. Gameplay occurs simultaneously in a group chat (for public announcements and events) and in direct messages with the bot (for private cards, decision-making, and secret voting).

## Features

- Group chat game session orchestration.
- Deep link integration for seamless player onboarding.
- Dynamic character card generation (profession, health, phobia, trait, hobby, baggage).
- Custom group-specific deck building and card additions.
- Secret voting system via direct messages.
- Action cards support (spy, exchange, expose, etc.).
- Administrative controls to handle AFK (Away From Keyboard) players.

## Installation

```bash
# Clone the repository
git clone https://github.com/udavsmoker/tg-bunker-bot.git
cd tg-bunker-bot

# Create a virtual environment
python3 -m venv venv
source venv/bin/activate  # Linux/macOS
# or: venv\Scripts\activate  # Windows

# Install dependencies
pip install -e .

# Setup environment variables
cp .env.example .env
# Edit the .env file and specify your BOT_TOKEN (from @BotFather)
```

## Running the Bot

```bash
source venv/bin/activate
python -m bot.main
```

## Available Commands

### Group Commands
- `/game` — Create a new game in the group chat.
- `/add_card <category> <text>` — Add a custom card to the group's deck.
- `/cards` — Display all custom cards created by the group.
- `/cancel` — Cancel the current active game (Creator only).

### Card Categories
Supported categories: `profession`, `health`, `phobia`, `trait`, `hobby`, `baggage`, `cataclysm`, `bunker`, `action`.

## Game Rules

1. **Lobby**: The creator initiates the game using `/game`. Players join by clicking the participation button.
2. **Round 1**: All players are required to reveal their profession (no voting occurs in this round).
3. **Subsequent Rounds**:
   - Each player reveals one characteristic of their choice.
   - Discussion phase (2 minutes).
   - Secret voting phase.
   - The player with the most votes is exiled from the bunker.
4. **Victory Condition**: The game concludes when the target number of survivors is reached.

## Project Structure

```text
tg-bunker-bot/
├── bot/
│   ├── main.py           # Entry point
│   ├── config.py         # Configuration settings
│   ├── handlers/         # Telegram command and event handlers
│   ├── keyboards/        # Inline and reply keyboards
│   ├── services/         # Core business logic and game engine
│   └── middlewares/      # Aiogram middlewares
├── database/
│   ├── models.py         # SQLAlchemy database models
│   └── repositories/     # Database CRUD operations
├── data/cards/           # JSON files containing default cards
└── tests/                # Test suite
```

## Tech Stack

- Python 3.11+
- aiogram 3.x
- SQLAlchemy 2.0 (async)
- SQLite / PostgreSQL
- pydantic-settings

## License

MIT License
