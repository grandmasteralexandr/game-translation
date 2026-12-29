"""Отличает текст для игрока от идентификаторов, путей и кода.

Нужно там, где строки достаются из двоичных данных без описания полей. Лишняя строка стоит
только времени модели (словарь срабатывает лишь на показанном тексте), а пропущенная останется
непереведённой, поэтому сомнения решаются в пользу текста.
"""

import csv
import io
import json
import re

from .checks import strip_tokens
from .langs import LANG_CODES, base_code, is_latin, names_of

_CODE = re.compile(
    r"https?://|^\s*[{\[]\s*[\"{\[]|[;{}]\s*\n|=>|\(\)|&&|\|\||::|Version=\d|PublicKeyToken|#include|^#(?:if|pragma)"
    r"|^[\w.+`]+, (?:Assembly-|Unity|System|mscorlib)[\w.-]*$|^[0-9a-fA-F]{16,}$|<\w+:|\w+/\w+/|\\\w+\\|^\w+\.\w+\(|\$\{|^(?:SELECT|INSERT|CREATE) ")
_DEBUG = re.compile(
    r"\bnull\b|Exception|GameObject|MonoBehaviour|[Pp]refab|AssetBundle|[Ss]hader|\bAPI\b|\bJSON\b|[Ss]erializ|"
    r"[Tt]extures?\b.*\bformat|[Cc]omponent\b|\bcallback\b|\bindex out\b|\bnot (?:been )?(?:initiali[sz]ed|assigned)\b|"
    r"^\[[A-Z]\w+\]|^\w+(?:\.\w+)+:? |^[A-Z][a-z]+[A-Z]\w*: ")
_WORDISH = re.compile(r"^[A-Z][a-z]+(?:['’-][A-Za-z]+)*[.!?:…]*$|^[A-Z]{2,}[!?:.]*$")
_LETTERS = re.compile(r"[^\W\d_]")
_NON_LATIN = re.compile(r"[\u0370-\u1cff\u3040-\u9fff\uac00-\ud7af]")
_NAMES = {n for n in LANG_CODES if " " not in n}
_CODES = {c[:2] for c in LANG_CODES.values()} | {"jp", "kr", "cn", "tw"}
_EXTRA_CODES = {"ja": {"jp"}, "ko": {"kr"}, "zh": {"cn", "tw"}, "en": {"eng"}, "pt": {"br"}, "uk": {"ua"}}
_WORD_CODES = {"it", "no", "id", "is", "hi", "be", "he", "ms", "el", "da"}  # совпадают с обычными словами
_NAME_PART = re.compile(rf"(?<![A-Za-z])({'|'.join(sorted(_NAMES))})(?![A-Za-z])", re.I)
_CODE_PART = re.compile(rf"(?:^|(?<=[/_\-.(]))({'|'.join(sorted(_CODES))})(?:[-_](?:[A-Za-z]{{2}}|Hans|Hant|419))?(?=$|[/_\-.)])", re.I)
_SKIP_ASSET = re.compile(r"licen[sc]e|readme|changelog|linebreaking|punctuation|credits_legal|third.?party", re.I)
_SKIP_KEY = re.compile(r"^(?:id|guid|uuid|key|type|class|path|file|icon|image|sprite|audio|scene|prefab|tag|tags|color|version|\$.*|.*_id|.*Id|.*Path)$")
_GENERIC_COLUMN = re.compile(r"^\W*(?:source|text|original)\W*$", re.I)


def _own(source: str) -> set[str]:
    code = base_code(source)
    return {source.lower(), code} | names_of(code) | _EXTRA_CODES.get(code, set())


def _languages(name: str) -> set[str]:
    """Языки, упомянутые в имени файла, столбца или ключа."""
    found = {m.lower() for m in _NAME_PART.findall(name)}
    for m in _CODE_PART.finditer(name):
        code = m[1].lower()
        # it, no, id в начале или середине имени скорее слова, чем языки: id_table, no_sound
        if not (code in _WORD_CODES and m.end() < len(name) and name[m.end()] in "_-"):
            found.add(code)
    return found


