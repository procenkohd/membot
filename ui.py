"""Общие элементы интерфейса бота.

Кнопка отмены лежит здесь, а не в bot.py, потому что её текст нужен сразу трём
модулям: bot.py ловит нажатие глобальным хендлером, а сценарии переписки и
стикеров показывают её, пока держат состояние. Раньше текст дублировался
вручную с комментарием «обязан совпадать» — достаточно было опечатки, чтобы
выход из сценария перестал работать.
"""

from aiogram import Bot
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

BTN_CANCEL = "✖️ Отмена"

cancel_kb = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=BTN_CANCEL)]],
    resize_keyboard=True,
)


SHARE_MODES = frozenset({"custom", "random", "news", "quote", "card", "document", "degrade", "chat", "pack", "download", "speech"})
_BOT_USERNAME: str | None = None


async def bot_link(bot: Bot, mode: str) -> str:
    """HTML link in the message caption, with no user or image id in the URL."""
    global _BOT_USERNAME
    if mode not in SHARE_MODES:
        raise ValueError(mode)
    if not _BOT_USERNAME:
        try:
            _BOT_USERNAME = (await bot.get_me()).username
        except Exception:
            pass
    username = _BOT_USERNAME or "randomem_bot"
    return f"https://t.me/{username}?start=make_{mode}"


async def bot_caption(bot: Bot, mode: str) -> str:
    label = "📥 Скачать свой видос в Никеланджело" if mode == "download" else "Сделано в Никеланджело"
    return f'<a href="{await bot_link(bot, mode)}">{label}</a>'
