"""Inbound Telegram adapter: the process `task telegram` runs (docs/integrations/telegram.md)."""

from airlie.serve.telegram.app import create_app, parse_update, run_polling, run_telegram
from airlie.serve.telegram.errors import TelegramError

__all__ = ["TelegramError", "create_app", "parse_update", "run_polling", "run_telegram"]
