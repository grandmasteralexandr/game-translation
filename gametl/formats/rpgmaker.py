"""RPG Maker MV и MZ: тексты лежат в data/*.json."""

import json
import re
from pathlib import Path

from ..config import UserError
from ..fonts import FONT_EXT, has_cyrillic

# База данных: файл -> поля (вид текста)
DATABASE = {
    "Actors": {"name": "name", "nickname": "name", "profile": "description"},
    "Classes": {"name": "name"},
    "Skills": {"name": "name", "description": "description", "message1": "ui", "message2": "ui"},
    "Items": {"name": "name", "description": "description"},
    "Weapons": {"name": "name", "description": "description"},
    "Armors": {"name": "name", "description": "description"},
    "Enemies": {"name": "name"},
    "States": {"name": "name", "message1": "ui", "message2": "ui", "message3": "ui", "message4": "ui"},
}
CODE = re.compile(r"\\[A-Za-z]+(?:\[[^\]]*\]|<[^>]*>)?|\\[^A-Za-z]")
NAME_TAG = re.compile(r"^(\\[nN][cCrRwW]?<)([^<>]+)(>)\n?")  # \n<Имя> из плагинов Yanfly и похожих
# ширина строки в символах: окно сообщений, оно же с портретом, описания и титры
WIDTHS = {"message": 50, "face": 38, "wide": 58}


def join_lines(lines: list[str]) -> str:
    """Склеивает переносы, сделанные только ради ширины окна; короткие строки не трогает."""
    out = ""
    for i, line in enumerate(lines):
        if i:
            prev = CODE.sub("", lines[i - 1]).rstrip()
            soft = len(prev) >= 30 and line.strip()
            out = out.rstrip() + " " if soft else out + "\n"
        out += line.lstrip() if i and out.endswith(" ") else line
    return out


def wrap(text: str, width: int) -> list[str]:
    """Перенос по словам; управляющие коды не занимают места."""
    lines = []
    for para in text.split("\n"):
        cur, size = "", 0
        for word in re.split(r"( +)", para):
            n = len(CODE.sub("", word))
            if cur.strip() and word.strip() and size + n > width:
                lines.append(cur.rstrip())
                cur, size = "", 0
            cur, size = cur + word, size + n
        lines.append(cur.rstrip())
    return lines


def _data(game: Path) -> Path:
    for rel in ("www/data", "data"):
        if (game / rel / "System.json").exists():
            return game / rel
    raise UserError(f"В {game} нет data/System.json")


def prepare(proj, opts: dict) -> None:
    data = _data(proj.game)
    names = [*DATABASE, "System", "CommonEvents", "Troops"]
    files = [data / f"{n}.json" for n in names if (data / f"{n}.json").exists()]
    files += sorted(p for p in data.glob("Map*.json") if re.fullmatch(r"Map\d+", p.stem))
    rels = [p.relative_to(proj.game).as_posix() for p in files]
    fonts = data.parent / "fonts"
    bad = sorted(p.relative_to(proj.game).as_posix() for p in fonts.glob("*")
                 if p.suffix.lower() in FONT_EXT and has_cyrillic(p.read_bytes()) is False)
    proj.snapshot(rels + bad)
    proj.meta["options"] = {"files": rels, "bad_fonts": bad,
                            "widths": proj.meta["options"].get("widths", WIDTHS)}
    proj.save()


