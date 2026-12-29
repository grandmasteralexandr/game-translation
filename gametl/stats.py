"""Статистика перевода и сколько он стоил бы на облачных моделях по текущим ценам."""

import datetime
import http.client
import json
import urllib.request
from pathlib import Path

from .config import ROOT

PRICES_URL = "https://openrouter.ai/api/v1/models"
# Токенов на символ оригинала, пока в проекте нет своих замеров (вход больше из-за инструкции и контекста)
DEFAULT_RATIO = (2.5, 0.6)
DEFAULT_COMPARE = ["deepseek/deepseek-v4.1-flash"]


def load_prices(cache: Path | None = None) -> tuple[dict[str, tuple[float, float]], str]:
    """({модель: (цена входного, выходного токена в долларах)}, дата цен). Без сети берёт прошлые цены."""
    cache = cache or ROOT / "projects" / "prices.json"
    try:
        req = urllib.request.Request(PRICES_URL, headers={"User-Agent": "gametl/0.1"})
        with urllib.request.urlopen(req, timeout=10) as r:
            models = json.loads(r.read())["data"]
        prices = {m["id"]: (float(m["pricing"]["prompt"]), float(m["pricing"]["completion"])) for m in models}
        day = datetime.date.today().isoformat()
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"date": day, "prices": prices}), encoding="utf-8")
        return prices, day
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        try:
            saved = json.loads(cache.read_text(encoding="utf-8"))
            return {k: tuple(v) for k, v in saved["prices"].items()}, saved["date"]
        except (OSError, ValueError, KeyError):
            return {}, ""


def cost(price: tuple[float, float], tokens_in: float, tokens_out: float) -> float:
    return price[0] * tokens_in + price[1] * tokens_out


def money(value: float) -> str:
    if value and value < 0.0001:
        return "<$0.0001"
    return f"${value:.4f}" if value < 0.1 else f"${value:,.2f}"


def number(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ")


def duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.0f} с"
    minutes = round(seconds / 60)
    return f"{minutes // 60} ч {minutes % 60} мин" if minutes >= 60 else f"{minutes} мин"


def compare_models(cfg: dict) -> list[str]:
    return cfg.get("stats", {}).get("compare", DEFAULT_COMPARE)


def one_line(cfg: dict, tokens_in: int, tokens_out: int) -> str:
    """Короткая строка после translate; пустая, если цен нет."""
    prices, day = load_prices()
    model = next((m for m in compare_models(cfg) if m in prices), None)
    if not model or not tokens_in:
        return ""
    return f"На {model} этот запуск стоил бы {money(cost(prices[model], tokens_in, tokens_out))} (цены OpenRouter на {day})"


def report(cfg: dict, projects: list) -> str:
    usage = [u for p in projects for u in p.usage()]
    out = [f"{p.meta['name']} [{p.engine}]" for p in projects] if len(projects) == 1 else [f"Проектов: {len(projects)}"]
    total = {k: sum(u[k] for u in usage) for k in ("strings", "chars", "requests", "tokens_in", "tokens_out", "seconds")}
    pending = [r for p in projects for r in p.rows("pending")]
    pending_chars = sum(len(r["source"]) for r in pending)
    prices, day = load_prices()

    if usage:
        out += ["", "Сделано моделью",
                f"  строк: {number(total['strings'])}, символов оригинала: {number(total['chars'])}",
                f"  токенов: вход {number(total['tokens_in'])}, выход {number(total['tokens_out'])}, запросов: {number(total['requests'])}",
                f"  время работы модели: {duration(total['seconds'])}"
                + (f", {total['strings'] / total['seconds']:.1f} строк/с" if total["seconds"] >= 1 else "")]
        out += ["", "По моделям"]
        groups: dict[tuple[str, str], list[dict]] = {}
        for u in usage:
            groups.setdefault((u["provider"], u["model"]), []).append(u)
        for (provider, model), rows in groups.items():
            t_in, t_out = sum(u["tokens_in"] for u in rows), sum(u["tokens_out"] for u in rows)
            known = [u["cost"] for u in rows if u["cost"] is not None]
            if len(known) == len(rows):
                paid = f"списано {money(sum(known))}"
            elif provider == "local":
                paid = "локально, бесплатно (без учёта электричества)"
            elif model in prices:
                paid = f"примерно {money(cost(prices[model], t_in, t_out))}"
            else:
                paid = "цена неизвестна"
            out.append(f"  {provider} / {model.rsplit('/', 1)[-1] if provider == 'local' else model}: "
                       f"{number(sum(u['strings'] for u in rows))} строк, {paid}")
    else:
        out += ["", "Модель ещё ничего не переводила."]

    if total["chars"]:
        ratio = (total["tokens_in"] / total["chars"], total["tokens_out"] / total["chars"])
    else:
        ratio = DEFAULT_RATIO
    rest = (pending_chars * ratio[0], pending_chars * ratio[1])
    if pending:
        line = f"Осталось перевести: {number(len(pending))} строк, {number(pending_chars)} символов"
        if total["strings"] and total["seconds"] >= 1:
            line += f", примерно {duration(total['seconds'] / total['chars'] * pending_chars)} на той же модели"
        out += ["", line]

    if not prices:
        return "\n".join([*out, "", "Цены не загрузились: нет сети."])
    models = [m for m in compare_models(cfg) if m in prices]
    width = max([len(m) for m in models] + [6])
    out += ["", f"Сколько это стоило бы в облаке (цены OpenRouter на {day}, $ за 1 млн токенов: вход / выход)",
            f"  {'модель':<{width}}  {'цена':>13}  {'сделанное':>15}  {'остаток':>15}"]
    for m in models:
        price = f"{prices[m][0] * 1e6:.2f} / {prices[m][1] * 1e6:.2f}"
        did = money(cost(prices[m], total["tokens_in"], total["tokens_out"])) if usage else "-"
        todo = ("~" + money(cost(prices[m], *rest))).replace("~<", "<") if pending else "-"
        out.append(f"  {m:<{width}}  {price:>13}  {did:>15}  {todo:>15}")
    if unknown := [m for m in compare_models(cfg) if m not in prices]:
        out.append("  нет в списке OpenRouter: " + ", ".join(unknown))
    out.append("Оценка: каждая модель считает токены немного по-своему, а рассуждающие тратят на выход больше.")
    return "\n".join(out)
