import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import settings
from bot.keyboards.inline import (
    CARD_KEY_NAMES,
    AdminActionCallback,
    CancelGameCallback,
    SkipTimerCallback,
    StartGameCallback,
    admin_afk_keyboard,
    lobby_with_start_keyboard,
    reveal_keyboard,
)
from bot.services.game_engine import (
    GameEngine,
    format_character_card,
    format_game_status,
    get_kick_allowed_round,
    get_survivor_count,
)
from bot.services.phase_manager import (
    check_phase_advance,
    get_active_timers,
    start_reveal_phase,
    start_voting,
)
from database.models import CardCategory, GameState
from database.repositories.cards import CardRepository
from database.repositories.game import GameRepository
from database.repositories.player import PlayerRepository
from database.session import async_session_factory

logger = logging.getLogger(__name__)

router = Router()
router.message.filter(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))

# Constants from config
MIN_PLAYERS = settings.MIN_PLAYERS
MAX_PLAYERS = settings.MAX_PLAYERS
LOBBY_TIMEOUT_SECONDS = settings.LOBBY_TIMEOUT_SECONDS
MESSAGE_DELAY = settings.MESSAGE_DELAY
ADD_CARD_RATE_LIMIT = settings.ADD_CARD_RATE_LIMIT

# Rate limiting for /add_card: {user_id: [timestamps]}
import time
_add_card_timestamps: dict[int, list[float]] = {}


# Async lock to prevent simultaneous /game creations in the same chat
_game_creation_locks: dict[int, asyncio.Lock] = {}


def get_game_creation_lock(chat_id: int) -> asyncio.Lock:
    if chat_id not in _game_creation_locks:
        _game_creation_locks[chat_id] = asyncio.Lock()
    return _game_creation_locks[chat_id]


# Track last activity (joins) in lobby for timer reset
_lobby_last_activity: dict[int, float] = {}


def update_lobby_activity(game_id: int) -> None:
    """Update last activity timestamp for a lobby to reset auto-cancel timer."""
    _lobby_last_activity[game_id] = time.time()


async def safety_net_unpin_task(
    bot: Bot, chat_id: int, message_id: int, delay_seconds: int = 10800
) -> None:
    """Safety net task to unpin message after long delay (default 3 hours) in case game cleanup fails."""
    await asyncio.sleep(delay_seconds)
    try:
        await bot.unpin_chat_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass


@router.message(Command("game"))
async def cmd_game(message: Message, bot: Bot, session: AsyncSession) -> None:
    """Create a new game lobby in the group."""
    if not message.from_user:
        return

    async with get_game_creation_lock(message.chat.id):
        game_repo = GameRepository(session)

        # Check if there's already an active game in this chat
        existing_game = await game_repo.get_active_by_chat(message.chat.id)
        if existing_game:
            await message.reply(
                "⚠️ В этом чате уже есть активная игра!\n"
                "Дождитесь её завершения или используйте /cancel для отмены."
            )
            return

        # Create new game session
        game = await game_repo.create(
            chat_id=message.chat.id,
            creator_user_id=message.from_user.id,
        )

        # Auto-join creator as first player
        player_repo = PlayerRepository(session)
        await player_repo.create(
            game_session_id=game.id,
            user_id=message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name or "Создатель",
        )

        update_lobby_activity(game.id)

        creator_name = (
            f"@{message.from_user.username}"
            if message.from_user.username
            else message.from_user.first_name
        )

        bot_info = await bot.get_me()
        keyboard = lobby_with_start_keyboard(game.id, bot_info.username or "")

        lobby_msg = await message.answer(
            f"🎮 <b>Новая игра «Бункер» создана!</b>\n\n"
            f"👤 Создатель: {message.from_user.mention_html()}\n"
            f"👥 Игроков: 1/{MAX_PLAYERS}\n\n"
            f"<b>Участники:</b>\n• {message.from_user.first_name} ({creator_name})\n\n"
            f"Нажмите кнопку ниже, чтобы присоединиться.\n"
            f"Минимум игроков для старта: {MIN_PLAYERS}",
            reply_markup=keyboard,
            parse_mode="HTML",
        )

        # Save lobby message ID for later updates
        await game_repo.update(game.id, lobby_message_id=lobby_msg.message_id)

        # Pin lobby message and schedule safety net unpin
        try:
            await bot.pin_chat_message(message.chat.id, lobby_msg.message_id, disable_notification=True)
            asyncio.create_task(
                safety_net_unpin_task(bot, message.chat.id, lobby_msg.message_id)
            )
        except Exception:
            pass

        # Start lobby timeout task
        asyncio.create_task(lobby_timeout_task(game.id, message.chat.id, bot))


