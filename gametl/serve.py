"""HTTP-сервер для XUnity.AutoTranslator (endpoint CustomTranslate): GET /translate?text=..."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .checks import translatable
from .config import UserError
from .project import USABLE, Unit
from .translate import Translator


def make_server(translator: Translator, port: int) -> ThreadingHTTPServer:
    proj = translator.proj
    gate = threading.Semaphore(translator.llm.workers)
    db = threading.Lock()

    def lookup(text: str) -> str | None:
        with db:
            row = proj.db.execute("SELECT target,status FROM translations WHERE source=?", (text,)).fetchone()
        return (row[0] if row[1] in USABLE else text) if row else None

    def translate(text: str) -> str:
        if not translatable(text, proj.engine):
            return text
        if (hit := lookup(text)) is not None:
            return hit
        with gate:
            if (hit := lookup(text)) is None:
                with db:
                    # строка попадает в проект: её потом видно в show и можно поправить через load
                    with proj.db:
                        proj.db.execute("INSERT INTO units(source,file) VALUES(?,?)", (text, "live"))
                translator.batch([Unit(text, "live")])
                hit = lookup(text)
        return hit if hit is not None else text

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            text = parse_qs(url.query).get("text", [""])[0]
            if url.path != "/translate" or not text:
                return self.reply(400, "need /translate?text=")
            try:
                self.reply(200, translate(text))
            except (UserError, OSError) as e:
                print(f"ошибка: {e}", flush=True)
                self.reply(503, "LLM error")

        def reply(self, code: int, text: str):
            data = text.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
