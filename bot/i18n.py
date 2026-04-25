"""Simple localization system for the bot."""

import json
import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Path to locales directory
LOCALES_DIR = Path(__file__).resolve().parent / "locales"

# Loaded translations cache
_translations: dict[str, dict[str, Any]] = {}

# Default language
DEFAULT_LANG = "ru"


def load_locale(lang: str) -> dict[str, Any]:
    """Load a locale file."""
    if lang in _translations:
        return _translations[lang]

    locale_file = LOCALES_DIR / f"{lang}.json"
    if not locale_file.exists():
        logger.warning(f"Locale file not found: {locale_file}")
        return {}

    try:
        with open(locale_file, encoding="utf-8") as f:
            data = json.load(f)
            _translations[lang] = data
            logger.info(f"Loaded locale: {lang}")
            return data
    except Exception as e:
        logger.error(f"Failed to load locale {lang}: {e}")
        return {}


def get_text(key: str, lang: str = DEFAULT_LANG, **kwargs) -> str:
    """
    Get localized text by key.
    
    Key format: "section.key" (e.g., "game.created", "errors.generic")
    Supports format string placeholders.
    
    Example:
        get_text("game.player_joined", player="@user", count=5, max_players=12)
    """
    translations = load_locale(lang)
    if not translations:
        translations = load_locale(DEFAULT_LANG)

    # Parse key (section.subkey)
    parts = key.split(".", 1)
    if len(parts) == 2:
        section, subkey = parts
        text = translations.get(section, {}).get(subkey)
    else:
        text = translations.get(key)

    if text is None:
        logger.warning(f"Missing translation for key: {key}")
        return key

    # Apply format substitutions
    if kwargs:
        try:
            return text.format(**kwargs)
        except KeyError as e:
            logger.warning(f"Missing format key {e} for translation {key}")
            return text

    return text


# Shorthand alias
_ = get_text


class Localized:
    """Helper class for accessing translations with a specific language."""

    def __init__(self, lang: str = DEFAULT_LANG):
        self.lang = lang

    def __call__(self, key: str, **kwargs) -> str:
        return get_text(key, self.lang, **kwargs)

    def get(self, key: str, **kwargs) -> str:
        return get_text(key, self.lang, **kwargs)


# Pre-load default locale on module import
load_locale(DEFAULT_LANG)
