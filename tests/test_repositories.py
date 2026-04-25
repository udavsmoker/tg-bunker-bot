"""Tests for repositories."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import CardCategory, GameState
from database.repositories.cards import CardRepository
from database.repositories.game import GameRepository
from database.repositories.player import PlayerRepository
from database.repositories.stats import StatsRepository, format_user_stats, format_leaderboard


@pytest.mark.asyncio
class TestGameRepository:
    """Tests for GameRepository."""

    async def test_create_game(self, db_session: AsyncSession):
        """Test creating a game."""
        repo = GameRepository(db_session)
        
        game = await repo.create(
            chat_id=123456,
            creator_user_id=111,
        )
        
        assert game.id is not None
        assert game.chat_id == 123456
        assert game.creator_user_id == 111
        assert game.state == GameState.LOBBY

    async def test_get_by_id(self, db_session: AsyncSession):
        """Test getting game by ID."""
        repo = GameRepository(db_session)
        
        game = await repo.create(chat_id=123, creator_user_id=111)
        retrieved = await repo.get_by_id(game.id)
        
        assert retrieved is not None
        assert retrieved.id == game.id

    async def test_get_active_by_chat(self, db_session: AsyncSession):
        """Test getting active game by chat ID."""
        repo = GameRepository(db_session)
        
        # Create active game
        game = await repo.create(chat_id=123, creator_user_id=111)
        
        active = await repo.get_active_by_chat(123)
        assert active is not None
        assert active.id == game.id
        
        # Finish the game
        await repo.update(game.id, state=GameState.GAME_OVER)
        
        active = await repo.get_active_by_chat(123)
        assert active is None

    async def test_update(self, db_session: AsyncSession):
        """Test updating game fields."""
        repo = GameRepository(db_session)
        
        game = await repo.create(chat_id=123, creator_user_id=111)
        await repo.update(game.id, state=GameState.VOTING, current_round=5)
        
        updated = await repo.get_by_id(game.id)
        assert updated.state == GameState.VOTING
        assert updated.current_round == 5


@pytest.mark.asyncio
class TestPlayerRepository:
    """Tests for PlayerRepository."""

    async def test_create_player(self, db_session: AsyncSession):
        """Test creating a player."""
        game_repo = GameRepository(db_session)
        player_repo = PlayerRepository(db_session)
        
        game = await game_repo.create(chat_id=123, creator_user_id=111)
        player = await player_repo.create(
            game_session_id=game.id,
            user_id=222,
            username="testuser",
            first_name="Test",
        )
        
        assert player.id is not None
        assert player.user_id == 222
        assert player.username == "testuser"
        assert player.is_alive is True

    async def test_get_alive_players(self, db_session: AsyncSession):
        """Test getting alive players."""
        game_repo = GameRepository(db_session)
        player_repo = PlayerRepository(db_session)
        
        game = await game_repo.create(chat_id=123, creator_user_id=111)
        
        # Create 3 players, exile 1
        p1 = await player_repo.create(game.id, 100, "p1", "P1")
        p2 = await player_repo.create(game.id, 101, "p2", "P2")
        p3 = await player_repo.create(game.id, 102, "p3", "P3")
        
        await player_repo.update(p2.id, is_alive=False, is_exiled=True)
        
        alive = await player_repo.get_alive_players(game.id)
        assert len(alive) == 2
        alive_ids = {p.user_id for p in alive}
        assert 100 in alive_ids
        assert 102 in alive_ids
        assert 101 not in alive_ids

    async def test_get_by_user_and_game(self, db_session: AsyncSession):
        """Test getting player by user and game."""
        game_repo = GameRepository(db_session)
        player_repo = PlayerRepository(db_session)
        
        game = await game_repo.create(chat_id=123, creator_user_id=111)
        player = await player_repo.create(game.id, 222, "test", "Test")
        
        found = await player_repo.get_by_user_and_game(222, game.id)
        assert found is not None
        assert found.id == player.id
        
        not_found = await player_repo.get_by_user_and_game(999, game.id)
        assert not_found is None


@pytest.mark.asyncio
class TestCardRepository:
    """Tests for CardRepository."""

    async def test_add_custom_card(self, db_session: AsyncSession):
        """Test adding a custom card."""
        repo = CardRepository(db_session)
        
        card = await repo.add_custom_card(
            chat_id=123,
            category=CardCategory.PROFESSION,
            text="Космонавт",
            created_by_user_id=111,
        )
        
        assert card is not None
        assert card.text == "Космонавт"
        assert card.category == CardCategory.PROFESSION

    async def test_add_duplicate_card(self, db_session: AsyncSession):
        """Test that duplicate cards are rejected."""
        repo = CardRepository(db_session)
        
        await repo.add_custom_card(123, CardCategory.PROFESSION, "Пилот", 111)
        duplicate = await repo.add_custom_card(123, CardCategory.PROFESSION, "Пилот", 111)
        
        assert duplicate is None

    async def test_get_by_chat_and_category(self, db_session: AsyncSession):
        """Test getting cards by chat and category."""
        repo = CardRepository(db_session)
        
        await repo.add_custom_card(123, CardCategory.PROFESSION, "Доктор", 111)
        await repo.add_custom_card(123, CardCategory.PROFESSION, "Инженер", 111)
        await repo.add_custom_card(123, CardCategory.HEALTH, "Здоров", 111)
        
        professions = await repo.get_by_chat_and_category(123, CardCategory.PROFESSION)
        assert len(professions) == 2
        
        health = await repo.get_by_chat_and_category(123, CardCategory.HEALTH)
        assert len(health) == 1


@pytest.mark.asyncio
class TestStatsRepository:
    """Tests for StatsRepository."""

    async def test_get_or_create(self, db_session: AsyncSession):
        """Test getting or creating stats."""
        repo = StatsRepository(db_session)
        
        stats = await repo.get_or_create(user_id=111, username="test", first_name="Test")
        
        assert stats is not None
        assert stats.user_id == 111
        assert stats.games_played == 0

    async def test_record_game_played(self, db_session: AsyncSession):
        """Test recording a game played."""
        repo = StatsRepository(db_session)
        
        await repo.get_or_create(user_id=111, username="test", first_name="Test")
        await repo.record_game_played(111)
        
        stats = await repo.get_by_user(111)
        assert stats.games_played == 1

    async def test_record_game_won(self, db_session: AsyncSession):
        """Test recording a win."""
        repo = StatsRepository(db_session)
        
        await repo.get_or_create(user_id=111, username="test", first_name="Test")
        await repo.record_game_won(111)
        
        stats = await repo.get_by_user(111)
        assert stats.games_won == 1

    async def test_get_top_players(self, db_session: AsyncSession):
        """Test getting top players."""
        repo = StatsRepository(db_session)
        
        # Create players with different win counts
        for i in range(5):
            await repo.get_or_create(user_id=100 + i, first_name=f"Player{i}")
            await repo.record_game_played(100 + i)
            for _ in range(i):
                await repo.record_game_won(100 + i)
        
        top = await repo.get_top_players(limit=3)
        
        assert len(top) == 3
        # Should be sorted by wins descending
        assert top[0].games_won >= top[1].games_won >= top[2].games_won


class TestStatsFormatting:
    """Tests for stats formatting functions."""

    def test_format_user_stats(self):
        """Test formatting user stats."""
        from database.models import UserStats
        
        stats = UserStats(
            user_id=111,
            username="test",
            first_name="Test",
            games_played=10,
            games_won=5,
            games_survived=7,
            times_exiled=3,
            rounds_survived_total=45,
        )
        
        result = format_user_stats(stats)
        
        assert "10" in result  # games played
        assert "5" in result   # games won
        assert "50" in result  # win rate (50%)
        assert "7" in result   # survived

    def test_format_leaderboard_empty(self):
        """Test formatting empty leaderboard."""
        result = format_leaderboard([])
        assert "Пока нет данных" in result
