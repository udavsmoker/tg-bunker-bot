"""Phase management service - handles game phase transitions."""

import asyncio
import logging
from typing import TYPE_CHECKING

from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import settings
from bot.keyboards.inline import (
    CARD_KEY_NAMES,
    admin_afk_keyboard,
    go_to_bot_keyboard,
    group_vote_keyboard,
    reveal_keyboard,
    skip_timer_keyboard,
    vote_keyboard,
)
from bot.services.game_engine import (
    GameEngine,
    format_character_card,
    format_full_card,
    format_game_status,
    format_revealed_info,
    get_kick_allowed_round,
    get_survivor_count,
)
from bot.services.voting import VotingService
from database.repositories.game import GameRepository
from database.repositories.player import PlayerRepository
from database.repositories.stats import StatsRepository

if TYPE_CHECKING:
    from database.models import GameSession

logger = logging.getLogger(__name__)

# Constants from config
MESSAGE_DELAY = settings.MESSAGE_DELAY
DISCUSSION_TIMER_SECONDS = settings.DISCUSSION_TIME_SECONDS
VOTING_TIMEOUT_SECONDS = settings.VOTING_TIMEOUT_SECONDS
VOTING_MODE = settings.VOTING_MODE  # "dm" or "group"
AFK_REMIND_DELAY_SECONDS = settings.AFK_REMIND_DELAY_SECONDS

# Track active timers (game_id -> cancelled flag)
_active_timers: dict[int, bool] = {}
# Track voting timers separately
_voting_timers: dict[int, bool] = {}


def get_active_timers() -> dict[int, bool]:
    """Get reference to active timers dict."""
    return _active_timers


def get_voting_timers() -> dict[int, bool]:
    """Get reference to voting timers dict."""
    return _voting_timers


def cancel_voting_timer(game_id: int) -> None:
    """Cancel voting timer for a game."""
    _voting_timers[game_id] = True


async def record_game_end_stats(
    game_id: int,
    session: AsyncSession,
    final_round: int,
) -> None:
    """Record stats for all players when game ends."""
    player_repo = PlayerRepository(session)
    stats_repo = StatsRepository(session)

    all_players = await player_repo.get_all_players(game_id)
    survivors = await player_repo.get_alive_players(game_id)
    survivor_ids = {p.user_id for p in survivors}

    for player in all_players:
        # Ensure stats record exists
        await stats_repo.get_or_create(
            user_id=player.user_id,
            username=player.username,
            first_name=player.first_name,
        )

        # Record game played
        await stats_repo.record_game_played(player.user_id)

        # Record rounds survived (approximate based on exile status)
        if player.user_id in survivor_ids:
            await stats_repo.add_rounds_survived(player.user_id, final_round)
            await stats_repo.record_survival(player.user_id)
            await stats_repo.record_game_won(player.user_id)
        elif player.is_exiled:
            # Exiled players get partial rounds
            await stats_repo.add_rounds_survived(player.user_id, max(1, final_round - 1))
            await stats_repo.record_exile(player.user_id)
        else:
            # Left early or kicked
            await stats_repo.add_rounds_survived(player.user_id, 1)


