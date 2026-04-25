import enum
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSON
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class GameState(enum.Enum):
    LOBBY = "lobby"
    ROUND_REVEAL = "round_reveal"
    ROUND_DISCUSSION = "round_discussion"
    VOTING = "voting"
    GAME_OVER = "game_over"


class CardCategory(enum.Enum):
    PROFESSION = "profession"
    HEALTH = "health"
    PHOBIA = "phobia"
    TRAIT = "trait"
    HOBBY = "hobby"
    BAGGAGE = "baggage"
    CATACLYSM = "cataclysm"
    BUNKER = "bunker"


class GameSession(Base):
    __tablename__ = "game_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    creator_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state: Mapped[GameState] = mapped_column(
        Enum(GameState), default=GameState.LOBBY, nullable=False
    )
    current_round: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    cataclysm: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    bunker_condition: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    lobby_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    scenario_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    reveal_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    vote_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    vote_dm_hint_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )

    # Relationships
    players: Mapped[list["Player"]] = relationship(
        "Player", back_populates="game_session", cascade="all, delete-orphan"
    )
    votes: Mapped[list["Vote"]] = relationship(
        "Vote", back_populates="game_session", cascade="all, delete-orphan"
    )


class Player(Base):
    __tablename__ = "players"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_session_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("game_sessions.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    username: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    first_name: Mapped[str] = mapped_column(String(255), nullable=False)

    # Character data stored as JSON
    # Structure: {
    #   "profession": str,
    #   "age": int,
    #   "gender": str,
    #   "health": str,
    #   "phobia": str,
    #   "trait": str,
    #   "hobby": str,
    #   "baggage": str,
    # }
    character_data: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)

    # List of revealed card keys: ["profession", "health", ...]
    revealed_cards: Mapped[list] = mapped_column(JSON, default=list, nullable=False)

    is_alive: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_exiled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    has_revealed_this_round: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    joined_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )

    # DM message IDs for editing instead of spamming
    card_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)

    # Relationships
    game_session: Mapped["GameSession"] = relationship(
        "GameSession", back_populates="players"
    )

    __table_args__ = (
        UniqueConstraint("game_session_id", "user_id", name="uq_player_game_user"),
    )


class CustomCard(Base):
    __tablename__ = "custom_cards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    category: Mapped[CardCategory] = mapped_column(Enum(CardCategory), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_by_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("chat_id", "category", "text", name="uq_custom_card"),
    )


class Vote(Base):
    __tablename__ = "votes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_session_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("game_sessions.id", ondelete="CASCADE"), nullable=False
    )
    round_number: Mapped[int] = mapped_column(Integer, nullable=False)
    voter_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    target_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )

    # Relationships
    game_session: Mapped["GameSession"] = relationship(
        "GameSession", back_populates="votes"
    )

    __table_args__ = (
        UniqueConstraint(
            "game_session_id", "round_number", "voter_user_id", name="uq_vote"
        ),
    )


class UserStats(Base):
    """Track user statistics across games."""

    __tablename__ = "user_stats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True, index=True)
    username: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    first_name: Mapped[str] = mapped_column(String(255), nullable=False, default="Игрок")

    games_played: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    games_won: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    games_survived: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    times_exiled: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rounds_survived_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )
