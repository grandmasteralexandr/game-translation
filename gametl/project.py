"""Проект перевода: папка с базой, глоссарием, заметками о стиле и копиями оригиналов."""

import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .config import ROOT, UserError
from .langs import lang_code

SCHEMA = """
CREATE TABLE IF NOT EXISTS units (
    pos INTEGER PRIMARY KEY, source TEXT NOT NULL, file TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT '', speaker TEXT NOT NULL DEFAULT '', context TEXT NOT NULL DEFAULT '',
    ext_id TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS units_source ON units(source);
CREATE TABLE IF NOT EXISTS translations (
    source TEXT PRIMARY KEY, target TEXT NOT NULL, status TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY, started TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
    strings INTEGER NOT NULL, chars INTEGER NOT NULL, requests INTEGER NOT NULL,
    tokens_in INTEGER NOT NULL, tokens_out INTEGER NOT NULL, cost REAL, seconds REAL NOT NULL);
"""
USAGE = ("started", "provider", "model", "strings", "chars", "requests", "tokens_in", "tokens_out", "cost", "seconds")

# ok: прошло проверки; warn: принято, но стоит глянуть; manual: правка человека или агента;
# failed: в игру не попадает, останется оригинал.
USABLE = ("ok", "warn", "manual")

STYLE_TEMPLATE = """\
<!-- Этот файл целиком уходит в промпт модели. Держите его коротким. -->
"""


@dataclass(frozen=True)
class Unit:
    source: str
    file: str
    kind: str = ""  # dialogue, choice, ui, name, description
    speaker: str = ""
    context: str = ""
    ext_id: str = ""


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def temp_path(path: Path) -> Path:
    return path.with_name(path.name + ".gametl-tmp")


