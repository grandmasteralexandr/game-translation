"""Архив с переводом для других игроков: файлы и инструкция."""

import datetime
import zipfile
from pathlib import Path

UNITY_CREDITS = """\
В архив входят без изменений:
  BepInEx (LGPL-2.1)               https://github.com/BepInEx/BepInEx
  XUnity.AutoTranslator (MIT)      https://github.com/bbepis/XUnity.AutoTranslator
"""


def _notes(proj) -> tuple[list[str], list[str]]:
    """(что ещё знать при установке, если не работает) для движка."""
    o = proj.meta["options"]
    if proj.engine == "unity":
        first = "Первый запуск долгий, до нескольких минут."
        if o["il2cpp"]:
            first += " Для него один раз нужен интернет."
        return ([first, "ALT+T в игре переключает перевод и оригинал."],
                ["Текст не изменился: проверьте, что winhttp.dll лежит рядом с exe игры и его не удалил антивирус.",
                 "Уже стоит BepInEx с другими модами: не заменяйте его файлы, скопируйте только папки "
                 "BepInEx/plugins, BepInEx/Translation, BepInEx/config и файл arialuni_sdf_*.",
                 "Linux или Steam Deck: в параметрах запуска Steam укажите WINEDLLOVERRIDES=\"winhttp=n,b\" %command%"])
    if proj.engine == "unreal":
        return ([f"В настройках игры выберите язык оригинала ({proj.meta['source_lang']}): перевод заменяет именно его."],
                ["Текст не изменился: проверьте, что файл .pak лежит в той же папке, что и остальные .pak игры."])
    if proj.engine == "renpy":
        return (["Перевод включается сам."], ["Ошибка при запуске: удалите всё из раздела УДАЛЕНИЕ, вместе с файлами .rpyc. Скорее всего, у вас другая версия игры."])
    return ([], ["Ошибка или странности в игре: верните копию файлов, скорее всего, у вас другая версия игры."])


def readme(proj, files: list[str], replaced: list[str], missing: int, version: str, author: str) -> str:
    install, trouble = _notes(proj)
    steps = ["Закройте игру."]
    if replaced:
        folders = sorted({r.rsplit("/", 1)[0] for r in replaced})
        steps.append("Сделайте копию: перевод заменит файлы игры в " + ", ".join(folders) + ".")
    steps += ["Распакуйте архив в папку игры, туда, где лежит её exe. На вопрос о замене файлов ответьте «да».\n"
              "   Steam: правой кнопкой по игре, Управление, Просмотреть локальные файлы.", "Запустите игру."]
    added = [f for f in files if f not in replaced]
    # целые папки, которых в игре не было, удобнее удалить одной строкой
    roots = sorted({"BepInEx/" if f.startswith("BepInEx/") else f for f in added})
    if proj.engine == "renpy":
        # рядом с каждым .rpy движок создаёт .rpyc и без исходника продолжает загружать его
        folder = proj.meta["options"].get("tl_folder")
        single = [f for f in added if not (folder and f.startswith(folder))]
        roots = ([folder + " (всю папку)"] if folder else []) + single + [f + "c" for f in single if f.endswith(".rpy")]
    out = [f"{proj.meta['name']}: перевод {proj.meta['source_lang']} -> {proj.meta['target_lang']}", "=" * 60,
           f"Собрано: {datetime.date.today():%d.%m.%Y}"]
    out += [f"Версия игры: {version}"] if version else ["Версия игры: не указана. На другой версии перевод может не работать."]
    out += [f"Автор перевода: {author}"] if author else []
    out += ["Перевод сделан нейросетью, возможны ошибки."]
    if missing:
        out.append(f"Часть строк ({missing}) не переведена и останется на языке оригинала.")
    out += ["", "УСТАНОВКА", *[f"{i}. {s}" for i, s in enumerate(steps, 1)]]
    out += ["", *install] if install else []
    out += ["", "УДАЛЕНИЕ"]
    if replaced:
        out.append("Верните сохранённую копию или проверьте целостность файлов игры в Steam.")
    if added:
        out += ["Удалите из папки игры:", *[f"  {r}" for r in roots]]
        if "BepInEx/" in roots:
            out.append("(если BepInEx стоял у вас раньше, удалите только BepInEx/Translation и BepInEx/plugins/XUnity.*)")
    out += ["", "ЕСЛИ НЕ РАБОТАЕТ", *[f"- {t}" for t in trouble],
            "- Игра обновилась: перевод мог перестать подходить, нужна новая сборка."]
    if proj.engine == "unity":
        out += ["", UNITY_CREDITS.rstrip()]
    return "\r\n".join("\n".join(out).split("\n")) + "\r\n"


def pack(proj, files: dict[str, bytes], missing: int, dst: Path, version: str = "", author: str = "") -> list[str]:
    """Пишет zip и возвращает список файлов игры, которые он заменит."""
    ours = set(proj.meta["created"])
    replaced = sorted(f for f in files if f not in ours and proj.original(f).exists())
    text = readme(proj, sorted(files), replaced, missing, version, author)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("ПЕРЕВОД_ПРОЧТИ.txt", text.encode("utf-8-sig"))
        for rel, data in sorted(files.items()):
            z.writestr(rel, data)
    tmp.replace(dst)
    return replaced
