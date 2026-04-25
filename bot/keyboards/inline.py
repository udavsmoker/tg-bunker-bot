from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.models import Player


# === CallbackData Factories ===


class JoinGameCallback(CallbackData, prefix="join"):
    game_id: int


class StartGameCallback(CallbackData, prefix="start"):
    game_id: int


class RevealCardCallback(CallbackData, prefix="reveal"):
    game_id: int
    card_key: str


class VoteCallback(CallbackData, prefix="vote"):
    game_id: int
    target_user_id: int


class AdminActionCallback(CallbackData, prefix="admin"):
    game_id: int
    action: str  # remind, force_reveal, kick


class SkipTimerCallback(CallbackData, prefix="skip"):
    game_id: int


class ViewCardsCallback(CallbackData, prefix="cards"):
    game_id: int


class CancelGameCallback(CallbackData, prefix="cancel"):
    game_id: int
    confirm: bool  # True = yes, False = no


# === Keyboard Builders ===


def lobby_keyboard(game_id: int, bot_username: str) -> InlineKeyboardMarkup:
    """Keyboard for lobby message in group with deep link button."""
    join_url = f"https://t.me/{bot_username}?start=game_{game_id}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎮 Присоединиться к игре",
                    url=join_url,
                )
            ]
        ]
    )


def creator_start_keyboard(game_id: int) -> InlineKeyboardMarkup:
    """Keyboard for game creator to start the game."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="▶️ Начать игру",
                    callback_data=StartGameCallback(game_id=game_id).pack(),
                )
            ]
        ]
    )


def lobby_with_start_keyboard(
    game_id: int, bot_username: str
) -> InlineKeyboardMarkup:
    """Combined lobby keyboard with join link and start button."""
    join_url = f"https://t.me/{bot_username}?start=game_{game_id}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎮 Присоединиться",
                    url=join_url,
                )
            ],
            [
                InlineKeyboardButton(
                    text="▶️ Начать игру",
                    callback_data=StartGameCallback(game_id=game_id).pack(),
                )
            ],
        ]
    )


# Card key to Russian name mapping
CARD_KEY_NAMES = {
    "bio": "Пол/Возраст",
    "profession": "Профессия",
    "health": "Здоровье",
    "phobia": "Фобия",
    "trait": "Черта характера",
    "hobby": "Хобби",
    "baggage": "Багаж",
}


def reveal_keyboard(
    game_id: int, current_round: int, available_cards: list[str]
) -> InlineKeyboardMarkup:
    """
    Keyboard for player to reveal a characteristic in DMs.
    Round 1: bio (gender + age)
    Round 2: profession
    Round 3+: player's choice
    """
    buttons = []

    if current_round == 1:
        # Round 1: only bio (gender + age)
        buttons.append([
            InlineKeyboardButton(
                text="👤 Раскрыть Пол/Возраст",
                callback_data=RevealCardCallback(game_id=game_id, card_key="bio").pack(),
            )
        ])
    elif current_round == 2:
        # Round 2: only profession
        buttons.append([
            InlineKeyboardButton(
                text="📋 Раскрыть Профессию",
                callback_data=RevealCardCallback(game_id=game_id, card_key="profession").pack(),
            )
        ])
    else:
        # Round 3+: player's choice from remaining cards
        for card_key in available_cards:
            if card_key in CARD_KEY_NAMES:
                buttons.append([
                    InlineKeyboardButton(
                        text=f"📋 {CARD_KEY_NAMES[card_key]}",
                        callback_data=RevealCardCallback(game_id=game_id, card_key=card_key).pack(),
                    )
                ])

    # Add view cards button
    buttons.append([
        InlineKeyboardButton(
            text="🎭 Посмотреть мои карты",
            callback_data=ViewCardsCallback(game_id=game_id).pack(),
        )
    ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def view_cards_keyboard(game_id: int) -> InlineKeyboardMarkup:
    """Simple keyboard with just the view cards button."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎭 Посмотреть мои карты",
                    callback_data=ViewCardsCallback(game_id=game_id).pack(),
                )
            ]
        ]
    )


