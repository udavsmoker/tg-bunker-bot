from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import GameSession, GameState


class GameRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(
        self,
        chat_id: int,
        creator_user_id: int,
        lobby_message_id: Optional[int] = None,
    ) -> GameSession:
        game = GameSession(
            chat_id=chat_id,
            creator_user_id=creator_user_id,
            state=GameState.LOBBY,
            lobby_message_id=lobby_message_id,
        )
        self.session.add(game)
        await self.session.flush()
        return game

    async def get_by_id(self, game_id: int) -> Optional[GameSession]:
        result = await self.session.execute(
            select(GameSession).where(GameSession.id == game_id)
        )
        return result.scalar_one_or_none()

    async def get_active_by_chat(self, chat_id: int) -> Optional[GameSession]:
        """Get active (non-finished) game for a chat."""
        result = await self.session.execute(
            select(GameSession)
            .where(
                GameSession.chat_id == chat_id,
                GameSession.state != GameState.GAME_OVER,
            )
            .order_by(GameSession.id.desc())
        )
        return result.scalars().first()

    async def update_state(self, game_id: int, state: GameState) -> None:
        await self.session.execute(
            update(GameSession)
            .where(GameSession.id == game_id)
            .values(state=state)
        )

    async def update_round(self, game_id: int, round_number: int) -> None:
        await self.session.execute(
            update(GameSession)
            .where(GameSession.id == game_id)
            .values(current_round=round_number)
        )

    async def set_cataclysm_and_bunker(
        self, game_id: int, cataclysm: str, bunker: str
    ) -> None:
        await self.session.execute(
            update(GameSession)
            .where(GameSession.id == game_id)
            .values(cataclysm=cataclysm, bunker_condition=bunker)
        )

    async def set_reveal_message_id(self, game_id: int, message_id: int) -> None:
        await self.session.execute(
            update(GameSession)
            .where(GameSession.id == game_id)
            .values(reveal_message_id=message_id)
        )

    async def update(self, game_id: int, **kwargs) -> None:
        """Generic update method for any game fields."""
        if kwargs:
            await self.session.execute(
                update(GameSession)
                .where(GameSession.id == game_id)
                .values(**kwargs)
            )

    async def delete(self, game_id: int) -> None:
        game = await self.get_by_id(game_id)
        if game:
            await self.session.delete(game)