async def check_phase_advance(game_id: int, bot: Bot, session: AsyncSession) -> None:
    """Check if game should advance to the next phase."""
    game_repo = GameRepository(session)
    player_repo = PlayerRepository(session)
    game_engine = GameEngine(session)

    game = await game_repo.get_by_id(game_id)
    if not game:
        return

    all_revealed = await game_engine.check_all_revealed(game_id)

    if not all_revealed:
        # Update waiting message
        pending = await game_engine.get_pending_reveals(game_id)
        all_players = await player_repo.get_all_players(game_id)
        kick_round = get_kick_allowed_round(len(all_players))

        if game.reveal_message_id:
            pending_names = ", ".join(
                f"@{p.username}" if p.username else p.first_name for p in pending
            )
            try:
                await bot.edit_message_text(
                    f"⏳ <b>Раунд {game.current_round} — Ожидаем:</b>\n{pending_names}",
                    chat_id=game.chat_id,
                    message_id=game.reveal_message_id,
                    parse_mode="HTML",
                    reply_markup=admin_afk_keyboard(
                        game_id, can_kick=game.current_round >= kick_round
                    ),
                )
            except Exception:
                pass
        return

    # All revealed - show summary
    players = await player_repo.get_alive_players(game_id)
    all_players = await player_repo.get_all_players(game_id)
    bunker_capacity = get_survivor_count(len(all_players))
    revealed_texts = [format_revealed_info(p) for p in players]

    # Show status bar
    status_bar = format_game_status(
        current_round=game.current_round,
        alive_count=len(players),
        total_players=len(all_players),
        bunker_capacity=bunker_capacity,
    )

    await bot.send_message(
        game.chat_id,
        f"✅ <b>Все раскрыли карты!</b>\n\n{status_bar}\n\n" + "\n\n".join(revealed_texts),
        parse_mode="HTML",
    )

    await asyncio.sleep(3)

    # Round 1 and 2: no voting, transition timer then next round
    if game.current_round <= 2:
        # Start transition timer with visual countdown
        _active_timers[game_id] = False
        timer_msg = await bot.send_message(
            game.chat_id,
            format_timer_message(DISCUSSION_TIMER_SECONDS),
            reply_markup=skip_timer_keyboard(game_id),
            parse_mode="HTML",
        )
        asyncio.create_task(discussion_timer_task(game_id, game.chat_id, timer_msg.message_id, bot))
    else:
        # Round 3+: discussion then voting
        await game_engine.advance_to_discussion(game_id)
        timer_msg = await bot.send_message(
            game.chat_id,
            f"💬 <b>Обсуждение перед голосованием!</b>\n\n" + format_timer_message(DISCUSSION_TIMER_SECONDS),
            reply_markup=skip_timer_keyboard(game_id),
            parse_mode="HTML",
        )
        _active_timers[game_id] = False
        asyncio.create_task(voting_timer_task(game_id, game.chat_id, timer_msg.message_id, bot))


async def start_discussion_phase(
    game_id: int, round_number: int, bot: Bot, session: AsyncSession
) -> None:
    """Start discussion phase when all cards are already revealed (round 8+)."""
    game_repo = GameRepository(session)
    game_engine = GameEngine(session)

    game = await game_repo.get_by_id(game_id)
    if not game:
        return

    if round_number <= 2:
        # Rounds 1-2: no voting, just timer then next round
        _active_timers[game_id] = False
        timer_msg = await bot.send_message(
            game.chat_id,
            format_timer_message(DISCUSSION_TIMER_SECONDS),
            reply_markup=skip_timer_keyboard(game_id),
            parse_mode="HTML",
        )
        asyncio.create_task(discussion_timer_task(game_id, game.chat_id, timer_msg.message_id, bot))
    else:
        # Round 3+: discussion then voting
        await game_engine.advance_to_discussion(game_id)
        timer_msg = await bot.send_message(
            game.chat_id,
            f"💬 <b>Обсуждение перед голосованием!</b>\n\n" + format_timer_message(DISCUSSION_TIMER_SECONDS),
            reply_markup=skip_timer_keyboard(game_id),
            parse_mode="HTML",
        )
        _active_timers[game_id] = False
        asyncio.create_task(voting_timer_task(game_id, game.chat_id, timer_msg.message_id, bot))


def format_timer_message(seconds_left: int) -> str:
    """Format a visual timer message."""
    minutes = seconds_left // 60
    secs = seconds_left % 60
    
    # Progress bar (10 segments)
    total = DISCUSSION_TIMER_SECONDS
    filled = int((1 - seconds_left / total) * 10)
    bar = "▓" * filled + "░" * (10 - filled)
    
    return f"⏳ <b>Осталось:</b> {minutes}:{secs:02d}\n{bar}"


async def discussion_timer_task(game_id: int, chat_id: int, message_id: int, bot: Bot) -> None:
    """Timer before starting next round (no voting) with visual updates."""
    from database.session import async_session_factory

    # Update timer every 15 seconds
    remaining = DISCUSSION_TIMER_SECONDS
    update_interval = 15

    while remaining > 0:
        await asyncio.sleep(min(update_interval, remaining))
        remaining -= update_interval

        if _active_timers.get(game_id):
            return  # Timer was skipped

        if remaining > 0:
            try:
                await bot.edit_message_text(
                    format_timer_message(remaining),
                    chat_id=chat_id,
                    message_id=message_id,
                    reply_markup=skip_timer_keyboard(game_id),
                    parse_mode="HTML",
                )
            except Exception:
                pass

    if _active_timers.get(game_id):
        return  # Timer was skipped

    async with async_session_factory() as session:
        game_engine = GameEngine(session)
        new_round = await game_engine.advance_to_next_round(game_id)
        await session.commit()
        await start_reveal_phase(game_id, new_round, bot, session)


