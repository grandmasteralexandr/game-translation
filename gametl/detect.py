"""Определение движка по файлам игры."""

import os
from pathlib import Path


def _listing(game: Path, depth: int = 5, limit: int = 60000) -> list[str]:
    out = []
    for root, dirs, files in os.walk(game):
        rel = Path(root).relative_to(game)
        if len(rel.parts) >= depth:
            dirs.clear()
        dirs.sort()
        out += [(rel / f).as_posix() for f in files]
        if len(out) > limit:
            break
    return out


def detect(game: Path) -> tuple[str, list[str]]:
    """Возвращает (движок, подробности)."""
    files = _listing(game)
    low = [f.lower() for f in files]
    names = {f.rsplit("/", 1)[-1] for f in low}
    ends = lambda *ext: [f for f, l in zip(files, low) if l.endswith(ext)]
    notes = []
    if any("anticheat" in f or "battleye" in f for f in low):
        notes.append("найден античит: менять файлы такой игры опасно, могут забанить")

    if (game / "game").is_dir() and ((game / "renpy").is_dir() or ends(".rpa", ".rpyc", ".rpy")):
        notes.append(f"архивов .rpa: {len(ends('.rpa'))}, исходников .rpy: {len(ends('.rpy'))}, .rpyc: {len(ends('.rpyc'))}")
        tl = game / "game/tl"
        if tl.is_dir():
            notes.append("языки в tl/: " + ", ".join(sorted(p.name for p in tl.iterdir() if p.is_dir())))
        return "renpy", notes
    for rel, js in (("www/data", "www/js"), ("data", "js")):
        if (game / rel / "System.json").exists():
            mz = (game / js / "rmmz_core.js").exists()
            return "rpgmaker", notes + ["версия MZ" if mz else "версия MV"]
    if found := ends(".rgss3a", ".rgss2a", ".rgssad", ".rvdata2", ".rvdata", ".rxdata"):
        return "rpgmaker-old", notes + [f"XP/VX/Ace: {found[0]}"]
    if any(n in names for n in ("globalgamemanagers", "data.unity3d", "unityplayer.dll", "unityplayer.so")):
        il2cpp = any(n in names for n in ("gameassembly.dll", "gameassembly.so", "global-metadata.dat"))
        notes.append("сборка IL2CPP" if il2cpp else "сборка Mono")
        if any("bepinex/" in f for f in low):
            notes.append("BepInEx уже установлен")
        if any("aa/catalog" in f or "localization" in f for f in low):
            notes.append("есть Addressables или локализация: проверьте строковые таблицы")
        return "unity", notes
    if (paks := ends(".pak", ".utoc")) and any("/paks/" in f for f in low):
        return "unreal", notes + ["контейнеры: " + ", ".join(paks[:5])] + (
            ["формат IoStore (.utoc/.ucas)"] if ends(".utoc") else [])
    if found := ends(".pck"):
        return "godot", notes + [f"пакет {found[0]}"]
    for f in ends(".exe", ".x86_64"):
        # Godot умеет дописывать пакет в конец исполняемого файла
        with (game / f).open("rb") as fh:
            fh.seek(0, 2)
            if fh.tell() > 4 and fh.seek(-4, 2) and fh.read(4) == b"GDPC":
                return "godot", notes + [f"пакет внутри {f}"]
    if found := ends("data.win", "game.unx"):
        return "gamemaker", notes + [found[0]]
    if found := ends(".xp3"):
        return "kirikiri", notes + [found[0]]
    if found := ends(".wolf"):
        return "wolf-rpg", notes + [found[0]]
    if found := ends(".asar"):
        return "electron", notes + [found[0]]
    texty = ends(".json", ".csv", ".po", ".xml", ".ini", ".lua", ".txt", ".strings", ".html")
    return "unknown", notes + ([f"текстовые файлы ({len(texty)}): " + ", ".join(texty[:8])] if texty else [])
