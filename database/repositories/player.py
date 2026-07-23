from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import GameSession, GameState, Player


class PlayerRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(
        self,
        game_session_id: int,
        user_id: int,
        username: Optional[str],
        first_name: str,
    ) -> Player:
        player = Player(
            game_session_id=game_session_id,
            user_id=user_id,
            username=username,
            first_name=first_name,
            revealed_cards=[],
        )
        self.session.add(player)
        await self.session.flush()
        return player

    async def get_by_id(self, player_id: int) -> Optional[Player]:
        return await self.session.get(Player, player_id)

    async def get_by_user_and_game(
        self, user_id: int, game_session_id: int
    ) -> Optional[Player]:
        result = await self.session.execute(
            select(Player).where(
                Player.game_session_id == game_session_id,
                Player.user_id == user_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_by_game_and_user(
        self, game_session_id: int, user_id: int
    ) -> Optional[Player]:
        return await self.get_by_user_and_game(user_id, game_session_id)

    async def get_active_player_by_user(self, user_id: int) -> Optional[Player]:
        """Get player in an active game for this user."""
        result = await self.session.execute(
            select(Player)
            .join(GameSession)
            .where(
                Player.user_id == user_id,
                GameSession.state != GameState.GAME_OVER,
            )
            .order_by(GameSession.id.desc())
        )
        return result.scalars().first()

    async def get_all_players(self, game_session_id: int) -> list[Player]:
        result = await self.session.execute(
            select(Player)
            .where(Player.game_session_id == game_session_id)
            .order_by(Player.joined_at)
        )
        return list(result.scalars().all())

    async def get_all_by_game(self, game_session_id: int) -> list[Player]:
        return await self.get_all_players(game_session_id)

    async def get_alive_players(self, game_session_id: int) -> list[Player]:
        result = await self.session.execute(
            select(Player).where(
                Player.game_session_id == game_session_id,
                Player.is_alive == True,
                Player.is_exiled == False,
            )
        )
        return list(result.scalars().all())

    async def get_players_awaiting_reveal(self, game_session_id: int) -> list[Player]:
        result = await self.session.execute(
            select(Player).where(
                Player.game_session_id == game_session_id,
                Player.is_alive == True,
                Player.is_exiled == False,
                Player.has_revealed_this_round == False,
            )
        )
        return list(result.scalars().all())

    async def count_players(self, game_session_id: int) -> int:
        result = await self.session.execute(
            select(Player).where(Player.game_session_id == game_session_id)
        )
        return len(result.scalars().all())

    async def set_character_data(
        self, player_id: int, character_data: dict
    ) -> None:
        await self.session.execute(
            update(Player)
            .where(Player.id == player_id)
            .values(character_data=character_data)
        )

    async def add_revealed_card(self, player_id: int, card_key: str) -> None:
        player = await self.session.get(Player, player_id)
        if player:
            revealed = list(player.revealed_cards or [])
            if card_key not in revealed:
                revealed.append(card_key)
            await self.session.execute(
                update(Player)
                .where(Player.id == player_id)
                .values(revealed_cards=revealed, has_revealed_this_round=True)
            )

    async def mark_revealed_this_round(self, player_id: int, revealed: bool) -> None:
        await self.session.execute(
            update(Player)
            .where(Player.id == player_id)
            .values(has_revealed_this_round=revealed)
        )

    async def reset_round_reveals(self, game_session_id: int) -> None:
        """Reset has_revealed_this_round for all players in a game."""
        await self.session.execute(
            update(Player)
            .where(Player.game_session_id == game_session_id)
            .values(has_revealed_this_round=False)
        )

    async def exile_player(self, player_id: int) -> None:
        await self.session.execute(
            update(Player)
            .where(Player.id == player_id)
            .values(is_exiled=True)
        )

    async def kick_player(self, player_id: int) -> None:
        await self.session.execute(
            update(Player)
            .where(Player.id == player_id)
            .values(is_alive=False)
        )

    async def update(self, player_id: int, **kwargs) -> None:
        """Generic update method for any player fields."""
        if kwargs:
            await self.session.execute(
                update(Player)
                .where(Player.id == player_id)
                .values(**kwargs)
            )
