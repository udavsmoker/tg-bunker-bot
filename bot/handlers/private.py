import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import settings
from bot.keyboards.inline import (
    CARD_KEY_NAMES,
    RevealCardCallback,
    ViewCardsCallback,
    VoteCallback,
    reveal_keyboard,
)
from bot.services.game_engine import (
    GameEngine,
    format_character_card,
    format_game_status,
    get_survivor_count,
)
from bot.services.voting import VotingService
from database.models import GameState
from database.repositories.game import GameRepository
from database.repositories.player import PlayerRepository

VOTING_TIMEOUT_SECONDS = settings.VOTING_TIMEOUT_SECONDS
from database.repositories.stats import StatsRepository, format_user_stats, format_leaderboard

logger = logging.getLogger(__name__)

router = Router()
router.message.filter(F.chat.type == ChatType.PRIVATE)

# Async locks to prevent double-click race conditions
_reveal_locks: dict[tuple[int, int], asyncio.Lock] = {}
_vote_locks: dict[tuple[int, int], asyncio.Lock] = {}


def get_reveal_lock(game_id: int, user_id: int) -> asyncio.Lock:
    """Get or create an async lock for reveal action."""
    key = (game_id, user_id)
    if key not in _reveal_locks:
        _reveal_locks[key] = asyncio.Lock()
    return _reveal_locks[key]


def get_vote_lock(game_id: int, user_id: int) -> asyncio.Lock:
    """Get or create an async lock for vote action."""
    key = (game_id, user_id)
    if key not in _vote_locks:
        _vote_locks[key] = asyncio.Lock()
    return _vote_locks[key]


@router.message(CommandStart(deep_link=True))
async def cmd_start_deep_link(
    message: Message, command: CommandObject, bot: Bot, session: AsyncSession
) -> None:
    """Handle deep link for joining a game."""
    if not message.from_user or not command.args:
        await message.answer(
            "👋 Привет! Я бот для игры «Бункер».\n"
            "Чтобы начать игру, используйте команду /game в групповом чате."
        )
        return

    # Parse deep link: game_123
    if not command.args.startswith("game_"):
        await message.answer("⚠️ Неверная ссылка для присоединения к игре.")
        return

    try:
        game_id = int(command.args.split("_")[1])
    except (IndexError, ValueError):
        await message.answer("⚠️ Неверный формат ссылки.")
        return

    game_repo = GameRepository(session)
    player_repo = PlayerRepository(session)

    game = await game_repo.get_by_id(game_id)
    if not game:
        await message.answer("❌ Игра не найдена или уже завершена.")
        return

    if game.state != GameState.LOBBY:
        await message.answer("⚠️ Игра уже началась, присоединиться нельзя.")
        return

    # Check if already joined
    existing_player = await player_repo.get_by_user_and_game(
        message.from_user.id, game_id
    )
    if existing_player:
        await message.answer("✅ Вы уже в игре! Ожидайте начала.")
        return

    # Check max players
    players = await player_repo.get_all_players(game_id)
    if len(players) >= 12:
        await message.answer("⚠️ В игре уже максимальное количество игроков (12).")
        return

    # Add player
    player = await player_repo.create(
        game_session_id=game_id,
        user_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name or "Игрок",
    )

    try:
        from bot.handlers.group import update_lobby_activity
        update_lobby_activity(game_id)
    except Exception:
        pass

    await message.answer(
        f"🎮 Вы присоединились к игре!\n"
        f"Ожидайте начала игры. Создатель запустит её, когда все будут готовы."
    )

    # Notify group
    display_name = message.from_user.mention_html()

    # Update player count
    players = await player_repo.get_all_players(game_id)
    player_count = len(players)

    try:
        await bot.send_message(
            game.chat_id,
            f"✅ {display_name} присоединился к игре!\n"
            f"👥 Игроков: {player_count}/12",
            parse_mode="HTML",
        )

        # Update lobby message if exists
        if game.lobby_message_id:
            from bot.keyboards.inline import lobby_with_start_keyboard
            bot_info = await bot.get_me()
            keyboard = lobby_with_start_keyboard(game_id, bot_info.username or "")

            player_list = "\n".join(
                f"• {p.first_name}" + (f" (@{p.username})" if p.username else "")
                for p in players
            )

            await bot.edit_message_text(
                f"🎮 <b>Игра «Бункер»</b>\n\n"
                f"👥 Игроков: {player_count}/12\n\n"
                f"<b>Участники:</b>\n{player_list}\n\n"
                f"Минимум для старта: 4 игрока",
                chat_id=game.chat_id,
                message_id=game.lobby_message_id,
                reply_markup=keyboard,
                parse_mode="HTML",
            )
    except Exception as e:
        logger.error(f"Could not update group: {e}")


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    """Handle regular /start command."""
    await message.answer(
        "👋 Привет! Я бот для игры «Бункер».\n\n"
        "🎮 <b>Как играть:</b>\n"
        "1. Добавьте меня в групповой чат\n"
        "2. Используйте /game для создания игры\n"
        "3. Игроки присоединяются через кнопку\n"
        "4. Создатель запускает игру\n\n"
        "📋 <b>Команды:</b>\n"
        "/game - Создать игру (в группе)\n"
        "/add_card - Добавить карту (для админов)\n"
        "/del_card - Удалить карту (для админов)\n"
        "/cards - Кастомные карты группы\n"
        "/mycard - Ваша персональная карта\n"
        "/leave - Покинуть игру\n"
        "/status - Статус текущей игры\n"
        "/scenario - Посмотреть сценарий\n"
        "/stats - Ваша статистика\n"
        "/top - Таблица лидеров\n"
        "/rules - Правила игры",
        parse_mode="HTML",
    )