def foreign_name(name: str, source: str = "English") -> bool:
    """Имя указывает на другой язык: ui_fr.json, Dialogue_ja."""
    found = _languages(name)
    return bool(found) and not found & _own(source)


def own_name(name: str, source: str = "English") -> bool:
    return bool(_languages(name) & _own(source)) or name.strip().lower() in _own(source)


def is_text(s: str, where: str = "data", latin: bool = True) -> bool:
    """where: component (надпись на экране), data (поля объектов и таблицы), code (литералы программы)."""
    core = s.strip()
    if not 2 <= len(core) <= 8000 or "\ufffd" in core:
        return False
    plain = strip_tokens(core, "unity").strip()
    letters = _LETTERS.findall(plain)
    if len(letters) < 2 or (latin and _NON_LATIN.search(plain)):
        return False
    if where == "component":
        return not re.search(r"https?://\S+$", core)
    if _CODE.search(core):
        return False
    if len(letters) < 0.45 * len(re.sub(r"\s", "", plain)):
        return False
    if not re.search(r"\s", plain):
        if re.search(r"[\u3040-\u9fff\uac00-\ud7af]", plain):
            return True
        return bool(_WORDISH.match(plain)) and (where != "code" or len(plain) > 2)
    words = re.findall(r"\S+", plain)
    odd = sum(bool(re.search(r"[_\\/@]\w|\w\.\w|[a-z][A-Z]|^[-+*=<>|]+$", w)) for w in words)
    if odd * 3 > len(words):
        return False
    if where == "code":
        if _DEBUG.search(core):
            return False
        # строчными через пробел в коде обычно пишут имена свойств и анимаций
        return bool(re.search(r"[A-Z]|[.!?:]$|\{\d", core))
    return True


def _source_keys(names: list[str], source: str) -> set[int] | None:
    """Номера полей на языке оригинала. None: таблица одноязычная, нужны все поля."""
    own = {i for i, n in enumerate(names) if own_name(n, source)}
    foreign = {n.strip().lower() for n in names if foreign_name(n, source)} - {"id", "no"}
    # поле it или is считаем языком, только если рядом есть и язык оригинала
    if not (foreign if own else foreign - _WORD_CODES):
        return None
    return own or {i for i, n in enumerate(names) if _GENERIC_COLUMN.match(n)} or None


def _json_strings(node, source: str):
    if isinstance(node, dict):
        # {"en": "...", "fr": "..."}: берём только ветку на языке оригинала
        keys = _source_keys(list(node), source)
        for i, (k, v) in enumerate(node.items()):
            if keys is not None and i not in keys:
                continue
            if not (isinstance(v, str) and _SKIP_KEY.match(k)):
                yield from _json_strings(v, source)
    elif isinstance(node, list):
        for v in node:
            yield from _json_strings(v, source)
    elif isinstance(node, str):
        yield node[1:] if node.startswith("^") else node  # ^ помечает текст в Ink


def _table(text: str) -> list[list[str]] | None:
    """Строки таблицы или None, если это обычный текст с запятыми."""
    for delimiter in "\t;,":
        if delimiter not in text:
            continue
        try:
            rows = [r for r in csv.reader(io.StringIO(text), delimiter=delimiter) if any(c.strip() for c in r)]
        except csv.Error:
            continue
        if len(rows) < 2:
            continue
        sizes = [len(r) for r in rows]
        width = max(set(sizes), key=sizes.count)
        cells = [c for r in rows for c in r[1:]]
        # в тексте после запятой идёт пробел, и число запятых в строках разное
        prose = sum(c.startswith(" ") for c in cells) > 0.2 * len(cells)
        if width >= 2 and sizes.count(width) >= 0.8 * len(rows) and not prose:
            return rows
    return None


