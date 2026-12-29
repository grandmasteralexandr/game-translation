"""Клиент OpenAI-совместимого API на стандартной библиотеке."""

import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

from .config import UserError


class LLMError(Exception):
    """Ответ не получен или не разобран; запрос можно повторить меньшим батчем."""


class LLM:
    def __init__(self, cfg: dict, provider: str | None = None, model: str | None = None):
        self.name = provider or cfg.get("provider", "local")
        providers = cfg.get("providers", {})
        if self.name not in providers:
            raise UserError(f"Провайдер {self.name!r} не описан в config.toml (есть: {', '.join(providers)})")
        p = providers[self.name]
        self.base_url = p["base_url"].rstrip("/")
        self.workers = int(p.get("workers", 1))
        self.max_tokens = int(p.get("max_tokens", 6000))
        self.timeout = float(p.get("timeout", 300))
        self.extra_body = p.get("extra_body", {})
        self.temperature = cfg.get("translate", {}).get("temperature", 0.2)
        self.use_schema = p.get("json_schema", True)
        self._lock = threading.Lock()
        self.tokens_in = self.tokens_out = self.requests = 0
        self.cost: float | None = None  # сколько списал провайдер, если он это сообщает

        self.key = ""
        if env := p.get("api_key_env"):
            self.key = os.environ.get(env, "")
            if not self.key:
                raise UserError(f"Для провайдера {self.name} нужна переменная окружения {env}")
        self.model = model or p.get("model", "")
        if self.model == "auto":
            models = self.models()
            if not models:
                raise UserError(f"{self.base_url}/models вернул пустой список")
            self.model = models[0]
        if not self.model:
            raise UserError(f"Не выбрана модель: --model ИМЯ или providers.{self.name}.model в конфиге")

    def _request(self, path: str, body: dict | None = None) -> dict:
        headers = {"Content-Type": "application/json", "User-Agent": "gametl/0.1"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base_url + path, data, headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read())

    def models(self) -> list[str]:
        try:
            return [m["id"] for m in self._request("/models").get("data", [])]
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise UserError(f"LLM недоступна по адресу {self.base_url}: {e}") from e

    def _post(self, body: dict) -> dict:
        """POST с повторами на временных ошибках (429, 5xx, обрыв связи)."""
        for attempt in range(5):
            try:
                return self._request("/chat/completions", body)
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace")[:500]
                if e.code == 400 and "response_format" in body:
                    # провайдер не умеет json_schema: дальше обходимся промптом
                    self.use_schema = False
                    body = {k: v for k, v in body.items() if k != "response_format"}
                    continue
                if e.code in (401, 402, 403, 404):
                    raise UserError(f"{self.name}: HTTP {e.code}: {text}") from e
                if e.code != 429 and e.code < 500:
                    raise LLMError(f"HTTP {e.code}: {text}") from e
                err, retry_after = f"HTTP {e.code}: {text}", e.headers.get("Retry-After", "")
                delay = min(int(retry_after), 60) if retry_after.isdigit() else 2**attempt
            except TimeoutError as e:
                raise LLMError(f"таймаут {self.timeout:.0f} с") from e
            except (OSError, ValueError, http.client.HTTPException) as e:
                err, delay = f"{type(e).__name__}: {e}", 2**attempt
            if attempt < 4:
                time.sleep(delay)
        raise UserError(f"{self.name}: сервер не отвечает после 5 попыток: {err}")

    def ask(self, system: str, user: str, ids: list[str]) -> dict[str, str]:
        """Просит JSON-объект {id: перевод}. Недостающие id просто отсутствуют в ответе."""
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            **self.extra_body,
        }
        if self.use_schema:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "translations",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "properties": {i: {"type": "string"} for i in ids},
                        "required": ids,
                        "additionalProperties": False,
                    },
                },
            }
        reply = self._post(body)
        try:
            choice = reply["choices"][0]
            content = choice["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"неожиданный ответ: {str(reply)[:300]}") from e
        usage = reply.get("usage") or {}
        with self._lock:
            self.tokens_in += usage.get("prompt_tokens") or 0
            self.tokens_out += usage.get("completion_tokens") or 0
            self.requests += 1
            if isinstance(usage.get("cost"), (int, float)):
                self.cost = (self.cost or 0) + usage["cost"]
        if choice.get("finish_reason") == "length":
            raise LLMError("ответ обрезан по max_tokens")
        data = parse_json(content)
        return {i: data[i] for i in ids if isinstance(data.get(i), str)}


def parse_json(text: str) -> dict:
    """Достаёт JSON-объект из ответа, даже если вокруг него ```json или размышления."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise LLMError(f"в ответе нет JSON: {text[:200]!r}")
    try:
        data = json.loads(text[start : end + 1], strict=False)
    except ValueError as e:
        raise LLMError(f"битый JSON: {e}") from e
    if not isinstance(data, dict):
        raise LLMError("ответ не JSON-объект")
    return data
