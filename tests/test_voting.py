"""Tests for VotingService."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from bot.services.voting import VotingService
from database.models import GameSession, GameState, Player
from database.repositories.cards import VoteRepository
from database.repositories.game import GameRepository
from database.repositories.player import PlayerRepository


@pytest.mark.asyncio
class TestVotingService:
    """Tests for VotingService."""

    async def _create_game_with_players(
        self, db_session: AsyncSession, player_count: int = 4
    ) -> tuple[GameSession, list[Player]]:
        """Helper to create a game with players."""
        game_repo = GameRepository(db_session)
        player_repo = PlayerRepository(db_session)
        
        game = await game_repo.create(
            chat_id=123456,
            creator_user_id=100,
        )
        await game_repo.update(game.id, state=GameState.VOTING, current_round=3)
        
        players = []
        for i in range(player_count):
            player = await player_repo.create(
                game_session_id=game.id,
                user_id=100 + i,
                username=f"player{i}",
                first_name=f"Player{i}",
            )
            players.append(player)
        
        return game, players

    async def test_record_vote(self, db_session: AsyncSession):
        """Test recording a vote."""
        game, players = await self._create_game_with_players(db_session)
        voting_service = VotingService(db_session)
        
        success = await voting_service.record_vote(
            game.id, 3, players[0].user_id, players[1].user_id
        )
        
        assert success is True

    async def test_record_duplicate_vote(self, db_session: AsyncSession):
        """Test that duplicate votes are rejected."""
        game, players = await self._create_game_with_players(db_session)
        voting_service = VotingService(db_session)
        
        # First vote
        await voting_service.record_vote(
            game.id, 3, players[0].user_id, players[1].user_id
        )
        
        # Duplicate vote should fail
        success = await voting_service.record_vote(
            game.id, 3, players[0].user_id, players[2].user_id
        )
        
        assert success is False

    async def test_has_voted(self, db_session: AsyncSession):
        """Test checking if player has voted."""
        game, players = await self._create_game_with_players(db_session)
        voting_service = VotingService(db_session)
        
        # Before voting
        has_voted = await voting_service.has_voted(game.id, 3, players[0].user_id)
        assert has_voted is False
        
        # After voting
        await voting_service.record_vote(
            game.id, 3, players[0].user_id, players[1].user_id
        )
        has_voted = await voting_service.has_voted(game.id, 3, players[0].user_id)
        assert has_voted is True

    async def test_check_all_voted(self, db_session: AsyncSession):
        """Test checking if all players have voted."""
        game, players = await self._create_game_with_players(db_session, player_count=3)
        voting_service = VotingService(db_session)
        
        # Not all voted yet
        all_voted = await voting_service.check_all_voted(game.id, 3)
        assert all_voted is False
        
        # All vote
        for i, player in enumerate(players):
            target = players[(i + 1) % len(players)]
            await voting_service.record_vote(
                game.id, 3, player.user_id, target.user_id
            )
        
        all_voted = await voting_service.check_all_voted(game.id, 3)
        assert all_voted is True

    async def test_determine_exiled_clear_winner(self, db_session: AsyncSession):
        """Test determining exiled player with clear winner."""
        game, players = await self._create_game_with_players(db_session, player_count=4)
        voting_service = VotingService(db_session)
        
        # 3 votes against player 1, 1 vote against player 2
        await voting_service.record_vote(game.id, 3, players[0].user_id, players[1].user_id)
        await voting_service.record_vote(game.id, 3, players[2].user_id, players[1].user_id)
        await voting_service.record_vote(game.id, 3, players[3].user_id, players[1].user_id)
        await voting_service.record_vote(game.id, 3, players[1].user_id, players[2].user_id)
        
        result = await voting_service.determine_exiled(game.id, 3)
        
        assert result is not None
        exiled_player, vote_count, was_random = result
        assert exiled_player.user_id == players[1].user_id
        assert vote_count == 3
        assert was_random is False

    async def test_determine_exiled_tie_random(self, db_session: AsyncSession):
        """Test determining exiled player with tie (random choice)."""
        game, players = await self._create_game_with_players(db_session, player_count=4)
        voting_service = VotingService(db_session)
        
        # 2 votes each for player 1 and player 2
        await voting_service.record_vote(game.id, 3, players[0].user_id, players[1].user_id)
        await voting_service.record_vote(game.id, 3, players[3].user_id, players[1].user_id)
        await voting_service.record_vote(game.id, 3, players[1].user_id, players[2].user_id)
        await voting_service.record_vote(game.id, 3, players[2].user_id, players[2].user_id)
        
        result = await voting_service.determine_exiled(game.id, 3)
        
        assert result is not None
        exiled_player, vote_count, was_random = result
        assert exiled_player.user_id in [players[1].user_id, players[2].user_id]
        assert vote_count == 2
        assert was_random is True

    async def test_get_votable_players_excludes_voter(self, db_session: AsyncSession):
        """Test that votable players excludes the voter."""
        game, players = await self._create_game_with_players(db_session, player_count=4)
        voting_service = VotingService(db_session)
        
        votable = await voting_service.get_votable_players(
            game.id, exclude_user_id=players[0].user_id
        )
        
        assert len(votable) == 3
        voter_ids = [p.user_id for p in votable]
        assert players[0].user_id not in voter_ids

    async def test_get_tied_players(self, db_session: AsyncSession):
        """Test getting tied players."""
        game, players = await self._create_game_with_players(db_session, player_count=4)
        voting_service = VotingService(db_session)
        
        # Create a tie
        await voting_service.record_vote(game.id, 3, players[0].user_id, players[1].user_id)
        await voting_service.record_vote(game.id, 3, players[1].user_id, players[2].user_id)
        await voting_service.record_vote(game.id, 3, players[2].user_id, players[1].user_id)
        await voting_service.record_vote(game.id, 3, players[3].user_id, players[2].user_id)
        
        tied = await voting_service.get_tied_players(game.id, 3)
        
        assert len(tied) == 2
        tied_ids = {p.user_id for p in tied}
        assert players[1].user_id in tied_ids
        assert players[2].user_id in tied_ids