@router.message(Command("rules"))
async def cmd_rules(message: Message) -> None:
    """Show game rules."""
    rules_text = """
📖 <b>Правила игры «Бункер»</b>

<b>🎯 Цель:</b>
Убедить других игроков, что именно ВЫ должны попасть в бункер и выжить после катастрофы.

<b>🎮 Ход игры:</b>
1️⃣ Каждый получает карту персонажа с характеристиками
2️⃣ Каждый раунд игроки раскрывают одну характеристику
3️⃣ После раскрытия — обсуждение и голосование
4️⃣ Игрок с большинством голосов покидает бункер
5️⃣ Игра идёт пока не останется нужное число выживших

<b>🃏 Характеристики:</b>
👤 Пол/Возраст — раскрывается в 1 раунде
💼 Профессия — раскрывается во 2 раунде
❤️ Здоровье, 😨 Фобия, 🎭 Черта, 🎯 Хобби, 🎒 Багаж

<b>💡 Советы:</b>
• Аргументируйте свою полезность для выживания
• Указывайте на слабости других
• Объединяйтесь с другими игроками
• Блефуйте о скрытых характеристиках!
"""
    await message.answer(rules_text.strip(), parse_mode="HTML")


@router.message(Command("status"))
async def cmd_status(message: Message, session: AsyncSession) -> None:
    """Show current game status."""
    if not message.from_user:
        return

    player_repo = PlayerRepository(session)
    game_repo = GameRepository(session)

    player = await player_repo.get_active_player_by_user(message.from_user.id)
    if not player:
        await message.answer("❌ Вы не участвуете в активной игре.")
        return

    game = await game_repo.get_by_id(player.game_session_id)
    if not game:
        await message.answer("❌ Игра не найдена.")
        return

    if game.state == GameState.LOBBY:
        players = await player_repo.get_all_players(game.id)
        await message.answer(
            f"⏳ <b>Игра ещё не началась</b>\n\n"
            f"👥 Игроков в лобби: {len(players)}/12\n"
            f"Ожидаем запуска от создателя.",
            parse_mode="HTML",
        )
        return

    if game.state == GameState.GAME_OVER:
        await message.answer("🏁 Игра завершена.")
        return

    alive_players = await player_repo.get_alive_players(game.id)
    all_players = await player_repo.get_all_players(game.id)
    bunker_capacity = get_survivor_count(len(all_players))

    status_text = format_game_status(
        current_round=game.current_round,
        alive_count=len(alive_players),
        total_players=len(all_players),
        bunker_capacity=bunker_capacity,
    )

    # Add phase info
    phase_info = {
        GameState.ROUND_REVEAL: "🔍 Фаза раскрытия карт",
        GameState.ROUND_DISCUSSION: "💬 Фаза обсуждения",
        GameState.VOTING: "🗳 Фаза голосования",
    }
    current_phase = phase_info.get(game.state, "")

    # Add pending players info
    game_engine = GameEngine(session)
    if game.state == GameState.ROUND_REVEAL:
        pending = await game_engine.get_pending_reveals(game.id)
        if pending:
            pending_names = ", ".join(
                f"@{p.username}" if p.username else p.first_name for p in pending
            )
            current_phase += f"\n⏳ Ожидаем: {pending_names}"

    await message.answer(f"{status_text}\n\n{current_phase}", parse_mode="HTML")


