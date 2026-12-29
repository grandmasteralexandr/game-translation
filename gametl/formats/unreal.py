"""Unreal Engine 4/5: таблицы .locres из .pak.

Перевод заменяет тексты языка оригинала и кладётся отдельным архивом с суффиксом _P: движок
подключает его поверх остальных. Архивы игры не меняются.
"""

import re
import struct
import subprocess
import tarfile
import tempfile
from pathlib import Path

from ..config import ROOT, UserError
from ..downloads import download
from ..fonts import has_cyrillic
from ..langs import lang_code

MAGIC = bytes.fromhex("0e147475674a03fc4a15909dc3377f1b")
REPAK = ("https://github.com/trumank/repak/releases/download/v0.2.3/repak_cli-x86_64-unknown-linux-gnu.tar.xz",
         "933bdb8e26f34e8fd70ea50201efca39df041de58aa83b1cd6eb83da124a2046")
PATCH = "zz_gametl_999_P.pak"  # число перед _P задаёт приоритет выше любых патчей игры


# .locres
class _Reader:
    def __init__(self, data: bytes, at: int = 0):
        self.data, self.at = data, at

    def num(self, fmt: str) -> int:
        value = struct.unpack_from("<" + fmt, self.data, self.at)[0]
        self.at += struct.calcsize("<" + fmt)
        return value

    def string(self) -> str:
        n = self.num("i")
        size, enc = (n, "latin-1") if n >= 0 else (-2 * n, "utf-16-le")
        raw = self.data[self.at:self.at + size]
        if len(raw) != size:
            raise ValueError("строка выходит за конец файла")
        self.at += size
        return raw.decode(enc, "surrogatepass").removesuffix("\0")


