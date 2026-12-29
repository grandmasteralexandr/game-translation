"""Unity: словарь для плагина XUnity.AutoTranslator.

Файлы игры не переписываются. Из ресурсов и кода достаются строки, перевод складывается в словарь,
а плагин подменяет текст в момент показа. Поэтому неважно, где именно лежала строка, и достаточно
находить в двоичных данных сами строки, без описания типов (его в релизных сборках обычно нет).
"""

import hashlib
import json
import re
import struct
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

from ..config import ROOT, UserError
from ..downloads import DOWNLOADS, download
from ..langs import is_latin, lang_code
from ..textfilter import document_strings, foreign_name, guess_language, is_text, language_score, other_language

INSTALL = True
ENGINE_LITERALS = Path(__file__).parent.parent / "data/engine_literals.bin"
_XUNITY = "https://github.com/bbepis/XUnity.AutoTranslator/releases/download/v5.6.4/"
_BEPINEX = "https://github.com/BepInEx/BepInEx/releases/download/v5.4.23.6/"
_BEPINEX6 = "https://builds.bepinex.dev/projects/bepinex_be/794/"
# версии закреплены вместе с контрольными суммами
PACKAGES = {
    "xunity-mono": (_XUNITY + "XUnity.AutoTranslator-BepInEx-5.6.4.zip",
                    "95e242dc842f09ef1fda87c2d3092fcae5e79141c030f32b7a1fb570065865d7"),
    "xunity-il2cpp": (_XUNITY + "XUnity.AutoTranslator-BepInEx-IL2CPP-5.6.4.zip",
                      "0f3419c7c68bb0aa664bb594efeae15ad7c557e912f9d079f59d184282e7af6d"),
    "mono-x64": (_BEPINEX + "BepInEx_win_x64_5.4.23.6.zip",
                 "6c57a714a892efb4e9e1fef63d608a3391f30ec984031c465404e4ee381a0755"),
    "mono-x86": (_BEPINEX + "BepInEx_win_x86_5.4.23.6.zip",
                 "a4024dafaca5d3784097e34b3c2921415030c0b461e52f30053ed8914be9622d"),
    "il2cpp-x64": (_BEPINEX6 + "BepInEx-Unity.IL2CPP-win-x64-6.0.0-be.794%2B54792c7.zip", "0db23e255f957d8c8e1eb5fa4c3a02487b14b9440eb2864abf30e9ec76ca1f60"),
    "il2cpp-x86": (_BEPINEX6 + "BepInEx-Unity.IL2CPP-win-x86-6.0.0-be.794%2B54792c7.zip", "926a28ee84976c8c26a45a3dbc706f5ae8abdd019dd0ed6bd3f1beafc1e6bfdc"),
    "fonts": (_XUNITY + "TMP_Font_AssetBundles_2026-12-01.7z",
              "490e34a215d77db703fe3feab96a5fae537f6ba6967c798408f9a00c63057b04"),
}

# Классы движка: их поля игроку не показываются. TEXT_CLASSES: наоборот, готовые надписи.
TEXT_CLASSES = re.compile(r"^(?:UnityEngine\.UI\.(?:Text|Dropdown)|TMPro\.(?:TextMeshPro\w*|TMP_Dropdown|TMP_InputField)|.*\.?UILabel|SuperTextMesh)$")
SKIP_CLASSES = re.compile(r"^(?:UnityEngine\.(?!UIElements\.VisualTreeAsset|Localization)|UnityEditor\.|TMPro\.|Cinemachine|Unity\.|DG\.|"
                          r"Sirenix|FMODUnity|Pathfinding|Rewired|Steamworks|Coffee\.|ProGrids|Febucci\.UI\.Core\.Styles)")
SKIP_DLL = re.compile(r"^(?:System|Unity(?!Script)|mscorlib|netstandard|Mono\.|Microsoft\.|Newtonsoft|DOTween|DOTWeen|Cinemachine|"
                      r"FMOD|Sirenix|Rewired|Facepunch|com\.rlabrecque|Steamworks|AstarPathfinding|Accessibility|I18N|"
                      r"Boo\.|protobuf|websocket|Photon|LiteNetLib|Mirror|0Harmony|BepInEx)", re.I)