@router.message(Command("scenario"))
async def cmd_scenario(message: Message, session: AsyncSession) -> None:
    """Show current game scenario."""
    if not message.from_user:
        return

    player_repo = PlayerRepository(session)
    game_repo = GameRepository(session)

    player = await player_repo.get_active_player_by_user(message.from_user.id)
    if not player:
        await message.answer("❌ Вы не участвуете в активной игре.")
        return

    game = await game_repo.get_by_id(player.game_session_id)
    if not game:
        await message.answer("❌ Игра не найдена.")
        return

    if game.state == GameState.LOBBY:
        await message.answer("⏳ Игра ещё не началась. Сценарий будет доступен после старта.")
        return

    cataclysm = game.cataclysm or "Неизвестная катастрофа"
    bunker = game.bunker_condition or "Стандартный бункер"

    await message.answer(
        f"☢️ <b>КАТАКЛИЗМ:</b>\n{cataclysm}\n\n"
        f"🏠 <b>БУНКЕР:</b>\n{bunker}",
        parse_mode="HTML",
    )


@router.message(Command("stats"))
async def cmd_stats(message: Message, session: AsyncSession) -> None:
    """Show user statistics."""
    if not message.from_user:
        return

    stats_repo = StatsRepository(session)
    stats = await stats_repo.get_or_create(
        user_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name or "Игрок",
    )

    await message.answer(format_user_stats(stats), parse_mode="HTML")


@router.message(Command("top"))
async def cmd_top(message: Message, session: AsyncSession) -> None:
    """Show leaderboard."""
    if not message.from_user:
        return

    stats_repo = StatsRepository(session)
    top_players = await stats_repo.get_top_players(limit=10)

    await message.answer(format_leaderboard(top_players), parse_mode="HTML")


@router.message(Command("leave"))
async def cmd_leave(message: Message, bot: Bot, session: AsyncSession) -> None:
    """Leave the current game."""
    if not message.from_user:
        return

    player_repo = PlayerRepository(session)
    game_repo = GameRepository(session)

    # Find active game for this player
    player = await player_repo.get_active_player_by_user(message.from_user.id)
    if not player:
        await message.answer("❌ Вы не участвуете в активной игре.")
        return

    game = await game_repo.get_by_id(player.game_session_id)
    if not game:
        await message.answer("❌ Игра не найдена.")
        return

    # Check if player is creator
    is_creator = game.creator_user_id == message.from_user.id

    if game.state == GameState.LOBBY:
        # In lobby - just remove player
        await session.delete(player)
        await session.commit()
        await message.answer("👋 Вы покинули лобби.")

        # Update lobby message
        players = await player_repo.get_all_players(game.id)
        # Filter out leaving player
        players = [p for p in players if p.user_id != message.from_user.id]

        if is_creator and len(players) > 0:
            # Transfer creator to first player
            new_creator = players[0]
            await game_repo.update(game.id, creator_user_id=new_creator.user_id)
            creator_name = f"@{new_creator.username}" if new_creator.username else new_creator.first_name
            await bot.send_message(
                game.chat_id,
                f"👋 Создатель покинул игру.\n🎮 Новый создатель: {creator_name}",
                parse_mode="HTML",
            )
        elif is_creator and len(players) == 0:
            # No players left - cancel game
            await game_repo.update(game.id, state=GameState.GAME_OVER)
            await bot.send_message(
                game.chat_id,
                "🚫 Создатель покинул игру. Лобби закрыто.",
            )
            return

        # Update lobby message in group
        if game.lobby_message_id and len(players) > 0:
            from bot.keyboards.inline import lobby_with_start_keyboard
            bot_info = await bot.get_me()
            keyboard = lobby_with_start_keyboard(game.id, bot_info.username or "")
            player_list = "\n".join(
                f"• {p.first_name}" + (f" (@{p.username})" if p.username else "")
                for p in players
            )
            try:
                await bot.edit_message_text(
                    f"🎮 <b>Игра «Бункер»</b>\n\n"
                    f"👥 Игроков: {len(players)}/12\n\n"
                    f"<b>Участники:</b>\n{player_list}\n\n"
                    f"Минимум для старта: 4 игрока",
                    chat_id=game.chat_id,
                    message_id=game.lobby_message_id,
                    reply_markup=keyboard,
                    parse_mode="HTML",
                )
            except Exception:
                pass

    elif game.state != GameState.GAME_OVER:
        # Game in progress - mark player as left (not alive)
        await player_repo.update(player.id, is_alive=False)
        display_name = f"@{player.username}" if player.username else player.first_name

        await message.answer("👋 Вы покинули игру.")

        await bot.send_message(
            game.chat_id,
            f"🚪 <b>{display_name}</b> покинул игру.",
            parse_mode="HTML",
        )

        # Check if game should end
        from bot.services.game_engine import GameEngine
        game_engine = GameEngine(session)
        is_ended, reason = await game_engine.check_game_end(game.id)

        if is_ended:
            await game_engine.end_game(game.id, bot)

            # Record stats
            from bot.services.phase_manager import record_game_end_stats
            await record_game_end_stats(game.id, session, game.current_round)

            survivors = await player_repo.get_alive_players(game.id)
            survivor_names = ", ".join(
                f"@{p.username}" if p.username else p.first_name for p in survivors
            )
            await bot.send_message(
                game.chat_id,
                f"🏁 <b>ИГРА ОКОНЧЕНА!</b>\n\n{reason}\n\n"
                f"🎉 <b>Выжившие:</b>\n{survivor_names}",
                parse_mode="HTML",
            )
    else:
        await message.answer("❌ Игра уже завершена.")


