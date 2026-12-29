"""Загрузка config.toml + config.local.toml."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class UserError(Exception):
    """Понятная пользователю ошибка: печатается без traceback."""


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(root: Path = ROOT) -> dict:
    cfg: dict = {}
    for name in ("config.toml", "config.local.toml"):
        path = root / name
        if path.exists():
            try:
                cfg = _merge(cfg, tomllib.loads(path.read_text(encoding="utf-8")))
            except tomllib.TOMLDecodeError as e:
                raise UserError(f"{path}: {e}") from e
    return cfg
