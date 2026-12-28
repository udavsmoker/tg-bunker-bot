"""Shuffle Bag implementation for fair card distribution.

Each group (chat_id) gets its own set of shuffle bags, one per card category.
Cards are drawn without repetition until the bag is empty, then it refills.
This ensures all cards get played before any repeats.
"""

import random
from typing import Any

import logging

logger = logging.getLogger(__name__)


class ShuffleBag:
    """A bag of items that are drawn without replacement.
    
    When the bag is empty, it refills with the original items and reshuffles.
    """

    def __init__(self, items: list[Any]):
        self._original_items = list(items)
        self._bag: list[Any] = []
        self._refill()

    def _refill(self) -> None:
        """Refill and shuffle the bag."""
        self._bag = list(self._original_items)
        random.shuffle(self._bag)

    def draw(self, exclude: set[str] | None = None) -> Any:
        """Draw one item from the bag, excluding items in the exclude set.
        
        Args:
            exclude: Set of items to skip (e.g., already assigned to other players).
            
        Returns:
            A random item from the bag.
        """
        if exclude:
            # Try to find a non-excluded item in the current bag
            available = [
                item for item in self._bag if getattr(item, "text", item) not in exclude
            ]
            if available:
                chosen = random.choice(available)
                self._bag.remove(chosen)
                return chosen
            
            # Bag exhausted for non-excluded items, try from full pool
            all_available = [
                item
                for item in self._original_items
                if getattr(item, "text", item) not in exclude
            ]
            if all_available:
                # Refill and pick from available
                self._refill()
                chosen = random.choice(all_available)
                if chosen in self._bag:
                    self._bag.remove(chosen)
                return chosen
            
            # Everything is excluded, fall back to any item
            logger.warning("ShuffleBag: all items excluded, falling back to random choice")
            if self._bag:
                return self._bag.pop()
            self._refill()
            return self._bag.pop()
        
        # Normal draw without exclusions
        if not self._bag:
            self._refill()
        return self._bag.pop()

    def update_pool(self, items: list[Any]) -> None:
        """Update the pool of items (e.g., when custom cards change)."""
        self._original_items = list(items)
        # Don't reset current bag, just update for next refill

    @property
    def remaining(self) -> int:
        return len(self._bag)

    @property
    def pool_size(self) -> int:
        return len(self._original_items)


# Global storage: {chat_id: {category: ShuffleBag}}
_group_bags: dict[int, dict[str, ShuffleBag]] = {}


def get_or_create_bag(chat_id: int, category: str, items: list[Any]) -> ShuffleBag:
    """Get or create a shuffle bag for a specific group and category."""
    if chat_id not in _group_bags:
        _group_bags[chat_id] = {}
    
    group_bags = _group_bags[chat_id]
    
    if category not in group_bags:
        group_bags[category] = ShuffleBag(items)
    else:
        # Update pool in case custom cards were added/removed
        bag = group_bags[category]
        if bag.pool_size != len(items):
            bag.update_pool(items)
    
    return group_bags[category]


def reset_group_bags(chat_id: int) -> None:
    """Reset all bags for a group (e.g., when custom cards change significantly)."""
    _group_bags.pop(chat_id, None)


def cleanup_group_bags(chat_id: int) -> None:
    """Remove bags for a group to free memory."""
    _group_bags.pop(chat_id, None)
