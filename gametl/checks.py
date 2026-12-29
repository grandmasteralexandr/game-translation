"""Проверки перевода. errors не пускают строку в игру, warnings только помечают её."""

import re
from collections import Counter

from .langs import is_cjk

# Служебные вставки, которые обязаны уцелеть при переводе, по движкам.
TOKENS = {
    "renpy": r"\[\[|\{\{|\[[^\[\]]+(?:\[[^\[\]]*\][^\[\]]*)*\]|\{[^{}]*\}|%\(\w+\)[a-z]|%%",
    "rpgmaker": r"\\[A-Za-z]+(?:\[[^\]]*\]|<[^>]*>)?|\\[.|!^<>{}$\\]|%\d+|<[^<>\n]+>",
    "unity": r"</?[A-Za-z#][^<>\n]*>|\{[^{}\n]*\}|\[[a-z]\w*\]|\\[nrt]",
    "unreal": r"</?[\w.]*(?:\s+\w+=\"[^\"]*\")*\s*/?>|\{[^{}\n]*\}|%[-+0-9.]*[sdifu](?![A-Za-z])",
    "generic": r"</?[A-Za-z#][^<>\n]*>|\$?\{[^{}\n]*\}|\[[^\[\]\n]+\]|%\d+\$[a-z]"
    r"|%[-+0]?\d*(?:\.\d+)?[sdifuxXc](?![A-Za-z])|\\[nrt]",
}
_COMPILED = {k: re.compile(v) for k, v in TOKENS.items()}
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_WORD = re.compile(r"[^\W\d_]{2,}")


def _pattern(engine: str) -> re.Pattern:
    return _COMPILED.get(engine, _COMPILED["generic"])


def tokens(text: str, engine: str) -> list[str]:
    return _pattern(engine).findall(text)


def strip_tokens(text: str, engine: str) -> str:
    return _pattern(engine).sub(" ", text)


def translatable(text: str, engine: str) -> bool:
    """Есть ли в строке хоть одно слово помимо тегов и переменных."""
    return bool(re.search(r"[^\W\d_]", strip_tokens(text, engine)))


def _numbers(text: str) -> Counter:
    text = re.sub(r"(?<=\d)[ ,.\u00a0\u202f](?=\d{3}(?!\d))", "", text)
    return Counter(re.findall(r"\d+", text))


def check(source: str, target: str, engine: str, kind: str = "",
          target_lang: str = "") -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    if not target.strip():
        return ["пустой перевод"], []

    want, got = Counter(tokens(source, engine)), Counter(tokens(target, engine))
    if want != got:
        if lost := want - got:
            errors.append("потеряно: " + " ".join(lost.elements()))
        if extra := got - want:
            errors.append("лишнее: " + " ".join(extra.elements()))
    if not is_cjk(target_lang) and _CJK.search(target) and not _CJK.search(source):
        errors.append("иероглифы в переводе")

    src, tgt = strip_tokens(source, engine), strip_tokens(target, engine)
    if missing := _numbers(src) - _numbers(tgt):
        warnings.append("пропали числа: " + " ".join(missing.elements()))
    if source.strip() == target.strip() and len(_WORD.findall(src)) >= 3:
        warnings.append("не переведено")
    if kind != "dialogue" and source.count("\n") != target.count("\n"):
        warnings.append("изменилось число строк")
    if len(tgt.strip()) > 25 and len(tgt.strip()) > 2.2 * len(src.strip()):
        warnings.append("слишком длинно")
    return errors, warnings