async def lobby_timeout_task(game_id: int, chat_id: int, bot: Bot) -> None:
    """Cancel lobby after timeout if game hasn't started, resetting on player joins."""
    while True:
        now = time.time()
        last_activity = _lobby_last_activity.get(game_id, now)
        elapsed = now - last_activity
        remaining = LOBBY_TIMEOUT_SECONDS - elapsed

        if remaining <= 0:
            break
        await asyncio.sleep(min(remaining, 10))

    _lobby_last_activity.pop(game_id, None)

    async with async_session_factory() as session:
        game_repo = GameRepository(session)
        player_repo = PlayerRepository(session)

        game = await game_repo.get_by_id(game_id)
        if not game or game.state != GameState.LOBBY:
            return

        # Auto-cancel lobby regardless of player count
        from bot.services.phase_manager import cleanup_game_state
        cleanup_game_state(game_id)

        # Unpin lobby message if pinned
        if game.lobby_message_id:
            try:
                await bot.unpin_chat_message(chat_id=chat_id, message_id=game.lobby_message_id)
            except Exception:
                pass

        await game_repo.update(game_id, state=GameState.GAME_OVER)
        await session.commit()

        players = await player_repo.get_all_players(game_id)
        if len(players) == 0:
            msg = "⏰ <b>Время вышло!</b>\nНикто не присоединился. Лобби закрыто."
        else:
            msg = (
                f"⏰ <b>Время вышло!</b>\n"
                f"Игра не была запущена. Лобби закрыто.\n"
                f"Используйте /game чтобы создать новую игру."
            )

        try:
            await bot.send_message(chat_id, msg, parse_mode="HTML")
        except Exception as e:
            logger.warning(f"Could not send timeout message: {e}")


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, session: AsyncSession) -> None:
    """Cancel the current game (creator, admins, or any player in lobby)."""
    if not message.from_user:
        return

    game_repo = GameRepository(session)
    player_repo = PlayerRepository(session)
    game = await game_repo.get_active_by_chat(message.chat.id)

    if not game:
        await message.reply("❌ В этом чате нет активной игры.")
        return

    # Permission check: creator and admins can always cancel.
    # During LOBBY, any joined player can also cancel.
    if message.from_user.id != game.creator_user_id:
        is_admin = False
        try:
            member = await message.chat.get_member(message.from_user.id)
            is_admin = member.status in ("administrator", "creator")
        except Exception:
            pass

        if not is_admin:
            if game.state != GameState.LOBBY:
                await message.reply("⚠️ Только создатель игры или админ может отменить начатую игру.")
                return
            # In lobby — check if user is a joined player
            player = await player_repo.get_by_user_and_game(
                message.from_user.id, game.id
            )
            if not player:
                await message.reply("⚠️ Только участники, создатель или админ могут отменить лобби.")
                return

    from bot.keyboards.inline import confirm_cancel_keyboard

    keyboard = confirm_cancel_keyboard(game.id)
    await message.reply(
        "⚠️ Вы уверены, что хотите отменить игру?\n"
        "Весь прогресс будет потерян.",
        reply_markup=keyboard,
    )


