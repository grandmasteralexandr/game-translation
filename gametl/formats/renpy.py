"""Ren'Py: штатная система переводов tl/<язык>.

Шаблоны создаёт сам движок командой translate. Она запускается в отдельной копии скриптов
(projects/<имя>/stage), поэтому в папке игры появляются только готовые файлы перевода.
"""

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from ..config import ROOT, UserError
from ..fonts import FONT_EXT, has_cyrillic
from .rpa import Archive

SETUP = "game/zz_gametl.rpy"  # включает язык, чинит шрифты и имена
STRING = re.compile(r'"((?:\\.|[^"\\])*)"', re.S)
CHARACTER = re.compile(
    r"^\s*(?:define|default)\s+(?:-?\d+\s+)?([\w.]+)\s*=\s*(?!Dynamic)\w*Character\(\s*"
    r"(_\(\s*)?(?:u?\"((?:\\.|[^\"\\])*)\"|u?'((?:\\.|[^'\\])*)')", re.M)
SCRIPT_EXT = (".rpy", ".rpyc", ".rpym", ".rpymc")


def decode(s: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n"}.get(m[1], m[1]), s, flags=re.S)


def encode(s: str) -> str:
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return re.sub(r"(?<= ) ", r"\\ ", s)


def decode_literal(s: str) -> str:
    """В блоках strings Ren'Py читает old и new как литералы Python, а не как реплики."""
    try:
        return ast.literal_eval(f'"{s}"')
    except (ValueError, SyntaxError):
        return decode(s)


def encode_literal(s: str) -> str:
    """То же, что quote_unicode в Ren'Py."""
    s = s.replace("\\", "\\\\").replace('"', '\\"')
    for raw, code in (("\a", "a"), ("\b", "b"), ("\f", "f"), ("\n", "n"), ("\r", "r"), ("\t", "t"), ("\v", "v")):
        s = s.replace(raw, "\\" + code)
    return s


def _say_string(line: str) -> re.Match | None:
    """Литерал с репликой: в `"Имя" "текст"` это второй, иначе первый."""
    found = list(STRING.finditer(line))
    if not found:
        return None
    if len(found) > 1 and line.lstrip().startswith('"'):
        between = line[found[0].end():found[1].start()]
        if re.fullmatch(r"[\w\s@-]*", between) and not re.search(r"\b(with|nointeract|id)\b", between):
            return found[1]
    return found[0]


def _speaker(line: str, names: dict[str, str]) -> str:
    line = line.strip()
    m = _say_string(line)
    if m and m.start() > 0 and line.startswith('"'):
        return decode(STRING.match(line)[1])
    word = re.match(r"[\w.]+", line)
    return names.get(word[0], word[0]) if word else ""


def fill(text: str, rel: str, tr, names: dict[str, str]) -> str:
    """Заполняет пустые строки шаблона. Уже переведённые в игре строки не меняет."""
    out, comments, mode, old = [], [], "", None
    for line in text.split("\n"):
        code = line.strip()
        if m := re.match(r"translate\s+\w+\s+(\w+)\s*:", line):
            mode, comments = ("strings" if m[1] == "strings" else "skip" if m[1] in ("python", "style") else "say"), []
        elif mode == "say" and code.startswith("# "):
            comments.append(code[2:])
        elif mode == "say" and code and not code.startswith("#"):
            original = comments.pop(0) if comments else ""
            src, dst = _say_string(original), _say_string(code)
            if src and dst and not dst[1] and src[1] and not code.startswith("voice "):
                source = decode(src[1])
                target = tr(source, file=rel, kind="dialogue", speaker=_speaker(original, names))
                at = len(line) - len(line.lstrip())
                line = line[:at + dst.start(1)] + encode(target or source) + line[at + dst.end(1):]
        elif mode == "strings" and code.startswith("old "):
            old = STRING.search(code)
        elif mode == "strings" and code.startswith("new ") and old:
            if (dst := STRING.search(line)) and not dst[1]:
                source = decode_literal(old[1])
                target = tr(source, file=rel, kind="ui")
                line = line[:dst.start(1)] + encode_literal(target or source) + line[dst.end(1):]
            old = None
        out.append(line)
    return "\n".join(out)


def _tl(proj) -> str:
    return re.sub(r"\W", "_", proj.meta["target_lang"].lower())


def _archives(game: Path) -> list[Archive]:
    return [Archive(p) for p in sorted((game / "game").rglob("*.rpa"))]


def _build_stage(proj) -> Path:
    """Копия скриптов (и из архивов тоже), остальные файлы игры подключены ссылками."""
    stage = proj.path / "stage"
    shutil.rmtree(stage, ignore_errors=True)
    src = proj.game / "game"
    for arc in _archives(proj.game):
        for name in arc.files:
            if name.endswith(SCRIPT_EXT) or name.endswith("_ren.py"):
                dst = stage / "game" / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(arc.read(name))
    for path in src.rglob("*"):
        rel = path.relative_to(src)
        if not path.is_file() or rel.parts[0] in ("cache", "saves"):
            continue
        dst = stage / "game" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.unlink(missing_ok=True)
        if path.name.endswith(SCRIPT_EXT) or path.name.endswith("_ren.py"):
            shutil.copy2(path, dst)
        else:
            dst.symlink_to(path.resolve())
    return stage


def _decompile(stage: Path) -> None:
    lone = [p for p in (stage / "game").rglob("*.rpyc")
            if not p.with_suffix(".rpy").exists() and not p.with_name(p.stem + ".py").exists()]
    if not lone:
        return
    tool = ROOT / "tools" / "unrpyc" / "unrpyc.py"
    if not tool.exists():
        raise UserError(
            f"В игре {len(lone)} скомпилированных скриптов без исходников. Нужен unrpyc:\n"
            f"  git clone https://github.com/CensoredUsername/unrpyc {tool.parent}\nи снова extract")
    r = subprocess.run([sys.executable, str(tool), *map(str, lone)], capture_output=True, text=True)
    if left := [p.name for p in lone if not p.with_suffix(".rpy").exists()]:
        raise UserError(f"unrpyc не справился с: {', '.join(left[:10])}\n{(r.stdout + r.stderr)[-1500:]}")


def _launcher(proj, opts) -> Path:
    if sdk := opts.get("renpy_sdk"):
        path = Path(sdk).expanduser().resolve() / "renpy.sh"
        if path.exists():
            return path
        raise UserError(f"Нет {path}")
    if any((proj.game / "lib").glob("*linux-x86_64")):
        for path in sorted(proj.game.glob("*.sh")):
            if path.with_suffix(".py").exists():
                return path
    for path in sorted((ROOT / "tools").glob("renpy-*/renpy.sh"), reverse=True):
        return path
    raise UserError(
        "Игра без Linux-версии движка, нужен Ren'Py SDK (https://www.renpy.org/latest.html).\n"
        f"Распакуйте его в {ROOT / 'tools'} или укажите --renpy-sdk ПУТЬ")


def _call_rest(text: str, at: int) -> str:
    """Остаток аргументов вызова до закрывающей скобки, без содержимого строк."""
    out, depth = [], 1
    for m in re.finditer(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|#[^\n]*|.", text[at:at + 5000], re.S):
        c = m[0]
        depth += (c in "([{") - (c in ")]}") if len(c) == 1 else 0
        if depth == 0:
            break
        out.append(c if len(c) == 1 else " ")
    return "".join(out)


def _characters(stage: Path) -> tuple[dict[str, str], list[str]]:
    """Имена персонажей: все и те, что не обёрнуты в _() и сами не переведутся."""
    names, raw = {}, []
    for path in sorted((stage / "game").rglob("*.rpy")):
        if "tl" in path.relative_to(stage / "game").parts[:1]:
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        for m in CHARACTER.finditer(text):
            var, wrapped, a, b = m.groups()
            # при dynamic=True строка не имя, а выражение Python
            if re.search(r"\bdynamic\s*=\s*(?!False\b)", _call_rest(text, m.end())):
                continue
            if name := decode(a or b):
                names[var] = name
                if not wrapped:
                    raw.append(var)
    return names, raw


def _bad_fonts(game: Path) -> list[str]:
    bad = []
    root = game / "game"
    for p in root.rglob("*"):
        if p.suffix.lower() in FONT_EXT and p.is_file() and has_cyrillic(p.read_bytes()) is False:
            bad.append(p.relative_to(root).as_posix())
    for arc in _archives(game):
        bad += [n for n in arc.files if n.lower().endswith(FONT_EXT) and has_cyrillic(arc.read(n)) is False]
    return sorted(set(bad))


def prepare(proj, opts: dict) -> None:
    if not (proj.game / "game").is_dir():
        raise UserError(f"В {proj.game} нет папки game/")
    lang = _tl(proj)
    launcher = _launcher(proj, opts)
    stage = _build_stage(proj)
    _decompile(stage)
    try:
        r = subprocess.run(["sh", str(launcher), str(stage), "translate", lang, "--empty"], capture_output=True,
                           text=True, timeout=600, env={**os.environ, "SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy"})
    except subprocess.TimeoutExpired as e:
        raise UserError("Ren'Py не завершил генерацию шаблонов за 10 минут") from e
    rels = sorted(p.relative_to(stage).as_posix() for p in (stage / "game/tl" / lang).rglob("*.rpy"))
    if r.returncode or not rels:
        log = "".join(p.read_text(encoding="utf-8", errors="replace")[-2500:]
                      for n in ("errors.txt", "traceback.txt") if (p := stage / n).exists())
        raise UserError(f"Ren'Py не создал шаблоны (код {r.returncode}):\n{(r.stdout + r.stderr)[-1500:]}\n{log}")
    names, raw = _characters(stage)
    proj.snapshot(rels, template_root=stage)
    own_folder = not (proj.game / "game/tl" / lang).exists()
    proj.meta["options"] = {"tl_folder": f"game/tl/{lang}/" if own_folder else "", "names": names, "raw_names": raw, "bad_fonts": _bad_fonts(proj.game), "files": rels}
    proj.save()


def _setup(proj, tr, font: Path | None) -> str:
    lang, o = _tl(proj), proj.meta["options"]
    q = lambda s: json.dumps(s, ensure_ascii=False)
    out = ["# Создано gametl. Удалите файл вместе с tl/" + lang + ", чтобы вернуть язык оригинала.",
           "init 999 python:", f"    config.language = {q(lang)}"]
    # DejaVuSans.ttf входит в сам Ren'Py и содержит кириллицу
    repl = f"gametl_font{font.suffix.lower()}" if font else "DejaVuSans.ttf"
    for name in o["bad_fonts"]:
        out += ["    for _b in (False, True):", "        for _i in (False, True):",
                f"            config.font_replacement_map[{q(name)}, _b, _i] = ({q(repl)}, _b, _i)"]
    names = []
    for var in o["raw_names"]:
        if target := tr(o["names"][var], file="characters", kind="name"):
            names.append(f"    {var}.name = {q(target)}")
    if names:
        out += ["", f"translate {lang} python:", *names]
    return "\n".join(out) + "\n"


def walk(proj, tr, font: Path | None = None) -> dict[str, bytes]:
    out = {}
    o = proj.meta["options"]
    setup = _setup(proj, tr, font)
    for rel in o["files"]:
        text = proj.template(rel).read_text(encoding="utf-8-sig")
        out[rel] = fill(text, rel, tr, o["names"]).encode("utf-8-sig")
    out[SETUP] = setup.encode("utf-8-sig")
    if font and o["bad_fonts"]:
        out[f"game/gametl_font{font.suffix.lower()}"] = font.read_bytes()
    return out