# двоичные строки
def scan_strings(data: bytes, start: int = 0) -> list[tuple[int, str]]:
    """Строки Unity: int32 длина, UTF-8, выравнивание до 4 байт нулями."""
    out, i, size = [], start, len(data)
    while i + 5 <= size:
        n = int.from_bytes(data[i:i + 4], "little")
        end = i + 4 + n
        pad = -n % 4
        if 2 <= n <= 20000 and end <= size and data[i + 4] >= 9 and not any(data[end:end + pad]):
            raw = data[i + 4:end]
            if not any(c < 32 and c not in (9, 10, 13) for c in raw):
                try:
                    out.append((i, raw.decode("utf-8")))
                    i = end + pad
                    continue
                except UnicodeDecodeError:
                    pass
        i += 4
    return out


def language_tables(data: bytes, start: int, source: str = "English") -> list[str] | None:
    """I2 Localization: у каждого термина массив переводов. Выбирает столбец с языком оригинала."""
    arrays, i, size = [], start, len(data)
    while i + 8 <= size:
        count = int.from_bytes(data[i:i + 4], "little")
        if 2 <= count <= 60:
            at, items = i + 4, []
            for _ in range(count):
                if at + 4 > size:
                    break
                n = int.from_bytes(data[at:at + 4], "little")
                end = at + 4 + n
                if n > 20000 or end > size or any(data[end:end + (-n % 4)]):
                    break
                try:
                    text = data[at + 4:end].decode("utf-8")
                except UnicodeDecodeError:
                    break
                if any(c < " " and c not in "\t\r\n" for c in text):
                    break
                items.append(text)
                at = end + (-n % 4)
            if len(items) == count and any(items):
                arrays.append(items)
                i = at
                continue
        i += 4
    if not arrays:
        return None
    sizes = [len(a) for a in arrays]
    width = max(set(sizes), key=sizes.count)
    arrays = [a for a in arrays if len(a) == width]
    if len(arrays) < 5:
        return None
    score = [sum(language_score(a[c], source) for a in arrays) for c in range(width)]
    return [a[score.index(max(score))] for a in arrays]


