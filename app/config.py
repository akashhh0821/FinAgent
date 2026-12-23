import os
from dataclasses import dataclass, field
from decimal import Decimal


def _env(name: str, default: str) -> str:
    return os.getenv(name) or default


@dataclass
class Settings:
    db_path: str = field(default_factory=lambda: _env("FINAGENT_DB", "finagent.db"))
    api_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY", ""))
    model: str = field(default_factory=lambda: _env("FINAGENT_MODEL", "claude-sonnet-5-6"))
    auto_approve_limit: Decimal = field(
        default_factory=lambda: Decimal(_env("FINAGENT_AUTO_APPROVE_LIMIT", "100000")))
    price_tolerance_pct: Decimal = field(
        default_factory=lambda: Decimal(_env("FINAGENT_PRICE_TOLERANCE_PCT", "2")))
    amount_tolerance: Decimal = field(
        default_factory=lambda: Decimal(_env("FINAGENT_AMOUNT_TOLERANCE", "1.00")))
    max_upload_bytes: int = 10 * 1024 * 1024
