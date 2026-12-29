"""Команды gametl. Порядок работы: detect, extract, terms, translate, show, apply, pack."""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from . import project
from .checks import check, translatable
from .config import UserError, load_config
from .detect import detect
from .formats import ADAPTERS
from .langs import base_code
from .llm import LLM
from .project import Project, Unit
from .stats import one_line, report


def cmd_ping(a, cfg):
    llm = LLM(cfg, a.provider, a.model)
    answer = llm.ask('Translate values to Russian. Return a JSON object {"id": "translation"}.', '{"1": "New Game"}', ["1"])
    print(f"{llm.name}: {llm.base_url}\nмодель: {llm.model}\nNew Game -> {answer.get('1')}")


def cmd_detect(a, cfg):
    engine, notes = detect(_game(a.game))
    print(f"движок: {engine}" + (" (есть готовый адаптер)" if engine in ADAPTERS else " (адаптера нет, см. skill translate-game)"))
    for n in notes:
        print(" -", n)


def _game(path: str) -> Path:
    game = Path(path).expanduser().resolve()
    if not game.is_dir():
        raise UserError(f"Нет папки {game}")
    return game


def _slug(name: str) -> str:
    return re.sub(r"[^\w.-]+", "-", name.lower()).strip("-.") or "game"


def _split(text: str) -> tuple[str, str, str]:
    core = text.strip()
    at = text.find(core)
    return text[:at], core, text[at + len(core):]


def cmd_extract(a, cfg):
    game = _game(a.game)
    engine = a.engine or detect(game)[0]
    if engine not in ADAPTERS:
        raise UserError(f"Для движка {engine} нет адаптера. Извлеките строки в JSONL и загрузите через import")
    proj = Project.create(a.name or _slug(game.name), game, engine,
                          a.source, a.target, cfg)
    if proj.meta["written"]:
        n, skipped = proj.restore()
        print(f"Прошлый перевод снят ({n} файлов), извлекаю из оригиналов")
        if skipped:
            print("Обновились вместе с игрой, беру новую версию:", ", ".join(skipped[:10]))
    adapter = ADAPTERS[engine]
    adapter.prepare(proj, {"renpy_sdk": a.renpy_sdk})
    units = []

    def collect(source, file, kind="", speaker="", context=""):
        core = _split(source)[1]
        if translatable(core, engine):
            units.append(Unit(core, file, kind, speaker, context))

    adapter.walk(proj, collect)
    proj.set_units(units)
    print(f"Проект: {proj.path}")
    cmd_status(argparse.Namespace(project=str(proj.path)), cfg)
    if bad := proj.meta["options"].get("bad_fonts"):
        print("Шрифты без кириллицы:", ", ".join(bad), "\n  apply заменит их: Ren'Py автоматически, RPG Maker и Unreal с --font ФАЙЛ.ttf")


def cmd_status(a, cfg):
    proj = Project.open(a.project)
    rows = proj.rows()
    counts = Counter(r["status"] for r in rows)
    chars = sum(len(r["source"]) for r in rows if r["status"] == "pending")
    print(f"{proj.meta['name']} [{proj.engine}] {proj.meta['source_lang']} -> {proj.meta['target_lang']}")
    print(f"строк: {len(proj.units())}, уникальных: {len(rows)}; "
          + ", ".join(f"{k}: {v}" for k, v in counts.most_common()) + f"; осталось символов: {chars}")
    print("перевод установлен в игру" if proj.meta["written"] else "в игру пока ничего не записано")


def cmd_terms(a, cfg):
    """Кандидаты в глоссарий: говорящие, названия и частые слова с заглавной буквы."""
    proj = Project.open(a.project)
    known = {g[0].lower() for g in proj.glossary()}
    units = proj.units()
    speakers = Counter(u.speaker for u in units if u.speaker)
    names = Counter(u.source for u in units if u.kind == "name")
    words = Counter()
    for u in units:
        # слово в начале предложения заглавное и так, поэтому берём только середину
        for m in re.finditer(r"(?<=[a-z,;] )[A-Z][\w']+(?: (?:of |the )?[A-Z][\w']+)*", u.source):
            words[m[0]] += 1
    for title, counter in (("Говорящие", speakers), ("Названия и имена", names), ("Частые термины", words)):
        items = [f"{t} ({n})" for t, n in counter.most_common(a.n)
                 if t.lower() not in known and (n > 1 or counter is not words)]
        if items:
            print(f"{title}: " + ", ".join(items))


def cmd_translate(a, cfg):
    from .translate import Translator

    proj = Project.open(a.project)
    if a.retry_failed:
        proj.forget([r["source"] for r in proj.rows("failed")])
    llm = LLM(cfg, a.provider, a.model)
    todo = len(proj.pending()[: a.limit])
    print(f"{llm.name} / {llm.model}: переводим {todo} строк", flush=True)
    if not todo:
        return
    stats = Translator(proj, llm, cfg).run(a.limit)
    print(f"Готово: {stats}. Токены: вход {llm.tokens_in}, выход {llm.tokens_out}")
    if line := one_line(cfg, llm.tokens_in, llm.tokens_out):
        print(line)


