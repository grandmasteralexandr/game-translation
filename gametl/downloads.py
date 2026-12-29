"""Загрузка сторонних утилит: версии закреплены, контрольная сумма проверяется."""

import hashlib
import http.client
import urllib.parse
import urllib.request
from pathlib import Path

from .config import ROOT, UserError

DOWNLOADS = ROOT / "tools" / "dl"


def download(url: str, digest: str) -> Path:
    path = DOWNLOADS / urllib.parse.unquote(url.rsplit("/", 1)[-1])
    if not path.exists():
        print(f"Скачиваю {path.name}", flush=True)
        DOWNLOADS.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        req = urllib.request.Request(url, headers={"User-Agent": "gametl/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r, tmp.open("wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
        except (OSError, http.client.HTTPException) as e:
            raise UserError(f"Не скачалось {url}: {e}") from e
        tmp.rename(path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise UserError(f"{path}: не совпала контрольная сумма. Удалите файл и повторите")
    return path