@router.message(Command("mycard"))
async def cmd_my_cards(message: Message, session: AsyncSession) -> None:
    """Show player's current character card."""
    if not message.from_user:
        return

    player_repo = PlayerRepository(session)
    game_repo = GameRepository(session)

    # Find active game for this player
    player = await player_repo.get_active_player_by_user(message.from_user.id)
    if not player:
        await message.answer("❌ Вы не участвуете в активной игре.")
        return

    game = await game_repo.get_by_id(player.game_session_id)
    if not game or game.state == GameState.LOBBY:
        await message.answer("⏳ Игра ещё не началась.")
        return

    character = player.character_data
    if not character:
        await message.answer("❌ Карта персонажа не найдена.")
        return

    card_text = format_character_card(character, player.revealed_cards or [])
    await message.answer(card_text, parse_mode="HTML")


@router.message(Command("cards"))
async def cmd_cards_pm(message: Message) -> None:
    """Explain /cards vs /mycard in PM."""
    await message.answer(
        "ℹ️ <b>Информация по картам:</b>\n\n"
        "• <code>/mycard</code> — Посмотреть вашу карту персонажа в текущей игре.\n"
        "• <code>/cards</code> — Список кастомных карт группы (используйте в групповом чате).",
        parse_mode="HTML",
    )


@router.callback_query(ViewCardsCallback.filter())
async def view_cards_callback(
    callback: CallbackQuery,
    callback_data: ViewCardsCallback,
    session: AsyncSession,
) -> None:
    """Handle view cards button press."""
    if not callback.from_user:
        return

    player_repo = PlayerRepository(session)
    game_repo = GameRepository(session)

    game = await game_repo.get_by_id(callback_data.game_id)
    if not game:
        await callback.answer("❌ Игра не найдена.", show_alert=True)
        return

    player = await player_repo.get_by_user_and_game(
        callback.from_user.id, callback_data.game_id
    )
    if not player:
        await callback.answer("❌ Вы не в этой игре.", show_alert=True)
        return

    character = player.character_data
    if not character:
        await callback.answer("❌ Карта персонажа не найдена.", show_alert=True)
        return

    card_text = format_character_card(character, player.revealed_cards or [])
    await callback.answer()
    await callback.message.answer(card_text, parse_mode="HTML")