def cmd_stats(a, cfg):
    if a.project:
        projects = [Project.open(a.project)]
    else:
        projects = [Project(p.parent) for p in sorted((project.ROOT / "projects").glob("*/project.json"))]
        if not projects:
            raise UserError("Проектов пока нет")
    print(report(cfg, projects))


def _print_rows(rows, as_json):
    for r in rows:
        if as_json:
            print(json.dumps(r, ensure_ascii=False))
        else:
            who = f"{r['speaker']}: " if r["speaker"] else ""
            print(f"[{r['status']}{' | ' + r['note'] if r['note'] else ''}] {r['kind']}\n  {who}{r['source']!r}\n  {r['target']!r}")


def cmd_show(a, cfg):
    rows = Project.open(a.project).rows(a.status, a.grep)
    if a.sample and len(rows) > a.sample:
        step = len(rows) / a.sample
        rows = [rows[int(i * step)] for i in range(a.sample)]
    _print_rows(rows[: a.n] if a.n else rows, a.json)


def _read_jsonl(path: str) -> list[dict]:
    text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8-sig")
    out = []
    for n, line in enumerate(text.split("\n"), 1):
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError as e:
                raise UserError(f"{path}, строка {n}: {e}") from e
    return out


def cmd_load(a, cfg):
    proj = Project.open(a.project)
    known = {u.source for u in proj.units()}
    ok = 0
    for r in _read_jsonl(a.file):
        if r["source"] not in known:
            print(f"нет такой строки в игре: {r['source']!r}")
            continue
        errors, _ = check(r["source"], r["target"], proj.engine, target_lang=proj.meta["target_lang"])
        if errors and not a.force:
            print(f"отклонено ({'; '.join(errors)}): {r['source']!r}")
            continue
        proj.put(r["source"], r["target"], "manual")
        ok += 1
    print(f"Загружено правок: {ok}")


def cmd_forget(a, cfg):
    proj = Project.open(a.project)
    if not (a.status or a.grep):
        raise UserError("Укажите --status и/или --grep, чтобы не стереть весь перевод")
    rows = [r for r in proj.rows(a.status, a.grep) if r["status"] != "pending" and (r["status"] != "manual" or a.status == "manual")]
    proj.forget([r["source"] for r in rows])
    print(f"Сброшено: {len(rows)}. Их переведёт следующий translate")


def cmd_import(a, cfg):
    units = []
    for i, r in enumerate(_read_jsonl(a.file)):
        if "text" not in r:
            raise UserError(f"запись {i + 1}: нет поля text")
        if translatable(r["text"], "generic"):
            units.append(Unit(r["text"], r.get("file", ""), r.get("kind", ""), r.get("speaker", ""),
                              r.get("context", ""), str(r.get("id", i))))
    proj = Project.create(a.name, None, "generic", a.source, a.target, cfg)
    proj.set_units(units)
    print(f"Проект: {proj.path}")
    cmd_status(argparse.Namespace(project=str(proj.path)), cfg)


def cmd_export(a, cfg):
    proj = Project.open(a.project)
    done, missing = proj.translations(), 0
    with open(a.file, "w", encoding="utf-8") as f:
        for u in proj.units():
            missing += u.source not in done
            f.write(json.dumps({"id": u.ext_id, "file": u.file, "text": u.source,
                                "translation": done.get(u.source)}, ensure_ascii=False) + "\n")
    print(f"Записано в {a.file}; без перевода: {missing}")


def _build(proj: Project, font_path: str | None, **install) -> tuple[dict[str, bytes], int]:
    """Собирает готовые файлы перевода: {путь: содержимое} и число непереведённых строк."""
    if proj.engine not in ADAPTERS:
        raise UserError("Для этого движка перевод забирается командой export")
    font = Path(font_path).expanduser().resolve() if font_path else None
    if font and not font.is_file():
        raise UserError(f"Нет файла {font}")
    done, missing = proj.translations(), set()

    def lookup(source, **_):
        lead, core, tail = _split(source)
        if core in done:
            return lead + done[core] + tail
        if translatable(core, proj.engine):
            missing.add(core)
        return None

    adapter = ADAPTERS[proj.engine]
    files = adapter.walk(proj, lookup, font, **(install if getattr(adapter, "INSTALL", False) else {}))
    if (bad := proj.meta["options"].get("bad_fonts")) and proj.engine != "renpy" and not font:
        print("Внимание, шрифты без кириллицы:", ", ".join(bad), "- добавьте --font ФАЙЛ.ttf")
    return files, len(missing)


def cmd_apply(a, cfg):
    proj = Project.open(a.project)
    files, missing = _build(proj, a.font, install=True)
    for rel, data in files.items():
        proj.write_game(rel, data)
    print(f"Записано файлов: {len(files)} в {proj.game}. Без перевода осталось строк: {missing}")
    print("Вернуть оригинал: restore", proj.meta["name"])


