import random
from collections import Counter
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Player
from database.repositories.cards import VoteRepository
from database.repositories.game import GameRepository
from database.repositories.player import PlayerRepository


class VotingService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.vote_repo = VoteRepository(session)
        self.game_repo = GameRepository(session)
        self.player_repo = PlayerRepository(session)

    async def record_vote(
        self,
        game_session_id: int,
        round_number: int,
        voter_user_id: int,
        target_user_id: int,
    ) -> bool:
        """
        Record a vote. Returns True if successful, False if already voted.
        """
        vote = await self.vote_repo.record_vote(
            game_session_id, round_number, voter_user_id, target_user_id
        )
        return vote is not None

    async def has_voted(
        self, game_session_id: int, round_number: int, voter_user_id: int
    ) -> bool:
        """Check if a player has already voted this round."""
        return await self.vote_repo.has_voted(
            game_session_id, round_number, voter_user_id
        )

    async def get_voters_count(
        self, game_session_id: int, round_number: int
    ) -> int:
        """Get the number of players who have voted."""
        return await self.vote_repo.count_votes_for_round(
            game_session_id, round_number
        )

    async def get_expected_voters_count(self, game_session_id: int) -> int:
        """Get the number of alive players who should vote."""
        players = await self.player_repo.get_alive_players(game_session_id)
        return len(players)

    async def check_all_voted(
        self, game_session_id: int, round_number: int
    ) -> bool:
        """Check if all alive players have voted."""
        voted_count = await self.get_voters_count(game_session_id, round_number)
        expected_count = await self.get_expected_voters_count(game_session_id)
        return voted_count >= expected_count

    async def get_pending_voters(
        self, game_session_id: int, round_number: int
    ) -> list[Player]:
        """Get list of players who haven't voted yet."""
        players = await self.player_repo.get_alive_players(game_session_id)
        pending = []
        for player in players:
            has_voted = await self.vote_repo.has_voted(
                game_session_id, round_number, player.user_id
            )
            if not has_voted:
                pending.append(player)
        return pending

    async def get_vote_results(
        self, game_session_id: int, round_number: int
    ) -> dict[int, int]:
        """
        Get vote results. Returns {target_user_id: vote_count}.
        """
        return await self.vote_repo.get_vote_results(
            game_session_id, round_number
        )

    async def determine_exiled(
        self, game_session_id: int, round_number: int
    ) -> Optional[tuple[Player, int, bool]]:
        """
        Determine who should be exiled based on votes.
        Returns (player, vote_count, was_random) or None if no votes.
        was_random=True if tie was resolved randomly.
        """
        results = await self.get_vote_results(game_session_id, round_number)

        if not results:
            return None

        # Find the maximum vote count
        max_votes = max(results.values())

        # Get all players with max votes (check for tie)
        top_voted = [uid for uid, votes in results.items() if votes == max_votes]

        was_random = False
        if len(top_voted) > 1:
            # Tie - resolve randomly
            exiled_user_id = random.choice(top_voted)
            was_random = True
        else:
            exiled_user_id = top_voted[0]

        player = await self.player_repo.get_by_user_and_game(
            exiled_user_id, game_session_id
        )

        if player:
            return player, max_votes, was_random

        return None

    async def get_tied_players(
        self, game_session_id: int, round_number: int
    ) -> list[Player]:
        """Get list of players tied for most votes."""
        results = await self.get_vote_results(game_session_id, round_number)

        if not results:
            return []

        max_votes = max(results.values())
        top_voted_ids = [uid for uid, votes in results.items() if votes == max_votes]

        if len(top_voted_ids) <= 1:
            return []

        players = []
        for user_id in top_voted_ids:
            player = await self.player_repo.get_by_user_and_game(
                user_id, game_session_id
            )
            if player:
                players.append(player)

        return players

    async def format_vote_results(
        self, game_session_id: int, round_number: int
    ) -> str:
        """Format vote results for display in the group."""
        results = await self.get_vote_results(game_session_id, round_number)
        players = await self.player_repo.get_all_players(game_session_id)

        # Create user_id -> player mapping
        user_map = {p.user_id: p for p in players}

        if not results:
            return "🗳 Никто не получил голосов."

        # Sort by vote count descending
        sorted_results = sorted(results.items(), key=lambda x: x[1], reverse=True)

        lines = ["🗳 <b>Результаты голосования:</b>\n"]

        for user_id, vote_count in sorted_results:
            player = user_map.get(user_id)
            if player:
                display_name = f"@{player.username}" if player.username else player.first_name
                bar = "█" * vote_count
                lines.append(f"{display_name}: {bar} ({vote_count})")

        return "\n".join(lines)

    async def get_votable_players(
        self, game_session_id: int, exclude_user_id: Optional[int] = None
    ) -> list[Player]:
        """
        Get list of players who can be voted for (alive, not exiled).
        Optionally exclude a specific user (the voter themselves).
        """
        players = await self.player_repo.get_alive_players(game_session_id)
        if exclude_user_id:
            players = [p for p in players if p.user_id != exclude_user_id]
        return players