@router.callback_query(CancelGameCallback.filter())
async def cancel_game_callback(
    callback: CallbackQuery,
    callback_data: CancelGameCallback,
    bot: Bot,
    session: AsyncSession,
) -> None:
    """Handle game cancellation confirmation."""
    if not callback.from_user or not callback.message:
        return

    game_repo = GameRepository(session)
    game = await game_repo.get_by_id(callback_data.game_id)

    if not game:
        await callback.answer("❌ Игра не найдена.", show_alert=True)
        return

    # Check permissions: creator and admins can always cancel.
    # During LOBBY, any joined player can also cancel.
    if callback.from_user.id != game.creator_user_id:
        is_admin = False
        try:
            member = await bot.get_chat_member(game.chat_id, callback.from_user.id)
            is_admin = member.status in ("administrator", "creator")
        except Exception:
            pass

        if not is_admin:
            if game.state != GameState.LOBBY:
                await callback.answer("⚠️ Только создатель или админ может отменить начатую игру.", show_alert=True)
                return
            player_repo = PlayerRepository(session)
            player = await player_repo.get_by_user_and_game(
                callback.from_user.id, callback_data.game_id
            )
            if not player:
                await callback.answer("⚠️ Только участники, создатель или админ могут отменить лобби.", show_alert=True)
                return

    if callback_data.confirm:
        from bot.services.phase_manager import cleanup_game_state
        # Cancel the game
        await game_repo.update(game.id, state=GameState.GAME_OVER)
        await session.commit()

        # Stop timer if exists
        active_timers = get_active_timers()
        if game.id in active_timers:
            active_timers[game.id] = True
        cleanup_game_state(game.id)

        # Unpin messages
        for msg_id in (game.lobby_message_id, game.scenario_message_id, game.vote_message_id, game.reveal_message_id):
            if msg_id:
                try:
                    await bot.unpin_chat_message(chat_id=game.chat_id, message_id=msg_id)
                except Exception:
                    pass

        try:
            await callback.message.edit_text(
                "🚫 <b>Игра отменена.</b>",
                parse_mode="HTML",
            )
        except Exception:
            pass

        await callback.answer("Игра отменена.")
    else:
        # Don't cancel
        try:
            await callback.message.edit_text("✅ Отмена игры отменена. Игра продолжается!")
        except Exception:
            pass
        await callback.answer("Игра продолжается.")


@router.message(Command("add_card"))
async def cmd_add_card(
    message: Message, command: CommandObject, session: AsyncSession
) -> None:
    """Add a custom card to this group's card pool (admins only)."""
    if not message.from_user or not command.args:
        await message.reply(
            "📝 <b>Использование:</b>\n"
            "<code>/add_card категория текст</code>\n\n"
            "<b>Категории:</b> profession, health, phobia, trait, hobby, baggage, cataclysm, bunker\n\n"
            "<b>Пример:</b> <code>/add_card profession Космонавт</code>",
            parse_mode="HTML",
        )
        return

    # Check admin permissions
    is_admin = False
    try:
        member = await message.chat.get_member(message.from_user.id)
        is_admin = member.status in ("administrator", "creator")
    except Exception:
        pass

    if not is_admin:
        await message.reply("⚠️ Добавлять карты могут только администраторы группы.")
        return

    # Rate limiting
    user_id = message.from_user.id
    now = time.time()
    
    timestamps = _add_card_timestamps.get(user_id, [])
    timestamps = [t for t in timestamps if now - t < 60]
    
    if len(timestamps) >= ADD_CARD_RATE_LIMIT:
        _add_card_timestamps[user_id] = timestamps
        await message.reply(f"⏱ Слишком много карт! Лимит: {ADD_CARD_RATE_LIMIT} карт/минута.")
        return
        
    timestamps.append(now)
    _add_card_timestamps[user_id] = timestamps

    empty_keys = [k for k, v in _add_card_timestamps.items() if not v or all(now - t >= 60 for t in v)]
    for k in empty_keys:
        if k in _add_card_timestamps:
            del _add_card_timestamps[k]

    parts = command.args.split(maxsplit=1)
    if len(parts) < 2:
        await message.reply("⚠️ Укажите категорию и текст карты.")
        return

    category_str, raw_text = parts
    raw_text = raw_text.strip()

    if len(raw_text) > 200:
        await message.reply("⚠️ Слишком длинный текст карты (максимум 200 символов).")
        return

    if category_str.lower() == "action":
        await message.reply("⚠️ Добавление карт действий недоступно.")
        return

    try:
        category = CardCategory(category_str.lower())
    except ValueError:
        await message.reply(f"⚠️ Неизвестная категория: {category_str}")
        return

    import html
    # Normalize: strip, collapse extra whitespace, capitalize first letter, lowercase rest
    normalized = " ".join(raw_text.strip().split())
    if not normalized:
        await message.reply("⚠️ Текст карты не может быть пустым.")
        return
    formatted_text = html.escape(normalized.capitalize())

    card_repo = CardRepository(session)
    
    # Check for duplicates (case-insensitive)
    existing = await card_repo.get_by_text(message.chat.id, category, formatted_text)
    if existing:
        await message.reply(
            f"⚠️ <b>Карта уже существует!</b>\n\n"
            f"📁 Категория: <code>{category.value}</code>\n"
            f"📝 Текст: <i>{existing.text}</i> [ID: <code>{existing.id}</code>]",
            parse_mode="HTML",
        )
        return
    
    card = await card_repo.add_custom_card(
        chat_id=message.chat.id,
        category=category,
        text=formatted_text,
        created_by_user_id=message.from_user.id,
    )

    if card:
        await session.commit()
        await message.reply(
            f"✅ Карта добавлена!\n"
            f"📁 Категория: <code>{category.value}</code>\n"
            f"📝 Текст: <i>{formatted_text}</i> [ID: <code>{card.id}</code>]",
            parse_mode="HTML",
        )
    else:
        await message.reply("⚠️ Не удалось добавить карту.")