@router.callback_query(RevealCardCallback.filter())
async def reveal_card_callback(
    callback: CallbackQuery,
    callback_data: RevealCardCallback,
    bot: Bot,
    session: AsyncSession,
) -> None:
    """Handle card reveal from DM."""
    if not callback.from_user:
        return

    # Use async lock to prevent double-clicks
    lock = get_reveal_lock(callback_data.game_id, callback.from_user.id)
    if lock.locked():
        await callback.answer("⏳ Обработка...", show_alert=False)
        return

    async with lock:
        game_repo = GameRepository(session)
        player_repo = PlayerRepository(session)
        game_engine = GameEngine(session)

        game = await game_repo.get_by_id(callback_data.game_id)
        if not game:
            await callback.answer("❌ Игра не найдена.", show_alert=True)
            return

        if game.state != GameState.ROUND_REVEAL:
            await callback.answer("⚠️ Сейчас не фаза раскрытия!", show_alert=True)
            return

        player = await player_repo.get_by_user_and_game(
            callback.from_user.id, callback_data.game_id
        )
        if not player:
            await callback.answer("❌ Вы не в этой игре.", show_alert=True)
            return

        if player.has_revealed_this_round:
            await callback.answer("✅ Вы уже раскрыли карту в этом раунде.", show_alert=True)
            return

        # Process reveal
        try:
            card_key, card_value = await game_engine.process_reveal(
                player.id, callback_data.card_key
            )
        except ValueError as e:
            await callback.answer(f"⚠️ {e}", show_alert=True)
            return

        card_name = CARD_KEY_NAMES.get(card_key, card_key)
        await callback.answer(f"✅ Раскрыто: {card_name}")

        # Delete the message with buttons
        if callback.message:
            try:
                await callback.message.delete()
            except Exception:
                logger.warning("Failed to delete reveal button message")

        # Refresh player data and update the saved card message
        player = await player_repo.get_by_id(player.id)
        if player and player.character_data and player.card_message_id:
            card_text = format_character_card(player.character_data, player.revealed_cards or [])
            try:
                await bot.edit_message_text(
                    f"🎮 <b>Ваша карта</b>\n\n{card_text}",
                    chat_id=callback.from_user.id,
                    message_id=player.card_message_id,
                    parse_mode="HTML",
                )
            except Exception:
                logger.warning("Failed to edit card message, sending new one")
                # If edit fails, send new message
                await bot.send_message(
                    callback.from_user.id,
                    card_text,
                    parse_mode="HTML",
                )

        # Announce in group
        from bot.services.game_engine import CARD_EMOJI
        emoji = CARD_EMOJI.get(card_key, "📋")
        display_name = f"@{player.username}" if player.username else player.first_name
        await bot.send_message(
            game.chat_id,
            f"<b>{display_name}</b> раскрывает карту:\n{emoji} <b>{card_name}</b> — {card_value}",
            parse_mode="HTML",
        )

        await session.commit()
        # Check if all revealed and advance phase
        from bot.services.phase_manager import check_phase_advance
        await check_phase_advance(game.id, bot, session)