def document_strings(name: str, text: str, source: str = "English"):
    """Строки из текстового файла: JSON, CSV/TSV, XML или простой текст."""
    if _SKIP_ASSET.search(name) or foreign_name(name, source):
        return
    latin = is_latin(source)
    text = text.lstrip("\ufeff")
    head = text.lstrip()[:1]
    found = None
    if head in ("{", "["):
        try:
            found = list(_json_strings(json.loads(text, strict=False), source))
        except (ValueError, RecursionError):
            pass
    if found is None and re.match(r"\s*<[?!A-Za-z]", text):
        found = [re.sub(r"&(amp|lt|gt|quot|apos);", lambda m: {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}[m[1]], s)
                 for s in re.findall(r">([^<>]+)<|\b(?:text|name|title|description|value)=\"([^\"]+)\"", text) for s in s if s]
        found = [s.removeprefix("<![CDATA[").removesuffix("]]>") for s in found]
    if found is None:
        if rows := _table(text):
            keep = _source_keys(rows[0], source)
            # заголовок пропускаем, только если узнали в нём языки: иначе это может быть уже текст
            found = [c for r in rows[keep is not None:] for i, c in enumerate(r) if keep is None or i in keep]
    if found is None:
        # key = value или обычные строки (диалоги, Yarn)
        found = []
        for line in text.splitlines():
            if re.match(r"\s*(?://|#|<<|---|===)", line):
                continue
            m = re.match(r"\s*[\w.\-]+\s*=\s*\"?(.*?)\"?;?\s*$", line)
            found.append(m[1] if m else line)
    for s in found:
        if is_text(s, "data", latin):
            yield s


# частые слова, по которым видно язык предложения
_COMMON = {
    "english": "the and you your to of is are it that this what not have was for with my me we be do can will but in on at he she they no yes",
    "french": "le la les des et est une vous je tu il elle nous pas que qui pour dans avec mais ce sont mon votre ne au du plus suis ai",
    "german": "der die das und ist nicht ich du sie wir ein eine zu mit auf für von es aber den dem was wie haben sind bin mein kann war",
    "spanish": "el la los las y es una que de no en por para con pero como mi tu su lo se del al está muy más yo usted esto un",
    "italian": "il la gli le e è una che di non in per con ma come mio tuo si del della sono ho hai questo più un lo io cosa",
    "portuguese": "o a os as e é uma que de não em por para com mas como meu seu se do da você isso mais um eu está são foi",
    "polish": "i w na nie to jest się z do że co jak ale o tak za mnie dla po ty jestem czy już tylko",
}
_COMMON = {k: frozenset(v.split()) for k, v in _COMMON.items()}


def guess_language(text: str) -> str | None:
    """Язык латинского текста или None, если уверенности нет."""
    words = re.findall(r"[^\W\d_]+", text.lower())
    score = sorted(((sum(w in common for w in words), lang) for lang, common in _COMMON.items()), reverse=True)
    if score[0][0] >= 2 and score[0][0] > score[1][0]:
        return score[0][1]
    return None


def other_language(text: str, source: str) -> bool:
    """Предложение точно на другом языке, чем язык оригинала."""
    lang = guess_language(text)
    return source.lower() in _COMMON and lang is not None and lang != source.lower()


_SCRIPTS = {
    "ja": re.compile(r"[\u3040-\u30ff]"), "ko": re.compile(r"[\uac00-\ud7af]"), "zh": re.compile(r"[\u4e00-\u9fff]"),
    "el": re.compile(r"[\u0370-\u03ff]"), "ar": re.compile(r"[\u0600-\u06ff]"), "he": re.compile(r"[\u0590-\u05ff]"),
    "th": re.compile(r"[\u0e00-\u0e7f]"), "hi": re.compile(r"[\u0900-\u097f]"),
}


def language_score(text: str, source: str) -> int:
    """Насколько текст похож на язык оригинала: для выбора столбца в таблице переводов."""
    code = base_code(source)
    if is_latin(source):
        common = _COMMON.get(source.lower()) or _COMMON.get(next(iter(names_of(code) & _COMMON.keys()), ""), frozenset())
        return sum(w in common for w in re.findall(r"[^\W\d_]+", text.lower()))
    script = _SCRIPTS.get(code, re.compile(r"[\u0400-\u04ff]"))
    # в японском тоже есть иероглифы, но в китайском нет каны
    return len(script.findall(text)) - (3 * len(_SCRIPTS["ja"].findall(text)) if code == "zh" else 0)
