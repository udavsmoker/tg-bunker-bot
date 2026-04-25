"""Tests for i18n localization system."""

import pytest

from bot.i18n import get_text, Localized, _


class TestI18n:
    """Tests for localization functions."""

    def test_get_simple_text(self):
        """Test getting simple text."""
        text = get_text("errors.generic")
        assert "ошибка" in text.lower()

    def test_get_text_with_format(self):
        """Test getting text with format substitution."""
        text = get_text("game.player_joined", player="@testuser", count=5, max_players=12)
        assert "@testuser" in text
        assert "5" in text
        assert "12" in text

    def test_get_missing_key(self):
        """Test getting missing key returns key."""
        text = get_text("nonexistent.key")
        assert text == "nonexistent.key"

    def test_shorthand_alias(self):
        """Test the _ shorthand alias."""
        text = _("buttons.start")
        assert "Начать" in text

    def test_localized_class(self):
        """Test Localized helper class."""
        loc = Localized("ru")
        text = loc("game.not_found")
        assert "не найдена" in text.lower()

    def test_nested_keys(self):
        """Test accessing nested keys."""
        text = get_text("cards.profession")
        assert text == "Профессия"