def dotnet_strings(data: bytes) -> list[str]:
    """Строковые литералы .NET-сборки: поток #US в метаданных."""
    root = data.find(b"BSJB")
    if root < 0:
        return []
    at = root + 16 + struct.unpack_from("<I", data, root + 12)[0]
    streams = struct.unpack_from("<H", data, at + 2)[0]
    at += 4
    for _ in range(streams):
        offset, size = struct.unpack_from("<II", data, at)
        end = data.index(b"\0", at + 8)
        name = data[at + 8:end]
        at += 8 + (len(name) // 4 + 1) * 4
        if name != b"#US":
            continue
        out, i, stop = [], root + offset + 1, root + offset + size
        while i < stop:
            b = data[i]
            if b < 0x80:
                n, i = b, i + 1
            elif b < 0xC0:
                n, i = (b & 0x3F) << 8 | data[i + 1], i + 2
            else:
                n, i = (b & 0x1F) << 24 | data[i + 1] << 16 | data[i + 2] << 8 | data[i + 3], i + 4
            if n > 1:
                out.append(data[i:i + n - 1].decode("utf-16-le", "replace"))
            i += n
        return out
    return []


def il2cpp_strings(data: bytes) -> list[str]:
    """Строковые литералы IL2CPP из global-metadata.dat."""
    if len(data) < 32 or data[:4] != b"\xaf\x1b\xb1\xfa":
        raise ValueError("global-metadata.dat зашифрован или изменён")
    version, table, table_size, blob, blob_size = struct.unpack_from("<5i", data, 4)
    # с версии 38 в заголовке у каждой секции ещё и число элементов
    if version >= 38:
        blob, blob_size = struct.unpack_from("<2i", data, 20)
    if not (0 < table < len(data) and 0 < blob < len(data) and blob + blob_size <= len(data)):
        raise ValueError(f"незнакомая версия метаданных {version}")
    out = []
    if version >= 35:  # хранятся только смещения, длина считается по соседнему
        offsets = struct.unpack_from(f"<{table_size // 4}I", data, table)
        pairs = [(b - a, a) for a, b in zip(offsets, [*offsets[1:], blob_size])]
    else:
        pairs = list(struct.iter_unpack("<II", data[table:table + table_size // 8 * 8]))
    for length, offset in pairs:
        if 0 < length < 20000 and offset + length <= blob_size:
            out.append(data[blob + offset:blob + offset + length].decode("utf-8", "replace"))
    return out


def engine_hash(s: str) -> bytes:
    return hashlib.blake2b(s.encode("utf-8", "replace"), digest_size=5).digest()


def load_engine_literals() -> frozenset[bytes]:
    """В IL2CPP литералы игры и библиотек свалены вместе; библиотечные узнаём по хешам."""
    raw = ENGINE_LITERALS.read_bytes() if ENGINE_LITERALS.exists() else b""
    return frozenset(raw[i:i + 5] for i in range(0, len(raw), 5))


# ресурсы
def _unitypy():
    try:
        import UnityPy
    except ImportError:
        for site in (ROOT / ".venv").glob("lib/python3*/site-packages"):
            sys.path.append(str(site))
        try:
            import UnityPy
        except ImportError:
            raise UserError("Для Unity нужна библиотека UnityPy:\n"
                            f"  python3 -m venv {ROOT}/.venv && {ROOT}/.venv/bin/pip install -r {ROOT}/requirements-unity.txt") from None
    return UnityPy


def _head(raw: bytes) -> tuple[int, int, str, int]:
    """Начало MonoBehaviour: ссылка на скрипт, имя объекта, где кончается заголовок."""
    file_id, path_id = struct.unpack_from("<iq", raw, 16)
    n = struct.unpack_from("<i", raw, 28)[0]
    if not 0 <= n < 500 or 32 + n > len(raw):
        return file_id, path_id, "", 28
    return file_id, path_id, raw[32:32 + n].decode("utf-8", "replace"), 32 + n + (-n % 4)


def script_names(path: Path) -> dict[tuple[str, int], str]:
    out = {}
    for obj in _unitypy().load(str(path)).objects:
        if obj.type.name == "MonoScript":
            s = obj.read()
            out[obj.assets_file.name.lower(), obj.path_id] = f"{s.m_Namespace}.{s.m_ClassName}".lstrip(".")
    return out


def asset_strings(path: Path, scripts: dict, source: str) -> list[tuple[str, str, str]]:
    """[(строка, вид, откуда)] из файла ресурсов или бандла."""
    out, latin = [], is_latin(source)
    for obj in _unitypy().load(str(path)).objects:
        kind = obj.type.name
        if kind not in ("MonoBehaviour", "TextAsset", "TextMesh"):
            continue
        try:
            if kind == "TextAsset":
                asset = obj.read()
                text = asset.m_Script
                text = text.encode("utf-8", "surrogateescape") if isinstance(text, str) else bytes(text)
                if len(text) < 30_000_000 and b"\0" not in text[:1000]:
                    out += [(s, "dialogue" if len(s) > 40 else "ui", asset.m_Name)
                            for s in document_strings(asset.m_Name, text.decode("utf-8", "replace"), source)]
                continue
            raw = obj.get_raw_data()
            if kind == "TextMesh":
                out += [(s, "ui", "TextMesh") for _, s in scan_strings(raw, 12)[:1] if is_text(s, "component", latin)]
                continue
            file_id, path_id, name, start = _head(raw)
            files = obj.assets_file.externals
            where = files[file_id - 1].path if 0 < file_id <= len(files) else obj.assets_file.name
            cls = scripts.get((where.rsplit("/", 1)[-1].lower(), path_id), "")
            shown = bool(TEXT_CLASSES.match(cls))
            if (SKIP_CLASSES.match(cls) and not shown) or len(raw) > 60_000_000:
                continue
            if "StringTable" in cls and foreign_name(name, source):
                continue
            label = cls.rsplit(".", 1)[-1] + (f" {name}" if name else "")
            if "LanguageSource" in cls and (table := language_tables(raw, start, source)):
                out += [(s, "dialogue" if len(s) > 40 else "ui", label) for s in table if is_text(s, "component", latin)]
                continue
            for _, s in scan_strings(raw, start):
                if is_text(s, "component" if shown else "data", latin):
                    out.append((s, "ui" if shown or len(s) <= 40 else "dialogue", label))
        except Exception as e:  # чужие форматы ломаются по-разному; один объект не должен ронять всё
            out.append((f"{type(e).__name__}: {e}", "error", f"{path.name}#{obj.path_id}"))
    return out


def _scan_file(path: Path, scripts: dict, source: str):
    try:
        return path, asset_strings(path, scripts, source)
    except Exception as e:
        return path, [(f"{type(e).__name__}: {e}", "error", path.name)]


def data_dir(game: Path) -> Path:
    found = [p for p in sorted(game.glob("*_Data")) if (p / "globalgamemanagers").exists() or (p / "data.unity3d").exists()]
    if not found:
        inner = [p.parent.parent for p in game.glob("*/*_Data/globalgamemanagers")]
        hint = f" Похоже, игра здесь: {inner[0]}" if inner else ""
        raise UserError(f"В {game} нет папки *_Data.{hint}")
    # рядом с exe лежит папка с тем же именем; остальные могли остаться от старых сборок
    return next((p for p in found if any((game / (p.name[:-5] + e)).exists() for e in (".exe", ".x86_64", ""))), found[0])


def _asset_files(data: Path) -> list[Path]:
    out = []
    for p in sorted(data.rglob("*")):
        if not p.is_file() or p.suffix.lower() in (".ress", ".resource", ".dll", ".so", ".config", ".info", ".json", ".xml", ".dat", ".png"):
            continue
        with p.open("rb") as f:
            magic = f.read(8)
        if magic[:7] in (b"UnityFS", b"UnityRa", b"UnityWe") or p.suffix == ".assets" or re.fullmatch(r"level\d+|mainData|sharedassets\d+", p.name):
            out.append(p)
    return out


def _arch(path: Path) -> str:
    raw = path.read_bytes()[:4096] if path.exists() else b""
    if raw[:2] != b"MZ":
        return ""
    machine = struct.unpack_from("<H", raw, struct.unpack_from("<I", raw, 60)[0] + 4)[0]
    return {0x8664: "x64", 0x14C: "x86"}.get(machine, "")


def prepare(proj, opts: dict) -> None:
    data = data_dir(proj.game)
    source = proj.meta["source_lang"]
    latin = is_latin(source)
    upy = _unitypy()
    managers = [p for n in ("globalgamemanagers.assets", "globalgamemanagers", "data.unity3d") if (p := data / n).exists()]
    scripts: dict = {}
    for p in managers:
        scripts |= script_names(p)
    files = _asset_files(data)
    # в бандлах скрипты лежат отдельно, имя такого бандла обычно содержит monoscripts
    for p in files:
        if "monoscripts" in p.name.lower():
            scripts |= script_names(p)

    found: list[tuple[str, str, str, str]] = []
    problems: list[str] = []
    with ProcessPoolExecutor(3) as pool:
        for path, rows in pool.map(partial(_scan_file, scripts=scripts, source=source), files):
            rel = path.relative_to(proj.game).as_posix()
            problems += [f"{w}: {s}" for s, k, w in rows if k == "error"]
            found += [(s, rel, k, w) for s, k, w in rows if k != "error"]

    for p in sorted((data / "StreamingAssets").rglob("*")):
        if p.suffix.lower() in (".json", ".csv", ".tsv", ".txt", ".xml", ".yarn") and p.stat().st_size < 30_000_000 \
                and p.name.lower() not in ("catalog.json", "settings.json", "link.xml"):
            rel = p.relative_to(proj.game).as_posix()
            # без имени игры: оно может совпасть с кодом языка (Getting Over It)
            inner = p.relative_to(data / "StreamingAssets").as_posix()
            text = p.read_text(encoding="utf-8", errors="replace")
            found += [(s, rel, "dialogue" if len(s) > 40 else "ui", p.stem) for s in document_strings(inner, text, source)]

    metadata = data / "il2cpp_data/Metadata/global-metadata.dat"
    il2cpp = metadata.exists() or (proj.game / "GameAssembly.dll").exists() or (proj.game / "GameAssembly.so").exists()
    literals: list[tuple[str, str]] = []
    if metadata.exists():
        try:
            engine = load_engine_literals()
            literals = [(s, "global-metadata.dat") for s in il2cpp_strings(metadata.read_bytes())
                        if engine_hash(s) not in engine]
        except (ValueError, struct.error) as e:
            problems.append(f"global-metadata.dat: {e}")
    for p in sorted((data / "Managed").glob("*.dll")):
        if not SKIP_DLL.match(p.name):
            try:
                literals += [(s, p.name) for s in dotnet_strings(p.read_bytes())]
            except (ValueError, IndexError, struct.error) as e:
                problems.append(f"{p.name}: {type(e).__name__}: {e}")
    found += [(s, name, "code", "string literal") for s, name in literals if is_text(s, "code", latin)]

    # одинаковые строки не повторяем, порядок сохраняем: соседние реплики дают контекст
    seen = Counter(lang for s, _, kind, _ in found if kind != "code" and (lang := guess_language(s)))
    unique = {}
    for s, rel, kind, where in found:
        if other_language(s, source):
            continue
        s = s.replace("\r\n", "\n")
        unique.setdefault(s, (s, rel, kind, where))
    version = next((getattr(f, "unity_version", "") for p in managers for f in upy.load(str(p)).files.values()
                    if getattr(f, "unity_version", "")), "")
    proj.snapshot([])
    (proj.path / "unity.json").write_text(json.dumps(list(unique.values()), ensure_ascii=False, indent=0), encoding="utf-8")
    proj.meta["options"] = {
        "unity": version, "il2cpp": il2cpp, "problems": problems[:50],
        "arch": _arch(proj.game / "UnityPlayer.dll") or _arch(proj.game / (data.name[:-5] + ".exe")),
        "has_bepinex": (proj.game / "BepInEx/core").exists(),
        "has_xunity": (proj.game / "BepInEx/plugins/XUnity.AutoTranslator").exists(),
        "has_config": (proj.game / "BepInEx/config/AutoTranslatorConfig.ini").exists(),
    }
    proj.save()
    print(f"Unity {version or '?'}, {'IL2CPP' if il2cpp else 'Mono'}, файлов с ресурсами: {len(files)}")
    if seen and latin and seen[source.lower()] < 0.3 * seen.most_common(1)[0][1]:
        print("Внимание: тексты игры, похоже, на другом языке:", dict(seen.most_common(3)), "- проверьте --source")
    if problems:
        print(f"Не прочитано: {len(problems)}, например: {problems[0][:200]}")


# словарь
def escape(s: str) -> str:
    """Обратное к TextHelper.ReadTranslationLineAndDecode в XUnity.

    // начинает комментарий, а собственное экранирование плагина (\\/\\/) он же читает неверно.
    """
    return s.replace("\\", "\\\\").replace("=", "\\=").replace("\n", "\\n").replace("\r", "\\r").replace("//", "/\\u002F")


def _quote(s: str) -> str:
    return re.sub(r"([\\*+?|{}\[\]()^$.#])", r"\\\1", s)


def regex_entry(source: str, target: str) -> str | None:
    """Шаблон `Day {0}` превращается в правило ^Day (.+)$, начало строки `HP: ` в ^HP: (.+)$."""
    parts = re.split(r"(\{[^{}\n]*\})", source)
    names, pattern, fixed = {}, "", ""
    for part in parts:
        if re.fullmatch(r"\{[^{}\n]*\}", part):
            if part in names:
                pattern += rf"\k<{names[part]}>"
            else:
                names[part] = f"a{len(names)}"
                pattern += rf"(?<{names[part]}>[\S\s]+?)"
        else:
            pattern += _quote(part)
            fixed += part
    out = "".join("${" + names[p] + "}" if p in names else p.replace("$", "$$") for p in re.split(r"(\{[^{}\n]*\})", target))
    if not names:
        if not source.endswith((" ", ":")):
            return None
        # число безопасно подставлять к любому началу, произвольный текст только после двоеточия
        tail = r"[\S\s]+" if source.rstrip().endswith(":") else r"[\d.,:/%+\-]+"
        pattern, out = _quote(source) + f"(?<a0>{tail})", out + "${a0}"
    elif len(re.findall(r"[^\W\d_]", fixed)) < 3:
        return None  # слишком общий шаблон зацепит чужие строки
    return escape(f'r:"^{pattern}$"') + "=" + escape(f'"{out}"')


def dictionary(rows, tr) -> str:
    plain, rules = [], []
    for source, rel, kind, where in rows:
        target = tr(source, file=rel, kind=kind, context=where)
        if not target:
            continue
        core = source.strip()
        if not re.search(r"\{[^{}\n]*\}", source):
            plain.append(f"{escape(core)}={escape(target.strip())}")
        if kind == "code" or "{" in source or core.endswith(":"):
            if rule := regex_entry(source.lstrip(), target.lstrip()):
                rules.append(rule)
    if len(rules) > 2000:
        print(f"Правил с подстановкой {len(rules)}, оставляю 2000, чтобы не тормозить игру")
    # XUnity перебирает правила с конца, поэтому самые точные идут последними
    rules = sorted(set(rules[:2000]), key=len)
    return "\n".join(["// Создано gametl", *plain, "", *rules]) + "\n"


# сборка
def _font_bundle(version: str) -> tuple[str, bytes]:
    major = int(re.match(r"\d+", version or "2022")[0])
    name = "arialuni_sdf_u6000" if major >= 6000 else next(
        (f"arialuni_sdf_u{y}" for y in (2022, 2021, 2019, 2018) if major >= y), "arialuni_sdf-u55to2017")
    path = DOWNLOADS / name
    if not path.exists():
        archive = download(*PACKAGES["fonts"])
        with tempfile.TemporaryDirectory(dir=DOWNLOADS) as tmp:
            try:
                r = subprocess.run(["7z", "e", "-y", f"-o{tmp}", str(archive), name], capture_output=True, text=True)
            except FileNotFoundError:
                raise UserError("Нужна программа 7z, чтобы распаковать шрифт: sudo apt install p7zip-full") from None
            if r.returncode or not (Path(tmp) / name).exists():
                raise UserError(f"Не распаковался {archive.name}: {r.stderr[-300:]}")
            (Path(tmp) / name).replace(path)
    return name, path.read_bytes()


def walk(proj, tr, font: Path | None = None, install: bool = False,
         clean: bool = False) -> dict[str, bytes]:
    """clean: набор для чужой игры, где ещё ничего не установлено."""
    rows = json.loads((proj.path / "unity.json").read_text(encoding="utf-8"))
    text = dictionary(rows, tr)
    if not install:
        return {}
    o, out = proj.meta["options"], {}
    target = lang_code(proj.meta["target_lang"])
    build = "il2cpp" if o["il2cpp"] else "mono"
    if clean or not o["has_bepinex"]:
        if not o["arch"]:
            raise UserError("Не определилась разрядность игры (нужна Windows-сборка с UnityPlayer.dll)")
        packages = [f"{build}-{o['arch']}", f"xunity-{build}"]
    elif o["has_xunity"]:
        packages = []
    else:
        packages = [f"xunity-{build}"]
    for name in packages:
        with zipfile.ZipFile(download(*PACKAGES[name])) as z:
            for info in z.infolist():
                if not info.is_dir() and not info.filename.endswith((".xml", "changelog.txt")):
                    out[info.filename] = z.read(info)
    font_name, font_data = _font_bundle(o["unity"])
    out[font_name] = font_data
    if o["has_config"] and not clean:
        print(f"AutoTranslatorConfig.ini уже есть, не меняю. Проверьте в нём Language={target} и FallbackFontTextMeshPro={font_name}")
    elif clean or not (proj.game / "BepInEx/config/AutoTranslatorConfig.ini").exists():
        # для раздачи другим авторы XUnity просят не больше 400; на словарь лимит не влияет.
        # Плагин сам допишет остальные настройки, поэтому созданный файл больше не трогаем
        out["BepInEx/config/AutoTranslatorConfig.ini"] = "\r\n".join([
            "[Service]", "Endpoint=", "", "[General]", f"Language={target}", f"FromLanguage={lang_code(proj.meta['source_lang'])}", "",
            "[TextFrameworks]", "EnableTextMesh=True", "EnableIMGUI=True", "",
            "[Behaviour]", f"MaxCharactersPerTranslation={400 if clean else 1000}", f"FallbackFontTextMeshPro={font_name}", ""]).encode()
    out[f"BepInEx/Translation/{target}/Text/gametl.txt"] = text.encode("utf-8")
    return out