@router.message(Command("del_card"))
async def cmd_del_card(
    message: Message, command: CommandObject, session: AsyncSession
) -> None:
    """Delete a custom card by ID (admins only)."""
    if not message.from_user or not command.args:
        await message.reply(
            "📝 <b>Использование:</b>\n"
            "<code>/del_card ID_карты</code>\n\n"
            "Посмотреть список и ID карт группы: /cards",
            parse_mode="HTML",
        )
        return

    is_admin = False
    try:
        member = await message.chat.get_member(message.from_user.id)
        is_admin = member.status in ("administrator", "creator")
    except Exception:
        pass

    if not is_admin:
        await message.reply("⚠️ Удалять карты могут только администраторы группы.")
        return

    try:
        card_id = int(command.args.strip())
    except ValueError:
        await message.reply("⚠️ ID карты должен быть числом.")
        return

    card_repo = CardRepository(session)
    deleted = await card_repo.delete_card(card_id)
    if deleted:
        await session.commit()
        await message.reply(f"✅ Карта #{card_id} успешно удалена.")
    else:
        await message.reply(f"❌ Карта с ID #{card_id} не найдена.")


@router.message(Command("cards"))
async def cmd_cards(message: Message, session: AsyncSession) -> None:
    """Show custom cards for this group with IDs."""
    card_repo = CardRepository(session)
    cards = await card_repo.get_all_by_chat(message.chat.id)

    if not cards:
        await message.reply("📭 Нет пользовательских карт. Добавьте через /add_card")
        return

    by_category: dict[CardCategory, list[CustomCard]] = {}
    for card in cards:
        if card.category not in by_category:
            by_category[card.category] = []
        by_category[card.category].append(card)

    lines = ["📋 <b>Кастомные карты группы:</b>\n"]
    for category, card_list in by_category.items():
        formatted_list = [f"  • {c.text} [ID: <code>{c.id}</code>]" for c in card_list]
        lines.append(f"<b>{category.value}:</b>\n" + "\n".join(formatted_list))

    await message.reply("\n".join(lines), parse_mode="HTML")


