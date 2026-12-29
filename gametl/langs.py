"""Языки: коды для плагинов и папок локализации, письменность."""

import re

from .config import UserError

LANG_CODES = {
    "english": "en", "russian": "ru", "japanese": "ja", "korean": "ko", "german": "de", "french": "fr", "spanish": "es",
    "italian": "it", "portuguese": "pt", "brazilian portuguese": "pt-BR", "polish": "pl", "ukrainian": "uk",
    "belarusian": "be", "turkish": "tr", "czech": "cs", "slovak": "sk", "dutch": "nl", "swedish": "sv", "danish": "da",
    "norwegian": "no", "finnish": "fi", "hungarian": "hu", "romanian": "ro", "bulgarian": "bg", "serbian": "sr",
    "croatian": "hr", "greek": "el", "arabic": "ar", "hebrew": "he", "persian": "fa", "hindi": "hi", "thai": "th",
    "vietnamese": "vi", "indonesian": "id", "malay": "ms", "kazakh": "kk", "georgian": "ka", "armenian": "hy",
    "lithuanian": "lt", "latvian": "lv", "estonian": "et", "chinese": "zh", "simplified chinese": "zh-CN",
    "traditional chinese": "zh-TW",
}
_NOT_LATIN = {"ru", "uk", "be", "bg", "sr", "el", "ar", "he", "fa", "hi", "th", "kk", "ka", "hy", "ja", "ko", "zh"}


def _find(name: str) -> str | None:
    key = " ".join(name.lower().split())
    if m := re.fullmatch(r"(simplified|traditional) chinese|chinese \(?(simplified|traditional)\)?", key):
        key = f"{m[1] or m[2]} chinese"
    if key in LANG_CODES:
        return LANG_CODES[key]
    # можно указать и сам код: nl, pt-BR
    if re.fullmatch(r"[a-z]{2}(?:[-_][a-z]{2,4})?", key) and key[:2] in {c[:2] for c in LANG_CODES.values()}:
        return key[:2] + (f"-{key[3:].upper() if len(key) == 5 else key[3:].title()}" if len(key) > 2 else "")
    return None


def lang_code(name: str) -> str:
    if code := _find(name):
        return code
    raise UserError(f"Незнакомый язык {name!r}. Укажите название по-английски (Dutch) или код (nl)")


def base_code(name: str) -> str:
    """Двухбуквенный код без региона; пустая строка для незнакомого языка."""
    return (_find(name) or "")[:2]


def is_latin(name: str) -> bool:
    return base_code(name) not in _NOT_LATIN


def is_cjk(name: str) -> bool:
    return base_code(name) in ("ja", "ko", "zh")


def names_of(code: str) -> set[str]:
    return {n for n, c in LANG_CODES.items() if c[:2] == code}
