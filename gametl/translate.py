"""Батчевый перевод через LLM с проверками и повторами."""

import json
import re
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from .checks import check
from .llm import LLM, LLMError
from .project import Project, Unit

SYSTEM = """\
You are a professional video game localizer translating from {src} to {tgt}.

Rules:
- Input is JSON. Translate every entry of "strings" and return one JSON object that maps each "id" to its translated text. Nothing else.
- Copy placeholders, tags and control codes (for example [name], {{b}}, <color=red>, \\C[2], %s, %1) exactly as they are, and keep all of them. Never translate what is inside them.
- Keep every number. Do not add explanations, notes or quotation marks that are not in the source.
- Write natural, idiomatic {tgt} as in a professionally localized game, not word for word. Match each character's tone, including slang and profanity.
- Use "speaker" and "context" to choose the grammatical gender and the formal or informal address. Keep them consistent.
- kind "ui", "choice" and "name" are interface labels: keep them as short as the source.
- "context" holds preceding lines for reference only. Do not return them.
- "glossary" is mandatory: use those terms, inflected as grammar requires."""


def system_prompt(proj: Project) -> str:
    text = SYSTEM.format(src=proj.meta["source_lang"], tgt=proj.meta["target_lang"])
    if style := proj.style():
        text += "\n\nAbout this game:\n" + style
    return text


def relevant_terms(glossary, texts: list[str]) -> list[dict]:
    blob = "\n".join(texts)
    out = []
    for src, tgt, note in glossary:
        if re.search(rf"(?<!\w){re.escape(src)}(?:s|es|'s)?(?!\w)", blob, re.I):
            out.append({"source": src, "target": tgt} | ({"note": note} if note else {}))
    return out


def make_batches(units: list[Unit], size: int, chars: int) -> list[list[Unit]]:
    """Режет по размеру и по границам файлов, чтобы сцены не смешивались."""
    out: list[list[Unit]] = []
    total = 0
    for u in units:
        if not out or len(out[-1]) >= size or total + len(u.source) > chars or out[-1][-1].file != u.file:
            out.append([])
            total = 0
        out[-1].append(u)
        total += len(u.source)
    return out