def pack_string(s: str) -> bytes:
    if not s:
        return struct.pack("<i", 0)
    if s.isascii():
        return struct.pack("<i", len(s) + 1) + s.encode() + b"\0"
    raw = (s + "\0").encode("utf-16-le", "surrogatepass")
    return struct.pack("<i", -(len(raw) // 2)) + raw


def rewrite_locres(data: bytes, tr) -> bytes:
    """Проходит по текстам: tr(текст, контекст) возвращает перевод или None. Ключи и хеши не меняются."""
    modern = data[:16] == MAGIC
    version = data[16] if modern else 0
    if version > 3:
        raise ValueError(f"незнакомая версия .locres: {version}")
    r = _Reader(data, 17 if modern else 0)
    table = r.num("q") if version >= 1 else 0
    if version >= 2:
        r.num("I")
    where: dict[int, str] = {}  # номер строки -> первый ключ, который на неё ссылается
    out, copied = b"", 0
    for _ in range(r.num("I")):
        if version >= 2:
            r.num("I")
        namespace = r.string()
        for _ in range(r.num("I")):
            if version >= 2:
                r.num("I")
            key = r.string()
            r.num("I")
            # ключи вида 32 шестнадцатеричных цифр ничего не говорят модели
            label = "/".join(p for p in (namespace, key) if p and not re.fullmatch(r"[0-9A-Fa-f]{32}", p))
            if version >= 1:
                where.setdefault(r.num("i"), label)
            else:
                start = r.at
                text = r.string()
                if target := tr(text, label):
                    out += data[copied:start] + pack_string(target)
                    copied = r.at
    if version == 0:
        return out + data[copied:]
    r.at = table
    count = r.num("i")
    out = data[:table] + struct.pack("<i", count)
    for i in range(count):
        start = r.at
        text = r.string()
        end = r.at
        refs = data[end:end + 4] if version >= 2 else b""
        r.at += len(refs)
        target = tr(text, where.get(i, "")) if i in where else None
        out += (pack_string(target) if target else data[start:end]) + refs
    return out + data[r.at:]


# .pak
def _repak() -> Path:
    exe = ROOT / "tools/repak/repak"
    if not exe.exists():
        with tarfile.open(download(*REPAK)) as t:
            member = next(m for m in t.getmembers() if m.isfile() and m.name.endswith("/repak"))
            exe.parent.mkdir(parents=True, exist_ok=True)
            tmp = exe.with_name("repak.part")
            tmp.write_bytes(t.extractfile(member).read())
        tmp.chmod(0o755)
        tmp.replace(exe)  # недописанный файл не должен остаться под рабочим именем
    return exe


def _run(*args) -> bytes:
    r = subprocess.run([str(_repak()), *map(str, args)], capture_output=True)
    if r.returncode:
        raise ValueError(r.stderr.decode("utf-8", "replace").strip()[-600:])
    return r.stdout


def _priority(path: Path):
    m = re.search(r"(?:_(\d+))?_P$", path.stem)
    return (int(m[1] or 0) + 1 if m else 0, path.name.lower())


def _paks(game: Path) -> list[Path]:
    found = [p for p in game.glob("**/Content/Paks/**/*.pak") if p.name != PATCH]
    if not found:
        raise UserError(f"В {game} нет Content/Paks/*.pak")
    return sorted(found, key=_priority)


def prepare(proj, opts: dict) -> None:
    code = lang_code(proj.meta["source_lang"])
    # упрощённый и традиционный китайский в играх называются по-разному
    folder = {"zh-CN": r"zh(?:[-_](?:Hans|CN|SG))*", "zh-TW": r"zh(?:[-_](?:Hant|TW|HK))+"}.get(
        code, code[:2] + r"(?:[-_][A-Za-z]+)*")
    culture = re.compile(rf"/Localization/[^/]+/{folder}/[^/]+\.locres$", re.I)
    store = proj.path / "unreal"
    tables: dict[str, tuple[Path, str]] = {}
    fonts: dict[str, Path] = {}
    cultures, broken, version = set(), [], None
    paks = _paks(proj.game)
    for pak in paks:
        try:
            info = _run("info", pak).decode()
            names = _run("list", pak).decode("utf-8", "replace").splitlines()
        except ValueError as e:
            broken.append(f"{pak.name}: {e}")
            continue
        version = re.search(r"version: (\w+)", info)[1]
        for name in names:
            if name.startswith("Engine/"):
                continue
            if m := re.search(r"/Localization/[^/]+/([^/]+)/[^/]+\.locres$", name):
                cultures.add(m[1])
            if culture.search("/" + name):
                tables[name] = (pak, version)
            elif name.lower().endswith((".ufont", ".ttf", ".otf")):
                fonts[name] = pak
    loose = [p for p in proj.game.glob("**/Content/Localization/**/*.locres") if culture.search("/" + p.as_posix())]
    if not tables and not loose:
        reason = "Архивы не читаются:\n  " + "\n  ".join(broken[:3]) + \
            "\nЕсли они зашифрованы, перевести игру этим способом нельзя." if broken else (
            f"В игре есть языки {', '.join(sorted(cultures))}, но нет {proj.meta['source_lang']}: проверьте --source" if cultures else
            "В игре нет таблиц локализации .locres: разработчик не настраивал переводы, и текст лежит прямо в .uasset. "
            "Такие игры пока не поддерживаются.")
        raise UserError(reason)

    store.mkdir(exist_ok=True)
    for old in store.glob("*.locres"):
        old.unlink()
    files = {}
    try:
        for i, (name, (pak, _)) in enumerate(sorted(tables.items())):
            (store / f"{i}.locres").write_bytes(_run("get", pak, name))
            files[name] = f"{i}.locres"
    except ValueError as e:
        raise UserError(f"Не распаковалось {name}: {e}") from e
    bad_fonts = []
    for name, pak in sorted(fonts.items()):
        try:
            if has_cyrillic(_run("get", pak, name)) is False:
                bad_fonts.append(name)
        except ValueError as e:
            broken.append(f"{name}: {e}")
    proj.snapshot([p.relative_to(proj.game).as_posix() for p in loose])
    main = next((tables[n][0] for n in sorted(tables)), paks[0])
    proj.meta["options"] = {
        "tables": files, "loose": [p.relative_to(proj.game).as_posix() for p in loose], "bad_fonts": bad_fonts,
        "pak_version": version, "paks_dir": main.parent.relative_to(proj.game).as_posix(), "cultures": sorted(cultures),
    }
    proj.save()
    print(f"Языки в игре: {', '.join(sorted(cultures)) or '?'}; таблиц для перевода: {len(files) + len(loose)}")
    if lang_code(proj.meta["target_lang"])[:2] in {c.split("-")[0].lower() for c in cultures}:
        print(f"Внимание: в игре уже есть {proj.meta['target_lang']}, проверьте настройки языка")
    if broken:
        print(f"Не прочитано: {len(broken)}, например: {broken[0][:200]}")
    if any(pak.with_suffix(".sig").exists() for pak in paks):
        print("Внимание: рядом с архивами есть .sig, игра может не принять новый архив без подписи")


def walk(proj, tr, font: Path | None = None) -> dict[str, bytes]:
    o, out, packed = proj.meta["options"], {}, {}

    def convert(data: bytes, name: str) -> bytes:
        def one(text: str, context: str):
            return tr(text, file=name, kind="dialogue" if len(text) > 40 else "ui", context=context)
        try:
            return rewrite_locres(data, one)
        except (ValueError, struct.error) as e:
            raise UserError(f"{name}: не разобрался .locres: {e}") from e

    for name, stored in o["tables"].items():
        packed[name] = convert((proj.path / "unreal" / stored).read_bytes(), name)
    for rel in o["loose"]:
        out[rel] = convert(proj.template(rel).read_bytes(), rel)
    if font:
        packed |= {name: font.read_bytes() for name in o["bad_fonts"]}
    if packed:
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in packed.items():
                dst = Path(tmp) / "in" / name
                if not dst.resolve().is_relative_to(Path(tmp).resolve()):
                    raise UserError(f"Подозрительный путь в архиве: {name}")
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
            try:
                _run("pack", "-q", "--version", o["pak_version"], Path(tmp) / "in", Path(tmp) / "out.pak")
            except ValueError as e:
                raise UserError(f"Не собрался .pak: {e}") from e
            out[f"{o['paks_dir']}/{PATCH}"] = (Path(tmp) / "out.pak").read_bytes()
    return out
