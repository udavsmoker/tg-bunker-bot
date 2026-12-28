import json
import logging
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from bot.services.shuffle_bag import get_or_create_bag
from database.models import CardCategory, GameSession, GameState, Player
from database.repositories.cards import CardRepository
from database.repositories.game import GameRepository
from database.repositories.player import PlayerRepository

logger = logging.getLogger(__name__)

# Path to card data files - use resolve() for absolute path
CARDS_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "cards"


@dataclass(frozen=True)
class CardDefinition:
    text: str
    minimum_age: int | None = None
    content_warning: bool = False


def _parse_card(data: Any) -> CardDefinition:
    if isinstance(data, str):
        return CardDefinition(text=data)
    if not isinstance(data, dict) or not isinstance(data.get("text"), str):
        raise ValueError("Card must be a string or an object with a text field")

    minimum_age = data.get("minimum_age")
    if minimum_age is not None and (
        isinstance(minimum_age, bool) or not isinstance(minimum_age, int)
    ):
        raise ValueError("Card minimum_age must be an integer")

    content_warning = data.get("content_warning", False)
    if not isinstance(content_warning, bool):
        raise ValueError("Card content_warning must be a boolean")

    return CardDefinition(
        text=data["text"],
        minimum_age=minimum_age,
        content_warning=content_warning,
    )


def load_global_cards(category: str) -> list[CardDefinition]:
    """Load cards from JSON file."""
    file_path = CARDS_DIR / f"{category}.json"
    if not file_path.exists():
        logger.error(f"Card file not found: {file_path}")
        return []
    try:
        with open(file_path, encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, list):
                raise ValueError("Card file must contain a list")
            cards = [_parse_card(card) for card in data]
            logger.debug(f"Loaded {len(cards)} cards from {category}.json")
            return cards
    except Exception as e:
        logger.error(f"Failed to load {file_path}: {e}")
        return []


# Survivor count based on player count
SURVIVOR_TABLE = {
    4: 2,
    5: 2,
    6: 2,
    7: 3,
    8: 3,
    9: 4,
    10: 4,
    11: 5,
    12: 5,
}


