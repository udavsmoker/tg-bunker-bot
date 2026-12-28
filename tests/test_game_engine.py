"""Tests for GameEngine service."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from bot.services.game_engine import (
    CardDefinition,
    GameEngine,
    format_character_card,
    get_kick_allowed_round,
    get_survivor_count,
    load_global_cards,
)
from bot.services.shuffle_bag import ShuffleBag
from database.models import CardCategory, GameSession, GameState, Player
from database.repositories.game import GameRepository
from database.repositories.player import PlayerRepository


class TestSurvivorCount:
    """Tests for survivor count calculation."""

    def test_4_players_2_survive(self):
        assert get_survivor_count(4) == 2

    def test_6_players_2_survive(self):
        assert get_survivor_count(6) == 2

    def test_7_players_3_survive(self):
        assert get_survivor_count(7) == 3

    def test_10_players_4_survive(self):
        assert get_survivor_count(10) == 4

    def test_12_players_5_survive(self):
        assert get_survivor_count(12) == 5

    def test_unknown_count_fallback(self):
        # Should fallback to half
        result = get_survivor_count(20)
        assert result == 10


class TestKickAllowedRound:
    """Tests for kick allowed round calculation."""

    def test_small_game_needs_more_rounds(self):
        # 4-5 players need more info
        assert get_kick_allowed_round(4) == 4
        assert get_kick_allowed_round(5) == 4

    def test_larger_game_earlier_kick(self):
        # 6+ players can kick earlier
        assert get_kick_allowed_round(6) == 3
        assert get_kick_allowed_round(10) == 3


class TestGlobalCards:
    def test_card_restrictions_are_metadata(self):
        cards = load_global_cards("health")

        age_restricted = next(card for card in cards if card.text == "Бесплодие")
        age_restricted_21 = next(
            card
            for card in cards
            if card.text == "Наркотическая зависимость (в ремиссии)"
        )
        content_warning = next(
            card for card in cards if card.text == "Носитель смертельной инфекции"
        )

        assert age_restricted.minimum_age == 18
        assert age_restricted.content_warning is False
        assert age_restricted_21.minimum_age == 21
        assert content_warning.minimum_age is None
        assert content_warning.content_warning is True
        assert all("[18+]" not in card.text and "[!]" not in card.text for card in cards)

    @pytest.mark.parametrize("category", [category.value for category in CardCategory])
    def test_card_text_has_no_inline_classification(self, category):
        cards = load_global_cards(category)

        assert cards
        assert all(
            not card.text.startswith(("[18+]", "[21+]", "[!]"))
            for card in cards
        )

    def test_shuffle_bag_excludes_used_card_text(self):
        bag = ShuffleBag(
            [
                CardDefinition(text="already used"),
                CardDefinition(text="available"),
            ]
        )

        assert bag.draw(exclude={"already used"}).text == "available"


class TestFormatCharacterCard:
    """Tests for character card formatting."""

    def test_all_hidden(self):
        character = {
            "gender": "Мужчина",
            "age": 30,
            "profession": "Врач",
            "health": "Здоров",
            "phobia": "Нет",
            "trait": "Спокойный",
            "hobby": "Чтение",
            "baggage": "Аптечка",
        }
        result = format_character_card(character, [])
        assert "🔒" in result
        assert "Врач" in result

    def test_bio_revealed(self):
        character = {
            "gender": "Женщина",
            "age": 25,
            "profession": "Учитель",
            "health": "Здоров",
            "phobia": "Нет",
            "trait": "Веселый",
            "hobby": "Танцы",
            "baggage": "Книги",
        }
        result = format_character_card(character, ["bio"])
        # Bio should show checkmark
        assert "✅" in result
        assert "Женщина" in result
        assert "25" in result

    def test_multiple_revealed(self):
        character = {
            "gender": "Мужчина",
            "age": 40,
            "profession": "Инженер",
            "health": "Близорукость",
            "phobia": "Высота",
            "trait": "Умный",
            "hobby": "Шахматы",
            "baggage": "Инструменты",
        }
        result = format_character_card(character, ["bio", "profession", "health"])
        # Count checkmarks - should be 3 revealed sections
        checkmark_count = result.count("✅")
        assert checkmark_count >= 3


@pytest.mark.asyncio
class TestGameEngine:
    """Integration tests for GameEngine."""

    async def test_generate_character(self, db_session: AsyncSession):
        """Test character generation."""
        engine = GameEngine(db_session)
        
        # Use chat_id 0 for testing (no custom cards)
        character = await engine.generate_character(0)
        
        assert "profession" in character
        assert "gender" in character
        assert "age" in character
        assert "health" in character
        assert "phobia" in character
        assert "trait" in character
        assert "hobby" in character
        assert "baggage" in character
        assert all(
            isinstance(character[key], str)
            for key in ("profession", "health", "phobia", "trait", "hobby", "baggage")
        )
        
        # Age should be in valid range
        assert 1 <= character["age"] <= 100

    async def test_get_unrevealed_cards(self, db_session: AsyncSession):
        """Test unrevealed cards calculation."""
        # Create game and player
        game_repo = GameRepository(db_session)
        player_repo = PlayerRepository(db_session)
        
        game = await game_repo.create(
            chat_id=123456,
            creator_user_id=111,
        )
        
        player = await player_repo.create(
            game_session_id=game.id,
            user_id=111,
            username="test",
            first_name="Test",
        )
        
        await player_repo.update(
            player.id,
            character_data={"profession": "Test"},
            revealed_cards=["profession"],
        )
        
        engine = GameEngine(db_session)
        unrevealed = await engine.get_unrevealed_cards(player.id)
        
        assert "profession" not in unrevealed
        assert "health" in unrevealed
        assert "phobia" in unrevealed

    async def test_check_game_end_not_ended(self, db_session: AsyncSession):
        """Test game end check when game should continue."""
        game_repo = GameRepository(db_session)
        player_repo = PlayerRepository(db_session)
        
        game = await game_repo.create(
            chat_id=123456,
            creator_user_id=111,
        )
        
        # Add 4 players (all alive)
        for i in range(4):
            await player_repo.create(
                game_session_id=game.id,
                user_id=100 + i,
                username=f"player{i}",
                first_name=f"Player{i}",
            )
        
        engine = GameEngine(db_session)
        is_ended, reason = await engine.check_game_end(game.id)
        
        # 4 players with 2 survivors needed - should continue
        assert is_ended is False

    async def test_check_game_end_ended(self, db_session: AsyncSession):
        """Test game end check when survivors reached."""
        game_repo = GameRepository(db_session)
        player_repo = PlayerRepository(db_session)
        
        game = await game_repo.create(
            chat_id=123456,
            creator_user_id=111,
        )
        
        # Add 4 players total, but only 2 alive
        for i in range(4):
            player = await player_repo.create(
                game_session_id=game.id,
                user_id=100 + i,
                username=f"player{i}",
                first_name=f"Player{i}",
            )
            if i >= 2:
                await player_repo.update(player.id, is_alive=False, is_exiled=True)
        
        engine = GameEngine(db_session)
        is_ended, reason = await engine.check_game_end(game.id)
        
        # 2 alive out of 4 = game ends (2 survivors needed)
        assert is_ended is True