def write_atomic(path: Path, data: bytes) -> None:
    """Файл либо старый, либо новый целиком, даже если процесс прервут."""
    tmp = temp_path(path)
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Project:
    def __init__(self, path: Path):
        self.path = path
        self.meta_path = path / "project.json"
        if not self.meta_path.exists():
            raise UserError(f"{path} не похоже на проект перевода (нет project.json)")
        self.meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
        self.db = sqlite3.connect(path / "translations.db", check_same_thread=False)
        self.db.executescript(SCHEMA)

    # создание и поиск
    @classmethod
    def create(cls, name: str, game: Path | None, engine: str, source: str | None, target: str | None,
               cfg: dict | None = None) -> "Project":
        """Создаёт проект или открывает прежний. source и target: только явно заданные пользователем."""
        path = ROOT / "projects" / name
        if (path / "project.json").exists():
            proj = cls(path)
            if proj.meta["game"] != (str(game) if game else None):
                raise UserError(f"Проект {name} уже занят игрой {proj.meta['game']}; задайте другое --name")
            for key, value, title in (("engine", engine, "движок"), ("source_lang", source, "язык оригинала"),
                                      ("target_lang", target, "язык перевода")):
                if value and value.lower() != proj.meta[key].lower():
                    raise UserError(f"В проекте {name} {title}: {proj.meta[key]}, а сейчас указано {value}. "
                                    "Для другого варианта задайте новое имя проекта (--name)")
            return proj
        cfg = cfg or {}
        source, target = source or cfg.get("source_lang", "English"), target or cfg.get("target_lang", "Russian")
        if engine in ("unity", "unreal"):  # им нужны коды, опечатку лучше поймать до работы
            lang_code(source), lang_code(target)
        path.mkdir(parents=True, exist_ok=True)
        meta = {
            "name": name, "game": str(game) if game else None, "engine": engine,
            "source_lang": source, "target_lang": target, "created": [], "written": {}, "options": {},
        }
        (path / "project.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        (path / "glossary.csv").write_text("source,target,note\n", encoding="utf-8")
        (path / "style.md").write_text(STYLE_TEMPLATE, encoding="utf-8")
        return cls(path)

    @classmethod
    def open(cls, name: str) -> "Project":
        path = ROOT / "projects" / name
        return cls(path if path.exists() else Path(name).resolve())

    def save(self) -> None:
        write_atomic(self.meta_path, json.dumps(self.meta, ensure_ascii=False, indent=2).encode("utf-8"))

    @property
    def engine(self) -> str:
        return self.meta["engine"]

    @property
    def game(self) -> Path:
        if not self.meta["game"]:
            raise UserError("У проекта нет папки игры: он создан из JSONL, используйте export")
        return Path(self.meta["game"])

    def original(self, rel: str) -> Path:
        """Резервная копия файла игры, по ней работает restore."""
        return self.path / "orig" / rel

    def template(self, rel: str) -> Path:
        """Файл, из которого собирается перевод: всегда чистый, а не прошлый результат."""
        path = self.path / "template" / rel
        return path if path.exists() else self.original(rel)

    # строки
    def set_units(self, units: list[Unit]) -> None:
        with self.db:
            self.db.execute("DELETE FROM units")
            self.db.executemany(
                "INSERT INTO units(source,file,kind,speaker,context,ext_id) VALUES(?,?,?,?,?,?)",
                [(u.source, u.file, u.kind, u.speaker, u.context, u.ext_id) for u in units])

    def units(self) -> list[Unit]:
        return [Unit(*r) for r in self.db.execute(
            "SELECT source,file,kind,speaker,context,ext_id FROM units ORDER BY pos")]

    def pending(self) -> list[Unit]:
        """Уникальные непереведённые строки в порядке появления в игре."""
        done = {r[0] for r in self.db.execute("SELECT source FROM translations")}
        out = []
        for u in self.units():
            if u.source not in done:
                done.add(u.source)
                out.append(u)
        return out

    def put(self, source: str, target: str, status: str, note: str = "", model: str = "") -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO translations VALUES(?,?,?,?,?)",
                            (source, target, status, note, model))

    def translations(self) -> dict[str, str]:
        marks = ",".join("?" * len(USABLE))
        return dict(self.db.execute(f"SELECT source,target FROM translations WHERE status IN ({marks})", USABLE))

    def rows(self, status: str | None = None, grep: str | None = None) -> list[dict]:
        """Строки игры с переводами; status='pending' означает ещё не переведённые."""
        out, seen = [], set()
        rx = re.compile(grep, re.I) if grep else None
        for src, file, kind, speaker, target, st, note in self.db.execute(
                "SELECT u.source,u.file,u.kind,u.speaker,t.target,t.status,t.note FROM units u "
                "LEFT JOIN translations t ON t.source=u.source ORDER BY u.pos"):
            st = st or "pending"
            if src in seen or (status and st != status):
                continue
            if rx and not rx.search(src) and not rx.search(target or ""):
                continue
            seen.add(src)
            out.append({"source": src, "target": target or "", "status": st, "note": note or "",
                        "kind": kind, "speaker": speaker, "file": file})
        return out

    def forget(self, sources: list[str]) -> None:
        with self.db:
            self.db.executemany("DELETE FROM translations WHERE source=?", [(s,) for s in sources])

    # расход модели
    def save_usage(self, row_id: int | None, values: dict) -> int:
        """Одна строка на запуск; обновляется после каждого батча, чтобы пережить прерывание."""
        with self.db:
            cur = self.db.execute(
                f"INSERT OR REPLACE INTO usage(id,{','.join(USAGE)}) VALUES(?{',?' * len(USAGE)})",
                (row_id, *(values[k] for k in USAGE)))
        return cur.lastrowid

    def usage(self) -> list[dict]:
        return [dict(zip(USAGE, r)) for r in self.db.execute(f"SELECT {','.join(USAGE)} FROM usage ORDER BY id")]

    # глоссарий и стиль
    def glossary(self) -> list[tuple[str, str, str]]:
        path = self.path / "glossary.csv"
        if not path.exists():
            return []
        with path.open(encoding="utf-8-sig", newline="") as f:
            return [(r["source"].strip(), r["target"].strip(), (r.get("note") or "").strip())
                    for r in csv.DictReader(f) if r.get("source") and r.get("target")]

    def style(self) -> str:
        path = self.path / "style.md"
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()

    # файлы игры
    def snapshot(self, rels: list[str], template_root: Path | None = None) -> None:
        """Сохраняет оригиналы файлов, которые будем менять.

        template_root: где лежат сгенерированные шаблоны, если они не совпадают с файлами игры.
        """
        for name in ("orig", "template"):
            shutil.rmtree(self.path / name, ignore_errors=True)
        created = []
        for rel in rels:
            if (self.game / rel).exists():
                self._copy(self.game / rel, self.original(rel))
            else:
                created.append(rel)
            if template_root:
                self._copy(template_root / rel, self.path / "template" / rel)
        self.meta["created"] = created
        self.meta["written"] = {}
        self.save()

    @staticmethod
    def _copy(src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    def _need_game(self) -> None:
        if not self.game.is_dir():
            raise UserError(f"Папка игры недоступна: {self.game}. Подключён ли диск?")

    def _known(self, rel: str) -> set[str | None]:
        """Хеши, с которыми файл точно наш или исходный. pending: запись могла прерваться на полпути."""
        base = self.original(rel)
        return {self.meta["written"].get(rel), self.meta.get("pending", {}).get(rel), sha(base) if base.exists() else None}

    def write_game(self, rel: str, data: bytes) -> None:
        self._need_game()
        dst = self.game / rel
        if not self.original(rel).exists() and rel not in self.meta["created"]:
            if dst.exists():
                raise UserError(f"{dst} уже существует и не наш; не перезаписываю")
            self.meta["created"].append(rel)
        elif dst.exists() and sha(dst) not in self._known(rel):
            raise UserError(f"{dst} изменился после extract (обновление игры?). Запустите extract заново")
        digest = hashlib.sha256(data).hexdigest()
        # Сначала манифест, потом файл. Старый хеш остаётся в written, пока новый файл не встал на место,
        # поэтому restore узнает файл, в какой бы момент процесс ни прервали.
        self.meta.setdefault("pending", {})[rel] = digest
        self.save()
        dst.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(dst, data)
        self.meta["written"][rel] = digest
        del self.meta["pending"][rel]
        self.save()

    def restore(self) -> tuple[int, list[str]]:
        """Возвращает оригиналы. Файлы, изменённые не нами, не трогает и перечисляет."""
        self._need_game()
        count, skipped = 0, []
        created = set(self.meta["created"])
        for rel in sorted(created | set(self.meta["written"]) | set(self.meta.get("pending", {}))):
            dst = self.game / rel
            temp_path(dst).unlink(missing_ok=True)
            if dst.exists() and sha(dst) not in self._known(rel):
                skipped.append(rel)
                continue
            if rel in created:
                dst.unlink(missing_ok=True)
                if rel.endswith(".rpy"):
                    dst.with_suffix(".rpyc").unlink(missing_ok=True)
                parent = dst.parent
                while parent != self.game and parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(dst, self.original(rel).read_bytes())
                shutil.copystat(self.original(rel), dst)
            count += 1
        self.meta["written"] = {k: v for k, v in self.meta["written"].items() if k in skipped}
        self.meta["pending"] = {}
        self.meta["created"] = [r for r in self.meta["created"] if r in skipped]
        self.save()
        return count, skipped
