"""Telegram adapter configuration and runtime errors."""


class TelegramError(RuntimeError):
    """Misconfiguration or an unrecoverable adapter fault."""