class Translator:
    def __init__(self, proj: Project, llm: LLM, cfg: dict):
        self.proj, self.llm = proj, llm
        t = cfg.get("translate", {})
        self.size, self.chars = t.get("batch_size", 20), t.get("batch_chars", 3000)
        self.context_lines, self.retries = t.get("context_lines", 5), t.get("retries", 2)
        self.system = system_prompt(proj)
        self.glossary = proj.glossary()
        self.lock = threading.Lock()
        self.usage_id: int | None = None
        self.started = time.strftime("%Y-%m-%d %H:%M:%S")
        self.strings = self.chars_done = 0
        self.busy = 0.0
        self.stats = {"ok": 0, "warn": 0, "failed": 0}
        all_units = proj.units()
        self.previous: dict[str, list[Unit]] = {}  # строка -> реплики перед ней в том же файле
        for i, u in enumerate(all_units):
            if u.source not in self.previous:
                self.previous[u.source] = [p for p in all_units[max(0, i - self.context_lines):i]
                                           if p.file == u.file and p.kind == "dialogue"]
        self.done = proj.translations()

    def _ask(self, units: list[Unit], problems: dict[str, str] | None = None) -> dict[str, str]:
        ids = [str(i) for i in range(1, len(units) + 1)]
        strings = []
        for i, u in zip(ids, units):
            item = {"id": i, "text": u.source}
            item |= {k: v for k, v in (("kind", u.kind), ("speaker", u.speaker), ("where", u.context)) if v}
            if problems and u.source in problems:
                item["previous_attempt_was_wrong"] = problems[u.source]
            strings.append(item)
        payload: dict = {}
        if terms := relevant_terms(self.glossary, [u.source for u in units]):
            payload["glossary"] = terms
        if units[0].kind == "dialogue" and (prev := self.previous.get(units[0].source)):
            payload["context"] = [
                {"speaker": p.speaker, "text": p.source, "translation": self.done.get(p.source, "")} for p in prev]
        payload["strings"] = strings
        reply = self.llm.ask(self.system, json.dumps(payload, ensure_ascii=False), ids)
        return {u.source: reply[i] for i, u in zip(ids, units) if i in reply}

    def _ask_split(self, units: list[Unit]) -> dict[str, str]:
        """При сбое делит батч пополам: одна плохая строка не губит остальные."""
        try:
            return self._ask(units)
        except LLMError as e:
            if len(units) == 1:
                print(f"\n  сбой: {e}: {units[0].source[:60]!r}", file=sys.stderr)
                return {}
            mid = len(units) // 2
            return self._ask_split(units[:mid]) | self._ask_split(units[mid:])

    def _save(self, u: Unit, target: str, status: str, note: str) -> None:
        with self.lock:
            self.proj.put(u.source, target, status, note, self.llm.model)
            if status != "failed":
                self.done[u.source] = target
            self.stats[status] += 1

    def _save_usage(self, units: list[Unit], seconds: float) -> None:
        llm = self.llm
        with self.lock:
            self.strings += len(units)
            self.chars_done += sum(len(u.source) for u in units)
            self.busy += seconds / llm.workers
            self.usage_id = self.proj.save_usage(self.usage_id, {
                "started": self.started, "provider": llm.name, "model": llm.model, "strings": self.strings,
                "chars": self.chars_done, "requests": llm.requests, "tokens_in": llm.tokens_in,
                "tokens_out": llm.tokens_out, "cost": llm.cost, "seconds": self.busy})

    def batch(self, units: list[Unit]) -> None:
        start = time.time()
        self._translate(units)
        self._save_usage(units, time.time() - start)

    def _translate(self, units: list[Unit]) -> None:
        engine, lang = self.proj.engine, self.proj.meta["target_lang"]
        reply = self._ask_split(units)
        for u in units:
            target = reply.get(u.source, "")
            errors, warnings = check(u.source, target, engine, u.kind, lang)
            best = (target, warnings) if not errors else None
            for _ in range(self.retries):
                if not errors and not warnings:
                    break
                try:
                    target = self._ask([u], {u.source: f"{target!r}: {'; '.join(errors + warnings)}"}).get(u.source, "")
                except LLMError:
                    continue
                errors, warnings = check(u.source, target, engine, u.kind, lang)
                if not errors and (best is None or len(warnings) < len(best[1])):
                    best = (target, warnings)
            if best is None:
                self._save(u, target, "failed", "; ".join(errors))
            else:
                self._save(u, best[0], "warn" if best[1] else "ok", "; ".join(best[1]))

    def run(self, limit: int | None = None) -> dict:
        units = self.proj.pending()[:limit]
        batches = make_batches(units, self.size, self.chars)
        start, finished = time.time(), 0
        pool = ThreadPoolExecutor(self.llm.workers)
        try:
            queue = iter(batches)
            active = {pool.submit(self.batch, b) for _, b in zip(range(self.llm.workers), queue)}
            while active:
                ready, active = wait(active, return_when=FIRST_COMPLETED)
                for f in ready:
                    f.result()
                    if (b := next(queue, None)) is not None:
                        active.add(pool.submit(self.batch, b))
                n, spent = sum(self.stats.values()), time.time() - start
                finished += len(ready)
                left = spent / n * (len(units) - n)
                line = f"{n}/{len(units)}  ok {self.stats['ok']}  warn {self.stats['warn']}  failed {self.stats['failed']}  осталось ~{left / 60:.0f} мин"
                if sys.stderr.isatty():
                    print("\r" + line + "   ", end="", file=sys.stderr, flush=True)
                elif finished % 20 < len(ready) or not active:
                    print(line, file=sys.stderr, flush=True)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        if sys.stderr.isatty():
            print(file=sys.stderr)
        return self.stats
