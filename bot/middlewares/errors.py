"""Error handling middleware and utilities."""

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot
from aiogram.types import CallbackQuery, ErrorEvent, Message, TelegramObject, Update

logger = logging.getLogger(__name__)


class ErrorHandlerMiddleware(BaseMiddleware):
    """Middleware that catches exceptions and notifies users."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        try:
            return await handler(event, data)
        except Exception as e:
            logger.exception(f"Error handling update: {e}")
            
            # Try to notify user about the error
            bot: Bot = data.get("bot")
            if bot and isinstance(event, Update):
                await self._notify_user(bot, event, e)
            
            # Re-raise to let aiogram handle it
            raise

    async def _notify_user(self, bot: Bot, update: Update, error: Exception) -> None:
        """Try to send error notification to user."""
        error_text = "❌ Произошла ошибка. Попробуйте ещё раз."
        
        try:
            if update.message:
                await update.message.reply(error_text)
            elif update.callback_query:
                await update.callback_query.answer(
                    "❌ Произошла ошибка. Попробуйте ещё раз.",
                    show_alert=True
                )
        except Exception as notify_error:
            logger.warning(f"Could not notify user about error: {notify_error}")


async def global_error_handler(event: ErrorEvent) -> bool:
    """Global error handler for dispatcher."""
    logger.exception(
        f"Exception while handling update {event.update}: {event.exception}"
    )
    
    update = event.update
    
    # Try to notify user
    try:
        if update.message:
            await update.message.reply(
                "❌ Произошла внутренняя ошибка. Попробуйте позже."
            )
        elif update.callback_query:
            await update.callback_query.answer(
                "❌ Ошибка! Попробуйте ещё раз.",
                show_alert=True,
            )
    except Exception:
        pass
    
    # Return True to suppress the error (don't propagate)
    return True


class ThrottlingMiddleware(BaseMiddleware):
    """Simple throttling middleware to prevent spam."""

    def __init__(self, rate_limit: float = 0.5):
        self.rate_limit = rate_limit
        self._last_call: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        import time

        user_id = None
        if isinstance(event, Message) and event.from_user:
            user_id = event.from_user.id
        elif isinstance(event, CallbackQuery) and event.from_user:
            user_id = event.from_user.id

        if user_id:
            now = time.time()
            last = self._last_call.get(user_id, 0)
            
            if now - last < self.rate_limit:
                # Too fast, ignore
                if isinstance(event, CallbackQuery):
                    await event.answer("⏳ Слишком быстро! Подождите.")
                return None
            
            self._last_call[user_id] = now
            
            # Cleanup old entries periodically
            if len(self._last_call) > 10000:
                cutoff = now - 60
                self._last_call = {
                    k: v for k, v in self._last_call.items() if v > cutoff
                }

        return await handler(event, data)