@router.callback_query(VoteCallback.filter())
async def vote_callback(
    callback: CallbackQuery,
    callback_data: VoteCallback,
    bot: Bot,
    session: AsyncSession,
) -> None:
    """Handle vote from DM."""
    if not callback.from_user:
        return

    # Use async lock to prevent double-clicks
    lock = get_vote_lock(callback_data.game_id, callback.from_user.id)
    if lock.locked():
        await callback.answer("⏳ Обработка...", show_alert=False)
        return

    async with lock:
        game_repo = GameRepository(session)
        player_repo = PlayerRepository(session)
        voting_service = VotingService(session)
        game_engine = GameEngine(session)

        game = await game_repo.get_by_id(callback_data.game_id)
        if not game:
            await callback.answer("❌ Игра не найдена.", show_alert=True)
            return

        if game.state != GameState.VOTING:
            await callback.answer("⚠️ Сейчас не время голосования!", show_alert=True)
            return

        # Check if already voted
        already_voted = await voting_service.has_voted(
            game.id, game.current_round, callback.from_user.id
        )
        if already_voted:
            await callback.answer("✅ Вы уже проголосовали!", show_alert=True)
            return

        # Record vote
        success = await voting_service.record_vote(
            game.id,
            game.current_round,
            callback.from_user.id,
            callback_data.target_user_id,
        )

        if not success:
            await callback.answer("⚠️ Не удалось записать голос.", show_alert=True)
            return

        # Get target name
        target_player = await player_repo.get_by_user_and_game(
            callback_data.target_user_id, game.id
        )
        target_name = "Неизвестный"
        if target_player:
            target_name = f"@{target_player.username}" if target_player.username else target_player.first_name

        await callback.answer(f"✅ Голос против {target_name}")

        # Delete the voting message
        if callback.message:
            try:
                await callback.message.delete()
            except Exception:
                logger.warning("Failed to delete voting message")

        # Check if all voted
        all_voted = await voting_service.check_all_voted(game.id, game.current_round)

        if all_voted:
            # Cancel voting timeout
            from bot.services.phase_manager import cancel_voting_timer
            cancel_voting_timer(game.id)
            
            # Delete "Голосование в ЛС" hint message if exists
            if game.vote_dm_hint_message_id:
                try:
                    await bot.delete_message(chat_id=game.chat_id, message_id=game.vote_dm_hint_message_id)
                except Exception:
                    logger.warning("Failed to delete vote hint message")

            # Process voting results
            results_text = await voting_service.format_vote_results(
                game.id, game.current_round
            )

            await bot.send_message(game.chat_id, results_text, parse_mode="HTML")

            # Determine and exile player
            exiled = await voting_service.determine_exiled(game.id, game.current_round)

            if exiled:
                exiled_player, vote_count, was_random = exiled
                await game_engine.exile_player(exiled_player.user_id, game.id)

                display_name = (
                    f"@{exiled_player.username}"
                    if exiled_player.username
                    else exiled_player.first_name
                )

                # Show tie info if resolved randomly
                tie_text = ""
                if was_random:
                    tied_players = await voting_service.get_tied_players(
                        game.id, game.current_round
                    )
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
                    pass

                # Show exiled player's full card
                if exiled_player.character_data:
                    full_card = format_character_card(
                        exiled_player.character_data,
                        list(CARD_KEY_NAMES.keys()),  # All revealed
                    )
                    await bot.send_message(
                        game.chat_id,
                        f"📋 <b>Полная карта изгнанного {display_name}:</b>\n\n{full_card}",
                        parse_mode="HTML",
                    )
            else:
                await bot.send_message(
                    game.chat_id,
                    "⚖️ <b>Ничья!</b> Никто не был изгнан в этом раунде.",
                    parse_mode="HTML",
                )

            # Check game end
            is_ended, reason = await game_engine.check_game_end(game.id)

            if is_ended:
                await game_engine.end_game(game.id)

                # Record stats for all players
                from bot.services.phase_manager import record_game_end_stats
                await record_game_end_stats(game.id, session, game.current_round)

                await session.commit()
                # Get survivors and all players
                survivors = await player_repo.get_alive_players(game.id)
                all_players = await player_repo.get_all_players(game.id)
                survivor_ids = {p.user_id for p in survivors}

                survivor_names = ", ".join(
                    f"@{p.username}" if p.username else p.first_name for p in survivors
                )

                from bot.services.game_engine import format_full_card
                import asyncio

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

                await asyncio.sleep(0.5)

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
                new_round = await game_engine.advance_to_next_round(game.id)
                await session.commit()
                from bot.services.phase_manager import start_reveal_phase
                await start_reveal_phase(game.id, new_round, bot, session)
        else:
            await session.commit()
            # Update vote count in group - edit existing message
            voted_count = await voting_service.get_voters_count(game.id, game.current_round)
            expected_count = await voting_service.get_expected_voters_count(game.id)

            if game.vote_message_id:
                timeout_mins = VOTING_TIMEOUT_SECONDS // 60
                try:
                    await bot.edit_message_text(
                        f"🗳 <b>Голосование!</b>\n"
                        f"Проголосуйте в ЛС с ботом.\n"
                        f"⏰ Таймаут: {timeout_mins} мин\n\n"
                        f"📊 Проголосовало: {voted_count}/{expected_count}",
                        chat_id=game.chat_id,
                        message_id=game.vote_message_id,
                        parse_mode="HTML",
                    )
                except Exception:
                    logger.warning("Failed to edit vote message")
