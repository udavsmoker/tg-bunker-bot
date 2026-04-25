from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    BOT_TOKEN: str
    DATABASE_URL: str = "sqlite+aiosqlite:///./bunker.db"
    DEBUG: bool = False

    # Game settings
    MIN_PLAYERS: int = 4
    MAX_PLAYERS: int = 12
    DISCUSSION_TIME_SECONDS: int = 60  # 1 minute discussion
    VOTING_TIMEOUT_SECONDS: int = 120  # 2 minutes for voting
    LOBBY_TIMEOUT_SECONDS: int = 120  # 2 minutes lobby timeout
    MESSAGE_DELAY: float = 0.4  # Delay between bot messages
    AFK_REMIND_DELAY_SECONDS: int = 90  # Delay before reminding AFK players
    ADD_CARD_RATE_LIMIT: int = 5  # Max cards per minute per user

    # UX settings
    # Voting mode: "dm" = vote in private messages (default), "group" = vote in group chat
    VOTING_MODE: str = "dm"

    @field_validator("DISCUSSION_TIME_SECONDS", "VOTING_TIMEOUT_SECONDS", "LOBBY_TIMEOUT_SECONDS")
    @classmethod
    def validate_positive_timeout(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("Timeout must be positive")
        return v


settings = Settings()