async def voting_timer_task(game_id: int, chat_id: int, message_id: int, bot: Bot) -> None:
    """Timer before starting voting with visual updates."""
    from database.session import async_session_factory

    # Update timer every 15 seconds
    remaining = DISCUSSION_TIMER_SECONDS
    update_interval = 15

    while remaining > 0:
        await asyncio.sleep(min(update_interval, remaining))
        remaining -= update_interval

        if _active_timers.get(game_id):
            return  # Timer was skipped

        if remaining > 0:
            try:
                await bot.edit_message_text(
                    f"💬 <b>Обсуждение перед голосованием!</b>\n\n" + format_timer_message(remaining),
                    chat_id=chat_id,
                    message_id=message_id,
                    reply_markup=skip_timer_keyboard(game_id),
                    parse_mode="HTML",
                )
            except Exception:
                pass

    if _active_timers.get(game_id):
        return  # Timer was skipped

    # Delete timer message when it expires
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass

    async with async_session_factory() as session:
        await start_voting(game_id, bot, session)
        await session.commit()


async def start_reveal_phase(
    game_id: int, round_number: int, bot: Bot, session: AsyncSession
) -> None:
    """Start a new reveal phase."""
    game_repo = GameRepository(session)
    player_repo = PlayerRepository(session)
    game_engine = GameEngine(session)

    game = await game_repo.get_by_id(game_id)
    if not game:
        return

    players = await player_repo.get_alive_players(game_id)
    all_players = await player_repo.get_all_players(game_id)
    kick_round = get_kick_allowed_round(len(all_players))

    # Check if any player has cards left to reveal
    any_unrevealed = False
    for player in players:
        unrevealed = await game_engine.get_unrevealed_cards(player.id)
        if unrevealed:
            any_unrevealed = True
            break

    # If no cards left to reveal, skip to discussion/voting
    if not any_unrevealed:
        await bot.send_message(
            game.chat_id,
            f"📢 <b>Раунд {round_number}!</b>\nВсе характеристики уже раскрыты.",
            parse_mode="HTML",
        )
        await asyncio.sleep(MESSAGE_DELAY)
        await start_discussion_phase(game_id, round_number, bot, session)
        return

    # Determine what to reveal this round
    if round_number == 1:
        reveal_text = "пол и возраст"
    elif round_number == 2:
        reveal_text = "профессию"
    else:
        reveal_text = "одну характеристику"

    await bot.send_message(
        game.chat_id,
        f"📢 <b>Раунд {round_number}!</b>\nРаскройте {reveal_text}.",
        parse_mode="HTML",
    )

    await asyncio.sleep(MESSAGE_DELAY)

    # Send reveal keyboards to players (separate from card message)
    for player in players:
        unrevealed = await game_engine.get_unrevealed_cards(player.id)
        if not unrevealed:
            # This player has no cards left, auto-mark as revealed
            await player_repo.update(player.id, has_revealed_this_round=True)
            continue
        try:
            keyboard = reveal_keyboard(game_id, round_number, unrevealed)
            # Send action message (will be deleted after action)
            await bot.send_message(
                player.user_id,
                f"📢 <b>Раунд {round_number}</b>\nВыберите что раскрыть:",
                parse_mode="HTML",
                reply_markup=keyboard,
            )
            await asyncio.sleep(MESSAGE_DELAY)
        except Exception as e:
            logger.error(f"Could not send to {player.user_id}: {e}")

    # Waiting message
    pending = await game_engine.get_pending_reveals(game_id)
    
    # If everyone is already done (all had no cards), go to discussion
    if not pending:
        await start_discussion_phase(game_id, round_number, bot, session)
        return

    pending_names = ", ".join(
        f"@{p.username}" if p.username else p.first_name for p in pending
    )

    reveal_msg = await bot.send_message(
        game.chat_id,
        f"⏳ <b>Раунд {round_number} — Ожидаем:</b>\n{pending_names}",
        parse_mode="HTML",
        reply_markup=admin_afk_keyboard(game_id, can_kick=round_number >= kick_round),
    )

    await game_repo.update(game_id, reveal_message_id=reveal_msg.message_id)

    # Start auto-remind task for AFK players
    asyncio.create_task(auto_remind_afk_task(game_id, round_number, bot))