def get_survivor_count(player_count: int) -> int:
    """Get bunker capacity (survivors) for given player count."""
    return SURVIVOR_TABLE.get(player_count, max(2, player_count // 2))


def get_kick_allowed_round(player_count: int) -> int:
    """Get the round from which kicking is allowed."""
    if player_count <= 5:
        return 4  # Need more info with fewer players
    return 3


class GameEngine:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.game_repo = GameRepository(session)
        self.player_repo = PlayerRepository(session)
        self.card_repo = CardRepository(session)

    async def get_card_pool(
        self, chat_id: int, category: CardCategory
    ) -> list[CardDefinition]:
        """Get combined card pool: global + custom cards for this chat."""
        # Load global cards
        global_cards = load_global_cards(category.value)

        # Load custom cards for this specific chat
        custom_cards = await self.card_repo.get_by_chat_and_category(
            chat_id, category
        )
        custom_texts = [CardDefinition(text=c.text) for c in custom_cards]

        return global_cards + custom_texts

    async def generate_cataclysm(self, chat_id: int) -> str:
        """Generate a random cataclysm for the game."""
        pool = await self.get_card_pool(chat_id, CardCategory.CATACLYSM)
        if not pool:
            return "Ядерная война уничтожила большую часть человечества"
        bag = get_or_create_bag(chat_id, "cataclysm", pool)
        return bag.draw().text

    async def generate_bunker(self, chat_id: int) -> str:
        """Generate random bunker conditions."""
        pool = await self.get_card_pool(chat_id, CardCategory.BUNKER)
        if not pool:
            return "Стандартный бункер на 1 год, запасы еды и воды ограничены"
        bag = get_or_create_bag(chat_id, "bunker", pool)
        return bag.draw().text

    async def generate_character(
        self, chat_id: int, used_cards: dict[str, set[str]] | None = None
    ) -> dict[str, Any]:
        """Generate a complete character card set for a player.
        
        Args:
            chat_id: Group chat ID for loading card pools.
            used_cards: Dict of {category: set of already assigned values}
                        to avoid duplicates across players in the same game.
        """
        if used_cards is None:
            used_cards = {}
        character: dict[str, Any] = {}

        # Categories to generate with shuffle bags
        categories = [
            ("profession", CardCategory.PROFESSION, "Неизвестно"),
            ("health", CardCategory.HEALTH, "Абсолютно здоров"),
            ("phobia", CardCategory.PHOBIA, "Отсутствует"),
            ("trait", CardCategory.TRAIT, "Обычный человек"),
            ("hobby", CardCategory.HOBBY, "Без хобби"),
            ("baggage", CardCategory.BAGGAGE, "Пустой рюкзак"),
        ]

        for key, category, fallback in categories:
            pool = await self.get_card_pool(chat_id, category)
            if not pool:
                character[key] = fallback
                continue

            bag = get_or_create_bag(chat_id, key, pool)
            excluded = used_cards.get(key, set())
            value = bag.draw(exclude=excluded).text
            character[key] = value
            used_cards.setdefault(key, set()).add(value)

        # Age and Gender (bio - revealed together in round 1)
        character["age"] = random.randint(15, 80)
        character["gender"] = random.choice(["Мужчина", "Женщина"])

        return character

    async def start_game(
        self, game_session_id: int
    ) -> tuple[str, str, list[Player]]:
        """
        Start the game: generate cataclysm, bunker, and character cards.
        Returns (cataclysm, bunker, players_with_cards).
        """
        game = await self.game_repo.get_by_id(game_session_id)
        if not game:
            raise ValueError("Game not found")

        # Generate global scenario
        cataclysm = await self.generate_cataclysm(game.chat_id)
        bunker = await self.generate_bunker(game.chat_id)

        # Update game with scenario
        await self.game_repo.update(
            game_session_id,
            cataclysm=cataclysm,
            bunker_condition=bunker,
            state=GameState.ROUND_REVEAL,
            current_round=1,
        )

        # Generate character cards for all players
        # Track used cards across all players to avoid duplicates
        used_cards: dict[str, set[str]] = {}
        players = await self.player_repo.get_alive_players(game_session_id)

        for player in players:
            character = await self.generate_character(game.chat_id, used_cards)

            await self.player_repo.update(
                player.id,
                character_data=character,
                revealed_cards=[],
                has_revealed_this_round=False,
            )

        # Refresh players with updated data
        players = await self.player_repo.get_alive_players(game_session_id)
        return cataclysm, bunker, players

    async def process_reveal(
        self, player_id: int, card_key: str
    ) -> tuple[str, str]:
        """
        Process a card reveal. Returns (card_key, card_value).
        For 'bio' reveals both gender and age together.
        """
        player = await self.player_repo.get_by_id(player_id)
        if not player:
            raise ValueError("Player not found")

        character_data = player.character_data or {}
        revealed_cards = list(player.revealed_cards or [])

        # Handle bio (gender + age) as single reveal
        if card_key == "bio":
            if "bio" in revealed_cards:
                raise ValueError("Card already revealed")
            gender = character_data.get("gender", "?")
            age = character_data.get("age", "?")
            card_value = f"{gender}, {age} лет"
            revealed_cards.append("bio")
        elif card_key in revealed_cards:
            raise ValueError("Card already revealed")
        else:
            card_value = str(character_data.get(card_key, "Неизвестно"))
            revealed_cards.append(card_key)

        await self.player_repo.update(
            player_id,
            revealed_cards=revealed_cards,
            has_revealed_this_round=True,
        )

        return card_key, card_value

    async def get_unrevealed_cards(self, player_id: int) -> list[str]:
        """Get list of card keys that haven't been revealed yet."""
        player = await self.player_repo.get_by_id(player_id)
        if not player:
            return []

        # Available cards (bio is gender+age combined)
        all_cards = ["profession", "health", "phobia", "trait", "hobby", "baggage"]
        revealed = player.revealed_cards or []
        return [c for c in all_cards if c not in revealed]

    async def check_all_revealed(self, game_session_id: int) -> bool:
        """Check if all alive players have revealed this round."""
        players = await self.player_repo.get_alive_players(game_session_id)
        return all(p.has_revealed_this_round for p in players)

    async def get_pending_reveals(self, game_session_id: int) -> list[Player]:
        """Get list of players who haven't revealed this round."""
        players = await self.player_repo.get_alive_players(game_session_id)
        return [p for p in players if not p.has_revealed_this_round]

    async def advance_to_discussion(self, game_session_id: int) -> None:
        """Move game to discussion phase."""
        await self.game_repo.update(
            game_session_id, state=GameState.ROUND_DISCUSSION
        )

    async def advance_to_voting(self, game_session_id: int) -> None:
        """Move game to voting phase."""
        await self.game_repo.update(game_session_id, state=GameState.VOTING)

    async def advance_to_next_round(self, game_session_id: int) -> int:
        """
        Move to next round. Returns new round number.
        """
        game = await self.game_repo.get_by_id(game_session_id)
        if not game:
            raise ValueError("Game not found")

        new_round = game.current_round + 1

        # Reset reveal flags for all alive players
        players = await self.player_repo.get_alive_players(game_session_id)
        for player in players:
            await self.player_repo.update(
                player.id, has_revealed_this_round=False
            )

        await self.game_repo.update(
            game_session_id,
            current_round=new_round,
            state=GameState.ROUND_REVEAL,
        )

        return new_round

    async def exile_player(self, user_id: int, game_session_id: int) -> bool:
        """Mark a player as exiled. Returns True if successful."""
        player = await self.player_repo.get_by_user_and_game(
            user_id, game_session_id
        )
        if not player:
            return False

        await self.player_repo.update(player.id, is_exiled=True, is_alive=False)
        return True

    async def kick_player(self, user_id: int, game_session_id: int) -> bool:
        """Kick a player (for AFK). Marks them as not alive."""
        player = await self.player_repo.get_by_user_and_game(
            user_id, game_session_id
        )
        if not player:
            return False

        await self.player_repo.update(player.id, is_alive=False)
        return True

    async def force_reveal_for_round(
        self, user_id: int, game_session_id: int
    ) -> Optional[tuple[str, str]]:
        """Force reveal the appropriate card for current round."""
        player = await self.player_repo.get_by_user_and_game(
            user_id, game_session_id
        )
        if not player:
            return None

        game = await self.game_repo.get_by_id(game_session_id)
        if not game:
            return None

        # Round 1: bio, Round 2: profession, Round 3+: random
        if game.current_round == 1:
            card_key = "bio"
        elif game.current_round == 2:
            card_key = "profession"
        else:
            unrevealed = await self.get_unrevealed_cards(player.id)
            if not unrevealed:
                return None
            card_key = random.choice(unrevealed)

        return await self.process_reveal(player.id, card_key)

    async def check_game_end(self, game_session_id: int) -> tuple[bool, str]:
        """
        Check if game should end.
        Returns (is_ended, reason).
        """
        players = await self.player_repo.get_alive_players(game_session_id)
        alive_count = len(players)

        all_players = await self.player_repo.get_all_players(game_session_id)
        original_count = len(all_players)

        # Get survivor count from table
        bunker_capacity = get_survivor_count(original_count)

        if alive_count <= bunker_capacity:
            return True, f"В бункере осталось {alive_count} выживших!"

        if alive_count < 2:
            return True, "Недостаточно игроков для продолжения!"

        return False, ""

    async def end_game(self, game_session_id: int, bot=None) -> None:
        """End the game."""
        from bot.services.phase_manager import cleanup_game_state
        game = await self.game_repo.get_by_id(game_session_id)
        if game and bot:
            for msg_id in (game.lobby_message_id, game.scenario_message_id, game.vote_message_id, game.reveal_message_id):
                if msg_id:
                    try:
                        await bot.unpin_chat_message(chat_id=game.chat_id, message_id=msg_id)
                    except Exception:
                        pass
                
        await self.game_repo.update(game_session_id, state=GameState.GAME_OVER)
        cleanup_game_state(game_session_id)


# Card emoji mapping for consistent visuals
CARD_EMOJI = {
    "bio": "👤",
    "profession": "💼",
    "health": "❤️",
    "phobia": "😨",
    "trait": "🎭",
    "hobby": "🎯",
    "baggage": "🎒",
}

CARD_LABELS = {
    "bio": "Пол/Возраст",
    "profession": "Профессия",
    "health": "Здоровье",
    "phobia": "Фобия",
    "trait": "Черта характера",
    "hobby": "Хобби",
    "baggage": "Багаж",
}


def format_character_card(character: dict, revealed: list[str]) -> str:
    """Format a character card for display in DMs with clear visual styling.
    
    Values are on separate lines with indent for better readability.
    """
    lines = ["🎭 <b>Ваш персонаж</b>", "━━━━━━━━━━━━━━━"]

    def fmt(key: str, value: Any) -> str:
        emoji = CARD_EMOJI.get(key, "📋")
        label = CARD_LABELS.get(key, key)
        is_revealed = key in revealed or (key in ("age", "gender") and "bio" in revealed)
        if is_revealed:
            return f"✅ {emoji} <b>{label}</b>\n      {value}"
        return f"🔒 {emoji} <b>{label}</b>\n      <tg-spoiler>{value}</tg-spoiler>"

    # Bio (gender + age shown together)
    gender = character.get("gender", "?")
    age = character.get("age", "?")
    bio_value = f"{gender}, {age} лет"
    bio_revealed = "bio" in revealed
    if bio_revealed:
        lines.append(f"✅ 👤 <b>Пол/Возраст</b>\n      {bio_value}")
    else:
        lines.append(f"🔒 👤 <b>Пол/Возраст</b>\n      <tg-spoiler>{bio_value}</tg-spoiler>")

    lines.append(fmt("profession", character.get("profession", "?")))
    lines.append(fmt("health", character.get("health", "?")))
    lines.append(fmt("phobia", character.get("phobia", "?")))
    lines.append(fmt("trait", character.get("trait", "?")))
    lines.append(fmt("hobby", character.get("hobby", "?")))
    lines.append(fmt("baggage", character.get("baggage", "?")))

    lines.append("━━━━━━━━━━━━━━━")
    revealed_count = len([r for r in revealed if r != "bio"]) + (1 if "bio" in revealed else 0)
    lines.append(f"📊 Раскрыто: {revealed_count}/7")

    return "\n".join(lines)


def format_revealed_info(player: Player) -> str:
    """Format publicly revealed info about a player for group chat.
    
    Cards are shown in chronological order (order they were revealed).
    The last revealed card is underlined for visibility.
    Each player's info is wrapped in an expandable blockquote.
    """
    if not player.character_data:
        return "Информация недоступна"

    revealed = player.revealed_cards or []
    character = player.character_data

    display_name = f"@{player.username}" if player.username else player.first_name

    if not revealed:
        return f"{display_name}: <i>ещё ничего не раскрыто</i>"

    # Build cards in chronological order (order in revealed list)
    card_lines = []
    last_card = revealed[-1] if revealed else None

    for card_key in revealed:
        emoji = CARD_EMOJI.get(card_key, "📋")
        is_last = card_key == last_card

        if card_key == "bio":
            gender = character.get("gender", "?")
            age = character.get("age", "?")
            value = f"{gender}, {age} лет"
        else:
            value = str(character.get(card_key, "?"))

        if is_last:
            card_lines.append(f"{emoji} <u>{value}</u>")
        else:
            card_lines.append(f"{emoji} {value}")

    inner = "\n".join(card_lines)
    return f"<b>{display_name}</b>\n<blockquote expandable>{inner}</blockquote>"


def format_full_card(player: Player, is_survivor: bool = False) -> str:
    """Format complete character card for game end reveal.
    
    Wrapped in expandable blockquote to keep messages compact.
    """
    if not player.character_data:
        return "Информация недоступна"

    character = player.character_data
    display_name = f"@{player.username}" if player.username else player.first_name

    status = "🏆 ВЫЖИЛ" if is_survivor else "💀 Изгнан"
    gender = character.get("gender", "?")
    age = character.get("age", "?")

    inner_lines = [
        f"👤 {gender}, {age} лет",
        f"💼 {character.get('profession', '?')}",
        f"❤️ {character.get('health', '?')}",
        f"😨 {character.get('phobia', '?')}",
        f"🎭 {character.get('trait', '?')}",
        f"🎯 {character.get('hobby', '?')}",
        f"🎒 {character.get('baggage', '?')}",
    ]
    inner = "\n".join(inner_lines)

    return f"<b>{display_name}</b> — {status}\n<blockquote expandable>{inner}</blockquote>"


def format_game_status(
    current_round: int,
    alive_count: int,
    total_players: int,
    bunker_capacity: int,
) -> str:
    """Format current game status bar."""
    # Estimate total rounds (roughly players - survivors + 2 initial rounds)
    estimated_rounds = total_players - bunker_capacity + 2

    # Simple progress indicator
    to_exile = alive_count - bunker_capacity
    progress = f"{'💀' * (total_players - alive_count)}{'👤' * alive_count}"

    return (
        f"📊 <b>Статус игры</b>\n\n"
        f"🔄 Раунд: {current_round}/~{estimated_rounds}\n"
        f"👥 Живых: {alive_count}/{total_players}\n"
        f"🏠 Мест в бункере: {bunker_capacity}\n"
        f"⚰️ Осталось изгнать: {to_exile}\n\n"
        f"{progress}"
    )