def cmd_pack(a, cfg):
    from .release import pack

    proj = Project.open(a.project)
    files, missing = _build(proj, a.font, install=True, clean=True)
    code = base_code(proj.meta["target_lang"]) or _slug(proj.meta["target_lang"])
    dst = Path(a.out).expanduser().resolve() if a.out else proj.path / "release" / f"{proj.meta['name']}-{code}.zip"
    replaced = pack(proj, files, missing, dst, a.game_version or "", a.author or "")
    print(f"Архив: {dst} ({dst.stat().st_size / 1e6:.1f} МБ), файлов: {len(files)}, без перевода строк: {missing}")
    if replaced:
        print(f"В архиве {len(replaced)} изменённых файлов самой игры: в них есть её содержимое, учитывайте это при публикации")


def cmd_restore(a, cfg):
    n, skipped = Project.open(a.project).restore()
    print(f"Восстановлено файлов: {n}")
    if skipped:
        print("Не тронуты, их изменил кто-то другой (обновление игры?):", ", ".join(skipped))


def cmd_serve(a, cfg):
    from .serve import make_server
    from .translate import Translator

    proj = Project.create(a.name, None, "generic", a.source, a.target, cfg)
    llm = LLM(cfg, a.provider, a.model)
    server = make_server(Translator(proj, llm, cfg), a.port)
    print(f"{llm.model}: http://127.0.0.1:{a.port}/translate, проект {proj.path}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="gametl", description="Перевод игр через LLM")
    sub = ap.add_subparsers(required=True, metavar="команда")

    def add(name, fn, help, *flags):
        p = sub.add_parser(name, help=help)
        p.set_defaults(fn=fn)
        if "game" in flags:
            p.add_argument("game", help="папка игры")
        if "project" in flags:
            p.add_argument("project", help="имя проекта из projects/ или путь")
        if "llm" in flags:
            p.add_argument("--provider", help="имя из config.toml")
            p.add_argument("--model")
        if "langs" in flags:
            p.add_argument("--source", help="язык оригинала, по-английски (English)")
            p.add_argument("--target", help="язык перевода, по-английски (Russian)")
        return p

    add("ping", cmd_ping, "проверить связь с LLM", "llm")
    add("detect", cmd_detect, "определить движок игры", "game")
    p = add("extract", cmd_extract, "извлечь тексты и создать проект", "game", "langs")
    p.add_argument("--name", help="имя проекта (по умолчанию имя папки)")
    p.add_argument("--engine", choices=ADAPTERS)
    p.add_argument("--renpy-sdk", help="папка Ren'Py SDK")
    add("status", cmd_status, "сводка по проекту", "project")
    p = add("stats", cmd_stats, "расход токенов и стоимость на облачных моделях")
    p.add_argument("project", nargs="?", help="имя проекта; без него сводка по всем")
    p = add("terms", cmd_terms, "кандидаты в глоссарий", "project")
    p.add_argument("-n", type=int, default=60)
    p = add("translate", cmd_translate, "перевести оставшееся; можно прервать и продолжить", "project", "llm")
    p.add_argument("--limit", type=int, help="только первые N строк")
    p.add_argument("--retry-failed", action="store_true")
    p = add("show", cmd_show, "посмотреть строки", "project")
    p.add_argument("--status", choices=["ok", "warn", "failed", "manual", "pending"])
    p.add_argument("--grep", help="регулярное выражение по оригиналу и переводу")
    p.add_argument("--sample", type=int, help="N строк равномерно по игре")
    p.add_argument("-n", type=int, help="не больше N строк")
    p.add_argument("--json", action="store_true")
    p = add("load", cmd_load, 'загрузить правки: JSONL {"source","target"}', "project")
    p.add_argument("file", help="файл или - для stdin")
    p.add_argument("--force", action="store_true", help="принять даже с ошибками проверки")
    p = add("forget", cmd_forget, "сбросить переводы, чтобы перевести заново (ручные не трогает)", "project")
    p.add_argument("--status", choices=["ok", "warn", "failed", "manual"])
    p.add_argument("--grep")
    p = add("apply", cmd_apply, "записать перевод в игру", "project")
    p.add_argument("--font", help="TTF/OTF с кириллицей на замену негодным")
    p = add("pack", cmd_pack, "архив с переводом и инструкцией для других игроков", "project")
    p.add_argument("--out", help="куда записать zip (по умолчанию projects/<имя>/release/)")
    p.add_argument("--game-version", help="версия игры для инструкции")
    p.add_argument("--author", help="подпись автора в инструкции")
    p.add_argument("--font", help="TTF/OTF с кириллицей на замену негодным")
    add("restore", cmd_restore, "вернуть оригинальные файлы", "project")
    p = add("import", cmd_import, 'проект из JSONL {"id","text",...} для движков без адаптера', "langs")
    p.add_argument("name")
    p.add_argument("file")
    p = add("export", cmd_export, "выгрузить перевод в JSONL", "project")
    p.add_argument("file")
    p = add("serve", cmd_serve, "сервер для XUnity.AutoTranslator (Unity)", "langs", "llm")
    p.add_argument("name")
    p.add_argument("--port", type=int, default=8086)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    try:
        a.fn(a, load_config())
    except UserError as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nПрервано, готовое сохранено", file=sys.stderr)
        return 130
    except BrokenPipeError:
        sys.stderr.close()
    return 0