async def auto_remind_afk_task(game_id: int, round_number: int, bot: Bot) -> None:
    """Automatically remind AFK players after configured delay."""
    from database.session import async_session_factory

    await asyncio.sleep(AFK_REMIND_DELAY_SECONDS)

    async with async_session_factory() as session:
        game_repo = GameRepository(session)
        game = await game_repo.get_by_id(game_id)

        if not game or game.current_round != round_number:
            return  # Game moved on

        from database.models import GameState
        if game.state != GameState.ROUND_REVEAL:
            return  # Not in reveal phase

        game_engine = GameEngine(session)
        pending = await game_engine.get_pending_reveals(game_id)

        if not pending:
            return  # Everyone revealed

        # Send reminders
        for player in pending:
            try:
                await bot.send_message(
                    player.user_id,
                    f"⏰ <b>Напоминание!</b>\n"
                    f"Вы ещё не раскрыли карту в раунде {round_number}.\n"
                    f"Другие игроки ждут вас!",
                    parse_mode="HTML",
                )
            except Exception:
                logger.warning(f"Failed to send AFK reminder to {player.user_id}")

        # Also mention in group
        if game.chat_id:
            pending_mentions = " ".join(
                f"@{p.username}" if p.username else p.first_name for p in pending
            )
            try:
                await bot.send_message(
                    game.chat_id,
                    f"⏰ Ожидаем: {pending_mentions}",
                )
            except Exception:
                logger.warning("Failed to send AFK reminder to group")


async def start_voting(game_id: int, bot: Bot, session: AsyncSession) -> None:
    """Start the voting phase."""
    game_repo = GameRepository(session)
    player_repo = PlayerRepository(session)
    game_engine = GameEngine(session)

    game = await game_repo.get_by_id(game_id)
    if not game:
        return

    await game_engine.advance_to_voting(game_id)

    players = await player_repo.get_alive_players(game_id)
    voting_service = VotingService(session)

    if VOTING_MODE == "group":
        # Group voting mode - show compact keyboard in group
        all_candidates = players  # Everyone can be voted
        
        # Build candidate list with numbers
        candidate_list = "\n".join(
            f"{i+1}. {('@' + p.username) if p.username else p.first_name}"
            for i, p in enumerate(all_candidates)
        )
        
        vote_msg = await bot.send_message(
            game.chat_id,
            f"🗳 <b>Голосование (раунд {game.current_round})</b>\n\n"
            f"<b>Кандидаты:</b>\n{candidate_list}\n\n"
            f"{format_timer_message(VOTING_TIMEOUT_SECONDS)}\n"
            f"<i>Нажмите номер игрока для голосования</i>",
            parse_mode="HTML",
            reply_markup=group_vote_keyboard(game_id, all_candidates),
        )
        await game_repo.update(game_id, vote_message_id=vote_msg.message_id)
    else:
        # DM voting mode (default) - send to private messages
        vote_msg = await bot.send_message(
            game.chat_id,
            f"🗳 <b>Голосование!</b>\n"
            f"Проголосуйте в ЛС с ботом.\n"
            f"{format_timer_message(VOTING_TIMEOUT_SECONDS)}\n\n"
            f"📊 Проголосовало: 0/{len(players)}",
            parse_mode="HTML",
        )
        await game_repo.update(game_id, vote_message_id=vote_msg.message_id)

        await asyncio.sleep(MESSAGE_DELAY)

        failed_voters = []
        for player in players:
            candidates = await voting_service.get_votable_players(
                game_id, exclude_user_id=player.user_id
            )
            if candidates:
                try:
                    keyboard = vote_keyboard(game_id, candidates)
                    await bot.send_message(
                        player.user_id,
                        f"🗳 <b>Голосование (раунд {game.current_round})</b>\nКого изгнать?",
                        parse_mode="HTML",
                        reply_markup=keyboard,
                    )
                    await asyncio.sleep(MESSAGE_DELAY)
                except Exception as e:
                    logger.error(f"Could not send vote to {player.user_id}: {e}")
                    failed_voters.append(player)

        if failed_voters:
            names = ", ".join(f"@{p.username}" if p.username else p.first_name for p in failed_voters)
            try:
                await bot.send_message(
                    game.chat_id,
                    f"⚠️ <b>Не удалось отправить меню голосования:</b> {names}\n"
                    f"Пожалуйста, откройте ЛС с ботом!",
                    parse_mode="HTML",
                )
            except Exception:
                pass

        bot_info = await bot.get_me()
        dm_hint_msg = await bot.send_message(
            game.chat_id,
            "📱 Голосование в ЛС!",
            reply_markup=go_to_bot_keyboard(bot_info.username or ""),
        )
        await game_repo.update(game_id, vote_dm_hint_message_id=dm_hint_msg.message_id)

    # Start voting timeout with dynamic timer update
    _voting_timers[game_id] = False
    asyncio.create_task(voting_timeout_task(game_id, game.current_round, game.chat_id, vote_msg.message_id, bot))