class _Walker:
    def __init__(self, tr, widths: dict[str, int]):
        self.tr, self.w = tr, widths

    def text(self, value, rel: str, kind: str, context: str = "", speaker: str = ""):
        if not isinstance(value, str) or not value.strip():
            return value
        return self.tr(value, file=rel, kind=kind, context=context, speaker=speaker) or value

    def block(self, lines: list[str], rel: str, width: int, kind: str = "dialogue", speaker: str = "",
              context: str = "") -> list[str]:
        """Многострочный текст: склеить, перевести, перенести заново. Без перевода остаётся как был."""
        source, prefix = join_lines(lines), ""
        if m := NAME_TAG.match(source):
            speaker = m[2]
            prefix = m[1] + self.text(m[2], rel, "name") + m[3]
            source = source[m.end():]
        target = self.tr(source, file=rel, kind=kind, speaker=speaker, context=context) if source.strip() else None
        if target:
            out = wrap(target, width)
        elif prefix:
            out = NAME_TAG.sub("", "\n".join(lines), count=1).split("\n")
        else:
            return lines
        return [prefix + out[0], *out[1:]]

    def events(self, commands: list, rel: str, context: str = "") -> list:
        out, i, speaker, width = [], 0, "", self.w["message"]
        while i < len(commands):
            cmd = commands[i]
            code, p = cmd.get("code"), cmd.get("parameters", [])
            if code == 101:
                width = self.w["face"] if p and p[0] else self.w["message"]
                speaker = p[4] if len(p) > 4 and isinstance(p[4], str) else ""
                if speaker:
                    p[4] = self.text(speaker, rel, "name")
            elif code in (401, 405):
                j = i
                while j < len(commands) and commands[j].get("code") == code:
                    j += 1
                lines = [str(c["parameters"][0]) for c in commands[i:j]]
                new = self.block(lines, rel, width if code == 401 else self.w["wide"], speaker=speaker, context=context)
                out += [{**cmd, "parameters": [line]} for line in new]
                i = j
                continue
            elif code == 102 and p and isinstance(p[0], list):
                p[0] = [self.text(c, rel, "choice") for c in p[0]]
            elif code in (320, 324, 325) and len(p) > 1:
                p[1] = self.text(p[1], rel, "description" if code == 325 else "name")
            out.append(cmd)
            i += 1
        return out

    def file(self, stem: str, d, rel: str):
        if stem in DATABASE:
            for item in filter(None, d):
                label = item.get("name", "")
                for field, kind in DATABASE[stem].items():
                    value = item.get(field)
                    if not isinstance(value, str) or not value.strip():
                        continue
                    context = stem if field == "name" else f"{stem}: {label}"
                    if kind == "description":
                        item[field] = "\n".join(self.block(value.split("\n"), rel, self.w["wide"], kind, context=context))
                    else:
                        item[field] = self.text(value, rel, kind, context)
        elif stem == "System":
            # gameTitle не переводим: MV сверяет его при загрузке, старые сохранения перестанут открываться
            if len(d.get("currencyUnit") or "") > 2:  # G и подобные обозначения оставляем
                d["currencyUnit"] = self.text(d.get("currencyUnit"), rel, "ui", "currency")
            for key in ("armorTypes", "elements", "equipTypes", "skillTypes", "weaponTypes"):
                if key in d:
                    d[key] = [self.text(v, rel, "ui", key) for v in d[key]]
            for group, values in d.get("terms", {}).items():
                if isinstance(values, dict):
                    d["terms"][group] = {k: self.text(v, rel, "ui", k) for k, v in values.items()}
                else:
                    d["terms"][group] = [self.text(v, rel, "ui", group) for v in values]
        elif stem == "CommonEvents":
            for ev in filter(None, d):
                ev["list"] = self.events(ev["list"], rel, ev.get("name", ""))
        elif stem == "Troops":
            for troop in filter(None, d):
                for page in troop["pages"]:
                    page["list"] = self.events(page["list"], rel)
        else:
            d["displayName"] = self.text(d.get("displayName"), rel, "name", "location")
            for ev in filter(None, d.get("events", [])):
                for page in ev["pages"]:
                    page["list"] = self.events(page["list"], rel, ev.get("name", ""))
        return d


def walk(proj, tr, font: Path | None = None) -> dict[str, bytes]:
    out, o = {}, proj.meta["options"]
    walker = _Walker(tr, o["widths"])
    for rel in o["files"]:
        try:
            data = json.loads(proj.template(rel).read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise UserError(f"{rel} не читается как JSON, возможно, данные зашифрованы: {e}") from e
        data = walker.file(Path(rel).stem, data, rel)
        out[rel] = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    if font:
        # браузерный движок определяет формат по содержимому, поэтому имя файла можно сохранить
        for rel in o["bad_fonts"]:
            out[rel] = font.read_bytes()
    return out