@router.message(Command("status"))
async def cmd_status_group(message: Message, session: AsyncSession) -> None:
    """Show current game status in group."""
    game_repo = GameRepository(session)
    player_repo = PlayerRepository(session)

    game = await game_repo.get_active_by_chat(message.chat.id)
    if not game:
        await message.reply("❌ В этом чате нет активной игры.")
        return

    if game.state == GameState.LOBBY:
        players = await player_repo.get_all_players(game.id)
        await message.reply(
            f"⏳ <b>Лобби открыто</b>\n\n"
            f"👥 Игроков: {len(players)}/12\n"
            f"Минимум для старта: {MIN_PLAYERS}",
            parse_mode="HTML",
        )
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

    phase_info = {
        GameState.ROUND_REVEAL: "🔍 Раскрытие карт",
        GameState.ROUND_DISCUSSION: "💬 Обсуждение",
        GameState.VOTING: "🗳 Голосование",
        GameState.GAME_OVER: "🏁 Игра завершена",
    }
    current_phase = phase_info.get(game.state, "")

    await message.reply(f"{status_text}\n\n{current_phase}", parse_mode="HTML")


@router.message(Command("scenario"))
async def cmd_scenario_group(message: Message, session: AsyncSession) -> None:
    """Show current game scenario in group."""
    game_repo = GameRepository(session)

    game = await game_repo.get_active_by_chat(message.chat.id)
    if not game:
        await message.reply("❌ В этом чате нет активной игры.")
        return

    if game.state == GameState.LOBBY:
        await message.reply("⏳ Игра ещё не началась.")
        return

    cataclysm = game.cataclysm or "Неизвестная катастрофа"
    bunker = game.bunker_condition or "Стандартный бункер"

    await message.reply(
        f"☢️ <b>КАТАКЛИЗМ:</b>\n{cataclysm}\n\n"
        f"🏠 <b>БУНКЕР:</b>\n{bunker}",
        parse_mode="HTML",
    )


@router.callback_query(StartGameCallback.filter())
async def start_game_callback(
    callback: CallbackQuery,
    callback_data: StartGameCallback,
    bot: Bot,
    session: AsyncSession,
) -> None:
    """Handle the 'Start Game' button press."""
    if not callback.from_user or not callback.message:
        return

    game_repo = GameRepository(session)
    player_repo = PlayerRepository(session)

    game = await game_repo.get_by_id(callback_data.game_id)
    if not game:
        await callback.answer("❌ Игра не найдена.", show_alert=True)
        return

    if callback.from_user.id != game.creator_user_id:
        await callback.answer("⚠️ Только создатель может начать игру!", show_alert=True)
        return

    if game.state != GameState.LOBBY:
        await callback.answer("⚠️ Игра уже началась!", show_alert=True)
        return

    players = await player_repo.get_all_players(game.id)
    if len(players) < MIN_PLAYERS:
        await callback.answer(
            f"⚠️ Минимум {MIN_PLAYERS} игрока, сейчас: {len(players)}",
            show_alert=True,
        )
        return

    await callback.answer("🎮 Запускаем игру...")

    # Start the game
    game_engine = GameEngine(session)
    cataclysm, bunker, players_with_cards = await game_engine.start_game(game.id)

    # Send scenario to group
    scenario_text = (
        f"☢️ <b>КАТАКЛИЗМ:</b>\n{cataclysm}\n\n"
        f"🏠 <b>БУНКЕР:</b>\n{bunker}\n\n"
        f"👥 <b>Игроков: {len(players_with_cards)}</b>"
    )

    scenario_msg = await bot.send_message(game.chat_id, scenario_text, parse_mode="HTML")

    # Save scenario_message_id to unpin it later
    await game_repo.update(game.id, scenario_message_id=scenario_msg.message_id)

    # Unpin lobby message if pinned
    if game.lobby_message_id:
        try:
            await bot.unpin_chat_message(chat_id=game.chat_id, message_id=game.lobby_message_id)
        except Exception:
            pass

    try:
        await bot.pin_chat_message(game.chat_id, scenario_msg.message_id, disable_notification=True)
        asyncio.create_task(
            safety_net_unpin_task(bot, game.chat_id, scenario_msg.message_id)
        )
    except Exception:
        pass

    await asyncio.sleep(MESSAGE_DELAY)

    # Send character cards to players in DM and save message IDs
    for player in players_with_cards:
        try:
            card_text = format_character_card(player.character_data, [])
            keyboard = reveal_keyboard(game.id, 1, [])  # Round 1

            card_msg = await bot.send_message(
                player.user_id,
                f"🎮 <b>Игра началась!</b>\n\n{card_text}\n\n"
                f"📢 <b>Раунд 1:</b> Раскройте пол и возраст!",
                parse_mode="HTML",
                reply_markup=keyboard,
            )
            # Save message ID for later editing
            await player_repo.update(player.id, card_message_id=card_msg.message_id)
            await asyncio.sleep(MESSAGE_DELAY)
        except Exception as e:
            logger.error(f"Could not send card to user {player.user_id}: {e}")

    # Update lobby message
    try:
        await callback.message.edit_text(
            f"🎮 <b>Игра началась!</b> Раунд 1, игроков: {len(players_with_cards)}",
            parse_mode="HTML",
        )
    except Exception:
        pass

    # Send reveal waiting message
    pending = await game_engine.get_pending_reveals(game.id)
    pending_names = ", ".join(f"@{p.username}" if p.username else p.first_name for p in pending)

    reveal_msg = await bot.send_message(
        game.chat_id,
        f"⏳ <b>Раунд 1 — Ожидаем:</b>\n{pending_names}",
        parse_mode="HTML",
        reply_markup=admin_afk_keyboard(game.id, can_kick=False),
    )

    await game_repo.update(game.id, reveal_message_id=reveal_msg.message_id)
    await session.commit()


