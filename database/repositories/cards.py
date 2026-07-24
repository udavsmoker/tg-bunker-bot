from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import CardCategory, CustomCard, Vote


class CardRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def add_custom_card(
        self,
        chat_id: int,
        category: CardCategory,
        text: str,
        created_by_user_id: int,
    ) -> Optional[CustomCard]:
        # Check if card already exists
        existing = await self.session.execute(
            select(CustomCard).where(
                CustomCard.chat_id == chat_id,
                CustomCard.category == category,
                CustomCard.text == text,
            )
        )
        if existing.scalar_one_or_none():
            return None  # Card already exists

        card = CustomCard(
            chat_id=chat_id,
            category=category,
            text=text,
            created_by_user_id=created_by_user_id,
        )
        self.session.add(card)
        await self.session.flush()
        return card

    async def get_by_chat_and_category(
        self, chat_id: int, category: CardCategory
    ) -> list[CustomCard]:
        result = await self.session.execute(
            select(CustomCard).where(
                CustomCard.chat_id == chat_id,
                CustomCard.category == category,
            )
        )
        return list(result.scalars().all())

    async def get_all_by_chat(self, chat_id: int) -> list[CustomCard]:
        result = await self.session.execute(
            select(CustomCard).where(CustomCard.chat_id == chat_id)
        )
        return list(result.scalars().all())

    async def get_by_text(
        self, chat_id: int, category: CardCategory, text: str
    ) -> Optional[CustomCard]:
        """Check if card with given chat, category and text exists (case-insensitive with Unicode support)."""
        cards = await self.get_by_chat_and_category(chat_id, category)
        target = " ".join(text.strip().split()).lower()
        for card in cards:
            if " ".join(card.text.strip().split()).lower() == target:
                return card
        return None

    async def delete_card(self, card_id: int) -> bool:
        card = await self.session.get(CustomCard, card_id)
        if card:
            await self.session.delete(card)
            return True
        return False


class VoteRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def record_vote(
        self,
        game_session_id: int,
        round_number: int,
        voter_user_id: int,
        target_user_id: int,
    ) -> Optional[Vote]:
        # Check if already voted
        existing = await self.session.execute(
            select(Vote).where(
                Vote.game_session_id == game_session_id,
                Vote.round_number == round_number,
                Vote.voter_user_id == voter_user_id,
            )
        )
        if existing.scalar_one_or_none():
            return None  # Already voted

        vote = Vote(
            game_session_id=game_session_id,
            round_number=round_number,
            voter_user_id=voter_user_id,
            target_user_id=target_user_id,
        )
        self.session.add(vote)
        await self.session.flush()
        return vote

    async def get_votes_for_round(
        self, game_session_id: int, round_number: int
    ) -> list[Vote]:
        result = await self.session.execute(
            select(Vote).where(
                Vote.game_session_id == game_session_id,
                Vote.round_number == round_number,
            )
        )
        return list(result.scalars().all())

    async def count_votes_for_round(
        self, game_session_id: int, round_number: int
    ) -> int:
        votes = await self.get_votes_for_round(game_session_id, round_number)
        return len(votes)

    async def get_vote_results(
        self, game_session_id: int, round_number: int
    ) -> dict[int, int]:
        """Returns {target_user_id: vote_count}"""
        votes = await self.get_votes_for_round(game_session_id, round_number)
        results: dict[int, int] = {}
        for vote in votes:
            results[vote.target_user_id] = results.get(vote.target_user_id, 0) + 1
        return results

    async def has_voted(
        self, game_session_id: int, round_number: int, voter_user_id: int
    ) -> bool:
        result = await self.session.execute(
            select(Vote).where(
                Vote.game_session_id == game_session_id,
                Vote.round_number == round_number,
                Vote.voter_user_id == voter_user_id,
            )
        )
        return result.scalar_one_or_none() is not None