async def voting_timeout_task(game_id: int, round_number: int, chat_id: int, vote_message_id: int, bot: Bot) -> None:
    """Handle voting timeout with dynamic timer update."""
    import random
    from database.session import async_session_factory

    # Update timer every 15 seconds
    remaining = VOTING_TIMEOUT_SECONDS
    update_interval = 15

    while remaining > 0:
        await asyncio.sleep(min(update_interval, remaining))
        remaining -= update_interval

        if _voting_timers.get(game_id):
            return  # Voting completed normally

        if remaining > 0:
            # Update voting message with countdown
            async with async_session_factory() as session:
                voting_service = VotingService(session)
                player_repo = PlayerRepository(session)
                game_repo = GameRepository(session)
                game = await game_repo.get_by_id(game_id)
                if not game:
                    return
                
                players = await player_repo.get_alive_players(game_id)
                voted_count = await voting_service.get_voters_count(game_id, round_number)
                
                try:
                    await bot.edit_message_text(
                        f"🗳 <b>Голосование!</b>\n"
                        f"Проголосуйте в ЛС с ботом.\n"
                        f"{format_timer_message(remaining)}\n\n"
                        f"📊 Проголосовало: {voted_count}/{len(players)}",
                        chat_id=chat_id,
                        message_id=vote_message_id,
                        parse_mode="HTML",
                    )
                except Exception:
                    logger.warning("Failed to update voting timer")

    if _voting_timers.get(game_id):
        return  # Voting completed normally

    async with async_session_factory() as session:
        game_repo = GameRepository(session)
        game = await game_repo.get_by_id(game_id)

        if not game or game.current_round != round_number:
            return  # Game state changed

        from database.models import GameState
        if game.state != GameState.VOTING:
            return  # Not in voting phase anymore

        voting_service = VotingService(session)
        player_repo = PlayerRepository(session)
        game_engine = GameEngine(session)

        # Delete "Голосование в ЛС" hint message if exists
        if game.vote_dm_hint_message_id:
            try:
                await bot.delete_message(chat_id=chat_id, message_id=game.vote_dm_hint_message_id)
            except Exception:
                logger.warning("Failed to delete vote hint message")

        # Notify about timeout
        pending_voters = await voting_service.get_pending_voters(game_id, round_number)
        if pending_voters:
            pending_names = ", ".join(
                f"@{p.username}" if p.username else p.first_name
                for p in pending_voters
            )
            await bot.send_message(
                game.chat_id,
                f"⏰ <b>Время вышло!</b>\n"
                f"Не проголосовали: {pending_names}\n"
                f"Их голоса не учитываются.",
                parse_mode="HTML",
            )

        # Process results with whatever votes we have
        results_text = await voting_service.format_vote_results(game_id, round_number)
        await bot.send_message(game.chat_id, results_text, parse_mode="HTML")

        # Determine and exile player
        exiled = await voting_service.determine_exiled(game_id, round_number)

        # If no votes at all, force random exile (when all cards are revealed)
        if not exiled:
            # Check if all cards are revealed (round 8+)
            players = await player_repo.get_alive_players(game_id)
            any_cards_left = False
            for p in players:
                unrevealed = await game_engine.get_unrevealed_cards(p.id)
                if unrevealed:
                    any_cards_left = True
                    break
            
            if not any_cards_left and len(players) > 0:
                # Force random exile when no votes and all cards revealed
                random_player = random.choice(players)
                await game_engine.exile_player(random_player.user_id, game_id)
                
                display_name = (
                    f"@{random_player.username}"
                    if random_player.username
                    else random_player.first_name
                )
                
                await bot.send_message(
                    game.chat_id,
                    f"🎲 <b>Никто не проголосовал!</b>\n"
                    f"🚪 <b>{display_name}</b> изгнан случайно!",
                    parse_mode="HTML",
                )
                
                # Notify exiled player
                try:
                    await bot.send_message(
                        random_player.user_id,
                        "🚪 <b>Вы были изгнаны из бункера случайно!</b>\n"
                        "Никто не проголосовал, поэтому выбор пал на вас.",
                        parse_mode="HTML",
                    )
                except Exception:
                    logger.warning(f"Failed to notify randomly exiled player {random_player.user_id}")
                
                # Show exiled player's full card
                if random_player.character_data:
                    full_card = format_character_card(
                        random_player.character_data,
                        list(CARD_KEY_NAMES.keys()),
                    )
                    await bot.send_message(
                        game.chat_id,
                        f"📋 <b>Полная карта изгнанного {display_name}:</b>\n\n{full_card}",
                        parse_mode="HTML",
                    )
                exiled = (random_player, 0, True)

        if exiled and exiled[1] > 0:  # Regular exile with votes
            exiled_player, vote_count, was_random = exiled
            await game_engine.exile_player(exiled_player.user_id, game_id)

            display_name = (
                f"@{exiled_player.username}"
                if exiled_player.username
                else exiled_player.first_name
            )

            tie_text = ""
            if was_random:
                tied_players = await voting_service.get_tied_players(game_id, round_number)
                tied_names = ", ".join(
                    f"@{p.username}" if p.username else p.first_name
                    for p in tied_players
                )
                tie_text = f"\n⚖️ <i>Ничья между: {tied_names}</i>\n🎲 <i>Выбор случаен!</i>"

            await bot.send_message(
                game.chat_id,
                f"🚪 <b>{display_name}</b> изгнан из бункера!\n"
                f"Голосов против: {vote_count}{tie_text}",
                parse_mode="HTML",
            )

            # Notify exiled player
            try:
                await bot.send_message(
                    exiled_player.user_id,
                    "🚪 <b>Вы были изгнаны из бункера!</b>\n"
                    "Вы можете продолжать наблюдать за игрой в чате.",
                    parse_mode="HTML",
                )
            except Exception:
                logger.warning(f"Failed to notify exiled player {exiled_player.user_id}")

            # Show exiled player's full card
            if exiled_player.character_data:
                full_card = format_character_card(
                    exiled_player.character_data,
                    list(CARD_KEY_NAMES.keys()),
                )
                await bot.send_message(
                    game.chat_id,
                    f"📋 <b>Полная карта изгнанного {display_name}:</b>\n\n{full_card}",
                    parse_mode="HTML",
                )
        elif not exiled:
            await bot.send_message(
                game.chat_id,
                "⚖️ <b>Ничья!</b> Никто не был изгнан в этом раунде.",
                parse_mode="HTML",
            )

        # Check game end
        is_ended, reason = await game_engine.check_game_end(game_id)

        if is_ended:
            await game_engine.end_game(game_id, bot)

            # Record stats
            await record_game_end_stats(game_id, session, game.current_round)
            await session.commit()

            survivors = await player_repo.get_alive_players(game_id)
            all_players = await player_repo.get_all_players(game_id)
            survivor_ids = {p.user_id for p in survivors}

            survivor_names = ", ".join(
                f"@{p.username}" if p.username else p.first_name for p in survivors
            )

            # Beautiful game end message
            await bot.send_message(
                game.chat_id,
                f"🏁🏁🏁 <b>ИГРА ОКОНЧЕНА!</b> 🏁🏁🏁\n\n"
                f"{reason}\n\n"
                f"🎉 <b>Выжившие в бункере ({len(survivors)}):</b>\n{survivor_names}\n\n"
                f"📊 <b>Раундов сыграно:</b> {game.current_round}\n"
                f"💀 <b>Изгнано:</b> {len(all_players) - len(survivors)}",
                parse_mode="HTML",
            )

            await asyncio.sleep(MESSAGE_DELAY)

            # Show all player cards
            cards_text = ["📋 <b>Карты всех игроков:</b>\n"]
            for player in all_players:
                is_survivor = player.user_id in survivor_ids
                cards_text.append(format_full_card(player, is_survivor))

            await bot.send_message(
                game.chat_id,
                "\n\n".join(cards_text),
                parse_mode="HTML",
            )
        else:
            # Start next round
            new_round = await game_engine.advance_to_next_round(game_id)
            await session.commit()
            await start_reveal_phase(game_id, new_round, bot, session)

def cleanup_game_state(game_id: int) -> None:
    """Clear timers and locks for a game to prevent memory leaks."""
    _active_timers.pop(game_id, None)
    _voting_timers.pop(game_id, None)
    
    # Also clean up locks in private.py
    try:
        from bot.handlers.private import _reveal_locks, _vote_locks
        for _dict in (_reveal_locks, _vote_locks):
            keys = [k for k in _dict if k[0] == game_id]
            for k in keys:
                _dict.pop(k, None)
    except ImportError:
        pass
