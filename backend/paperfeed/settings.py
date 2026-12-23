"""Runtime settings, read once at startup from the environment.

Deployment configuration (paths, intervals, limits). Domain tuning lives in policy.toml.
Each variable accepts a PAPERFEED_-prefixed name as well as the historical unprefixed one.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True, slots=True)
class Settings:
    data_dir: Path
    static_dir: Path
    policy_file: Path | None
    fetch_interval_hours: float
    max_per_keyword: int
    backfill_since: int
    backfill_page: int
    min_score: int
    half_life_days: float | None
    thumb_workers: int
    thumb_dpi: int
    thumb_quality: int
    thumb_prefetch: int
    arxiv_min_interval_seconds: float
    fetch_retry_delay_seconds: float

    @property
    def db_path(self) -> Path:
        return self.data_dir / "papers.db"

    @property
    def thumbs_dir(self) -> Path:
        return self.data_dir / "thumbs"

    @property
    def text_dir(self) -> Path:
        return self.data_dir / "text"

    @property
    def pdf_dir(self) -> Path:
        return self.data_dir / "pdfs"


def _raw(env: Mapping[str, str], name: str) -> str | None:
    return env.get(f"PAPERFEED_{name}", env.get(name))


def _text(env: Mapping[str, str], name: str, default: str) -> str:
    value = _raw(env, name)
    return default if value is None else value


def _int(env: Mapping[str, str], name: str, default: int, *, minimum: int | None = None) -> int:
    raw = _raw(env, name)
    try:
        value = default if raw is None else int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from None
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    return value


def _float(env: Mapping[str, str], name: str, default: float | None, *, positive: bool = False) -> float | None:
    raw = _raw(env, name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None
    if positive and value <= 0:
        raise ValueError(f"{name} must be > 0, got {value}")
    return value


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    """Parse and validate the environment. Raises ValueError with the offending variable name."""
    env = os.environ if environ is None else environ
    policy_file = _raw(env, "POLICY_FILE")
    return Settings(
        data_dir=Path(_text(env, "DATA_DIR", "./data")),
        static_dir=Path(_text(env, "STATIC_DIR", str(_REPO_ROOT / "web" / "dist"))),
        policy_file=Path(policy_file) if policy_file else None,
        fetch_interval_hours=float(_float(env, "FETCH_INTERVAL_HOURS", 3.0, positive=True) or 3.0),
        max_per_keyword=_int(env, "MAX_PER_KEYWORD", 100, minimum=1),
        backfill_since=_int(env, "BACKFILL_SINCE", 2023, minimum=0),
        backfill_page=_int(env, "BACKFILL_PAGE", 500, minimum=1),
        min_score=_int(env, "MIN_SCORE", 10),
        half_life_days=_float(env, "HALF_LIFE_DAYS", None, positive=True),
        thumb_workers=_int(env, "THUMB_WORKERS", 3, minimum=1),
        thumb_dpi=_int(env, "THUMB_DPI", 80, minimum=36),
        thumb_quality=_int(env, "THUMB_QUALITY", 72, minimum=1),
        thumb_prefetch=_int(env, "THUMB_PREFETCH", 120, minimum=0),
        arxiv_min_interval_seconds=float(_float(env, "ARXIV_MIN_INTERVAL_SECONDS", 3.0) or 0.0),
        fetch_retry_delay_seconds=float(_float(env, "FETCH_RETRY_DELAY_SECONDS", 10.0) or 0.0),
    )