@router.callback_query(AdminActionCallback.filter())
async def admin_action_callback(
    callback: CallbackQuery,
    callback_data: AdminActionCallback,
    bot: Bot,
    session: AsyncSession,
) -> None:
    """Handle admin actions (remind, force reveal, kick)."""
    if not callback.from_user:
        return

    game_repo = GameRepository(session)
    player_repo = PlayerRepository(session)

    game = await game_repo.get_by_id(callback_data.game_id)
    if not game:
        await callback.answer("❌ Игра не найдена.", show_alert=True)
        return

    if callback.from_user.id != game.creator_user_id:
        await callback.answer("⚠️ Только создатель!", show_alert=True)
        return

    game_engine = GameEngine(session)
    action = callback_data.action

    if action == "remind":
        pending = await game_engine.get_pending_reveals(game.id)
        for player in pending:
            try:
                await bot.send_message(
                    player.user_id,
                    f"⏰ Напоминание! Раскройте карту в раунде {game.current_round}.",
                )
            except Exception:
                pass
        await session.commit()
        await callback.answer(f"📢 Напоминания отправлены ({len(pending)})")

    elif action == "force_reveal":
        pending = await game_engine.get_pending_reveals(game.id)
        revealed_info = []

        for player in pending:
            result = await game_engine.force_reveal_for_round(player.user_id, game.id)
            if result:
                card_key, card_value = result
                card_name = CARD_KEY_NAMES.get(card_key, card_key)
                name = f"@{player.username}" if player.username else player.first_name
                revealed_info.append(f"{name}: {card_name} — {card_value}")
                try:
                    await bot.send_message(
                        player.user_id,
                        f"🎲 <b>Ваша карта была раскрыта принудительно:</b>\n<b>{card_name}</b> — {card_value}",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass

        await session.commit()
        if revealed_info:
            await bot.send_message(
                game.chat_id,
                "🎲 <b>Принудительное раскрытие:</b>\n" + "\n".join(revealed_info),
                parse_mode="HTML",
            )

        await callback.answer(f"🎲 Раскрыто: {len(revealed_info)}")
        await check_phase_advance(game.id, bot, session)

    elif action == "kick":
        all_players = await player_repo.get_all_players(game.id)
        kick_round = get_kick_allowed_round(len(all_players))

        if game.current_round < kick_round:
            await callback.answer(f"⚠️ Кик доступен с раунда {kick_round}!", show_alert=True)
            return

        pending = await game_engine.get_pending_reveals(game.id)
        kicked = []

        for player in pending:
            await game_engine.kick_player(player.user_id, game.id)
            kicked.append(f"@{player.username}" if player.username else player.first_name)
            try:
                await bot.send_message(player.user_id, "🚫 Вы кикнуты за АФК.")
            except Exception:
                pass

        await session.commit()
        if kicked:
            await bot.send_message(
                game.chat_id,
                f"🚫 <b>Кикнуты за АФК:</b> " + ", ".join(kicked),
                parse_mode="HTML",
            )

        await callback.answer(f"🚫 Кикнуто: {len(kicked)}")

        # Check if game should end after kicking AFK players
        is_ended, reason = await game_engine.check_game_end(game.id)
        if is_ended:
            await game_engine.end_game(game.id, bot)
            from bot.services.phase_manager import record_game_end_stats
            await record_game_end_stats(game.id, session, game.current_round)
            await session.commit()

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
            await check_phase_advance(game.id, bot, session)


@router.callback_query(SkipTimerCallback.filter())
async def skip_timer_callback(
    callback: CallbackQuery,
    callback_data: SkipTimerCallback,
    bot: Bot,
    session: AsyncSession,
) -> None:
    """Skip the discussion timer."""
    if not callback.from_user:
        return

    game_repo = GameRepository(session)
    game = await game_repo.get_by_id(callback_data.game_id)

    if not game:
        await callback.answer("❌ Игра не найдена.", show_alert=True)
        return

    if callback.from_user.id != game.creator_user_id:
        await callback.answer("⚠️ Только создатель!", show_alert=True)
        return

    # Cancel the timer
    active_timers = get_active_timers()
    active_timers[callback_data.game_id] = True

    await callback.answer("⏭ Пропускаем...")

    # Delete the timer message
    try:
        await callback.message.delete()
    except Exception:
        pass

    if game.current_round <= 2:
        # Go to next round
        game_engine = GameEngine(session)
        new_round = await game_engine.advance_to_next_round(game.id)
        await session.commit()
        await start_reveal_phase(game.id, new_round, bot, session)
    else:
        # Start voting
        await session.commit()
        await start_voting(game.id, bot, session)


@router.callback_query(F.data.startswith("startvote:"))
async def start_voting_callback(callback: CallbackQuery, bot: Bot, session: AsyncSession) -> None:
    """Legacy voting start (kept for compatibility)."""
    if not callback.from_user or not callback.data:
        return

    game_id = int(callback.data.split(":")[1])
    game_repo = GameRepository(session)

    game = await game_repo.get_by_id(game_id)
    if not game or callback.from_user.id != game.creator_user_id:
        await callback.answer("⚠️", show_alert=True)
        return

    if game.state != GameState.ROUND_DISCUSSION:
        await callback.answer("⚠️ Не время!", show_alert=True)
        return

    await callback.answer("🗳")
    await start_voting(game_id, bot, session)


@router.message(Command("rules"))
async def cmd_rules_group(message: Message) -> None:
    """Show game rules in group."""
    from bot.handlers.private import cmd_rules
    await cmd_rules(message)


@router.message(Command("stats"))
async def cmd_stats_group(message: Message, session: AsyncSession) -> None:
    """Show user stats in group."""
    from bot.handlers.private import cmd_stats
    await cmd_stats(message, session)


@router.message(Command("top"))
async def cmd_top_group(message: Message, session: AsyncSession) -> None:
    """Show leaderboard in group."""
    from bot.handlers.private import cmd_top
    await cmd_top(message, session)


@router.message(Command("leave"))
async def cmd_leave_group(message: Message, bot: Bot, session: AsyncSession) -> None:
    """Leave game from group."""
    from bot.handlers.private import cmd_leave
    await cmd_leave(message, bot, session)