def vote_keyboard(
    game_id: int, candidates: list[Player]
) -> InlineKeyboardMarkup:
    """Keyboard for voting in DMs."""
    buttons = []
    for i, player in enumerate(candidates):
        display_name = player.first_name
        if player.username:
            display_name = f"@{player.username}"
        # Add number emoji for easier identification
        num_emoji = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
        emoji = num_emoji[i] if i < len(num_emoji) else "🗳"
        buttons.append([
            InlineKeyboardButton(
                text=f"{emoji} {display_name}",
                callback_data=VoteCallback(game_id=game_id, target_user_id=player.user_id).pack(),
            )
        ])

    # Add view cards button
    buttons.append([
        InlineKeyboardButton(
            text="🎭 Посмотреть мои карты",
            callback_data=ViewCardsCallback(game_id=game_id).pack(),
        )
    ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def group_vote_keyboard(
    game_id: int, candidates: list[Player]
) -> InlineKeyboardMarkup:
    """Keyboard for voting in group chat (compact version)."""
    buttons = []
    row = []
    for i, player in enumerate(candidates):
        num_emoji = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
        emoji = num_emoji[i] if i < len(num_emoji) else str(i + 1)
        row.append(
            InlineKeyboardButton(
                text=emoji,
                callback_data=VoteCallback(game_id=game_id, target_user_id=player.user_id).pack(),
            )
        )
        # 5 buttons per row max
        if len(row) >= 5:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_afk_keyboard(
    game_id: int, can_kick: bool = False
) -> InlineKeyboardMarkup:
    """Admin buttons for handling AFK players."""
    buttons = [
        [
            InlineKeyboardButton(
                text="📢 Напомнить молчунам",
                callback_data=AdminActionCallback(game_id=game_id, action="remind").pack(),
            )
        ],
        [
            InlineKeyboardButton(
                text="🎲 Принудительно вскрыть",
                callback_data=AdminActionCallback(game_id=game_id, action="force_reveal").pack(),
            )
        ],
    ]

    if can_kick:
        buttons.append([
            InlineKeyboardButton(
                text="🚫 Кикнуть АФК",
                callback_data=AdminActionCallback(game_id=game_id, action="kick").pack(),
            )
        ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def skip_timer_keyboard(game_id: int) -> InlineKeyboardMarkup:
    """Button for leader to skip the discussion timer."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⏭ Продолжить",
                    callback_data=SkipTimerCallback(game_id=game_id).pack(),
                )
            ]
        ]
    )


def go_to_bot_keyboard(bot_username: str) -> InlineKeyboardMarkup:
    """Button to redirect player to bot DMs."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📱 Перейти в бота",
                    url=f"https://t.me/{bot_username}",
                )
            ]
        ]
    )


def confirm_cancel_keyboard(game_id: int) -> InlineKeyboardMarkup:
    """Confirmation keyboard for cancelling a game."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Да, отменить",
                    callback_data=CancelGameCallback(game_id=game_id, confirm=True).pack(),
                ),
                InlineKeyboardButton(
                    text="❌ Нет",
                    callback_data=CancelGameCallback(game_id=game_id, confirm=False).pack(),
                ),
            ]
        ]
    )


__all__ = [
    "JoinGameCallback",
    "StartGameCallback",
    "RevealCardCallback",
    "VoteCallback",
    "AdminActionCallback",
    "SkipTimerCallback",
    "ViewCardsCallback",
    "CancelGameCallback",
    "CARD_KEY_NAMES",
    "lobby_keyboard",
    "creator_start_keyboard",
    "lobby_with_start_keyboard",
    "reveal_keyboard",
    "view_cards_keyboard",
    "vote_keyboard",
    "group_vote_keyboard",
    "admin_afk_keyboard",
    "skip_timer_keyboard",
    "go_to_bot_keyboard",
    "confirm_cancel_keyboard",
]
