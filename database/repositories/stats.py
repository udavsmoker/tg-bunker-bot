from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import UserStats


class StatsRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_or_create(
        self,
        user_id: int,
        username: Optional[str] = None,
        first_name: str = "Игрок",
    ) -> UserStats:
        """Get or create user stats record."""
        result = await self.session.execute(
            select(UserStats).where(UserStats.user_id == user_id)
        )
        stats = result.scalar_one_or_none()

        if not stats:
            stats = UserStats(
                user_id=user_id,
                username=username,
                first_name=first_name,
            )
            self.session.add(stats)
            await self.session.flush()
        else:
            # Update username/first_name if changed
            if username != stats.username or first_name != stats.first_name:
                await self.session.execute(
                    update(UserStats)
                    .where(UserStats.id == stats.id)
                    .values(username=username, first_name=first_name)
                )

        return stats

    async def get_by_user(self, user_id: int) -> Optional[UserStats]:
        result = await self.session.execute(
            select(UserStats).where(UserStats.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def record_game_played(self, user_id: int) -> None:
        """Increment games played counter."""
        await self.session.execute(
            update(UserStats)
            .where(UserStats.user_id == user_id)
            .values(games_played=UserStats.games_played + 1)
        )

    async def record_game_won(self, user_id: int) -> None:
        """Increment games won counter."""
        await self.session.execute(
            update(UserStats)
            .where(UserStats.user_id == user_id)
            .values(games_won=UserStats.games_won + 1)
        )

    async def record_survival(self, user_id: int) -> None:
        """Increment survival counter (survived to end of game)."""
        await self.session.execute(
            update(UserStats)
            .where(UserStats.user_id == user_id)
            .values(games_survived=UserStats.games_survived + 1)
        )

    async def record_exile(self, user_id: int) -> None:
        """Increment exile counter."""
        await self.session.execute(
            update(UserStats)
            .where(UserStats.user_id == user_id)
            .values(times_exiled=UserStats.times_exiled + 1)
        )

    async def add_rounds_survived(self, user_id: int, rounds: int) -> None:
        """Add rounds survived to total."""
        await self.session.execute(
            update(UserStats)
            .where(UserStats.user_id == user_id)
            .values(rounds_survived_total=UserStats.rounds_survived_total + rounds)
        )

    async def get_top_players(self, limit: int = 10) -> list[UserStats]:
        """Get top players by games won."""
        result = await self.session.execute(
            select(UserStats)
            .where(UserStats.games_played > 0)
            .order_by(UserStats.games_won.desc(), UserStats.games_survived.desc())
            .limit(limit)
        )
        return list(result.scalars().all())


def format_user_stats(stats: UserStats) -> str:
    """Format user stats for display."""
    win_rate = (
        f"{(stats.games_won / stats.games_played * 100):.1f}%"
        if stats.games_played > 0
        else "—"
    )
    survival_rate = (
        f"{(stats.games_survived / stats.games_played * 100):.1f}%"
        if stats.games_played > 0
        else "—"
    )
    avg_rounds = (
        f"{(stats.rounds_survived_total / stats.games_played):.1f}"
        if stats.games_played > 0
        else "—"
    )

    return (
        f"📊 <b>Статистика игрока</b>\n\n"
        f"🎮 Игр сыграно: {stats.games_played}\n"
        f"🏆 Побед: {stats.games_won} ({win_rate})\n"
        f"✅ Выжил до конца: {stats.games_survived} ({survival_rate})\n"
        f"🚪 Изгнан: {stats.times_exiled}\n"
        f"📈 Среднее раундов: {avg_rounds}"
    )


def format_leaderboard(top_players: list[UserStats]) -> str:
    """Format leaderboard for display."""
    if not top_players:
        return "📊 <b>Таблица лидеров</b>\n\nПока нет данных."

    lines = ["📊 <b>Таблица лидеров</b>\n"]

    medals = ["🥇", "🥈", "🥉"]

    for i, stats in enumerate(top_players):
        medal = medals[i] if i < 3 else f"{i + 1}."
        name = f"@{stats.username}" if stats.username else stats.first_name
        win_rate = (
            f"{(stats.games_won / stats.games_played * 100):.0f}%"
            if stats.games_played > 0
            else "—"
        )
        lines.append(
            f"{medal} {name} — {stats.games_won} побед ({win_rate})"
        )

    return "\n".join(lines)
