import contextlib
import io
import json
import pickle
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
import zipfile
import zlib
from pathlib import Path
from unittest import mock

from gametl import cli, project, stats
from gametl.checks import check, translatable
from gametl.config import UserError
from gametl.detect import detect
from gametl.formats import renpy, rpgmaker
from gametl.formats.rpa import Archive
from gametl.llm import LLMError, parse_json
from gametl.project import Project, Unit
from gametl.serve import make_server
from gametl.translate import Translator, make_batches, relevant_terms


class FakeLLM:
    """Переводит в «ПЕР(...)»; answers задаёт очередь ответов для конкретных строк."""

    name, model, workers, tokens_in, tokens_out, requests, cost = "local", "fake", 2, 0, 0, 0, None

    def __init__(self, answers=None, max_batch=None):
        self.answers, self.max_batch, self.calls = answers or {}, max_batch, []

    def ask(self, system, user, ids):
        data = json.loads(user)
        self.calls.append(data)
        self.requests += 1
        self.tokens_in += 1000
        self.tokens_out += 100
        if self.max_batch and len(ids) > self.max_batch:
            raise LLMError("слишком много")
        out = {}
        for s in data["strings"]:
            queue = self.answers.get(s["text"])
            out[s["id"]] = queue.pop(0) if queue else f"ПЕР({s['text']})"
        return out


class TempRoot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patch = mock.patch.object(project, "ROOT", self.root)
        patch.start()
        self.addCleanup(patch.stop)
        prices = mock.patch.object(stats, "load_prices", lambda: ({"deepseek/deepseek-v4.1-flash": (1e-6, 2e-6)}, "2026-01-01"))
        prices.start()  # тесты не ходят в сеть
        self.addCleanup(prices.stop)

    def run_cli(self, *argv, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(cli.main([str(x) for x in argv]), code, out.getvalue())
        return out.getvalue()


class Checks(unittest.TestCase):
    def test_tokens(self):
        self.assertEqual(check("Hi [name]{w}", "Привет [name]{w}", "renpy"), ([], []))
        self.assertTrue(check("Hi [name]", "Привет [имя]", "renpy")[0])
        self.assertTrue(check(r"\C[2]Key\C[0]", r"\C[2]Ключ", "rpgmaker")[0])
        self.assertTrue(check("%1 took %2", "%1 получает урон", "rpgmaker")[0])
        self.assertTrue(check("<b>Go</b> {0}", "<b>Вперёд</b>", "generic")[0])

    def test_plain_percent_is_not_a_token(self):
        self.assertEqual(check("50% discount", "Скидка 50%", "generic"), ([], []))

    def test_warnings(self):
        self.assertTrue(check("You got 5 potions", "У тебя есть зелья", "renpy")[1])
        self.assertEqual(check("Pay 1,000 gold", "Заплати 1 000 золотых", "renpy"), ([], []))
        self.assertTrue(check("Hello there", "Привет 你好", "renpy")[0])

    def test_translatable(self):
        self.assertFalse(translatable("[name]... {w}", "renpy"))
        self.assertTrue(translatable("[name]!? No", "renpy"))


class LLMParsing(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_json('<think>{x}</think>```json\n{"1": "а"}\n```'), {"1": "а"})
        with self.assertRaises(LLMError):
            parse_json("нет")


class Translation(TempRoot):
    def project(self, *units):
        proj = Project.create("t", None, "generic", "English", "Russian")
        proj.set_units(list(units))
        return proj

    def test_retry_then_ok_and_failed(self):
        proj = self.project(Unit("Hi {a}", "f"), Unit("Bye {b}", "f"), Unit("Hi {a}", "g"))
        llm = FakeLLM({"Hi {a}": ["Привет", "Привет {a}"], "Bye {b}": ["Пока"] * 3})
        stats = Translator(proj, llm, {}).run()
        self.assertEqual(stats, {"ok": 1, "warn": 0, "failed": 1})
        self.assertEqual(proj.translations(), {"Hi {a}": "Привет {a}"})
        self.assertEqual(proj.pending(), [])

    def test_warning_does_not_lose_good_answer(self):
        proj = self.project(Unit("Take 5 coins", "f"))
        llm = FakeLLM({"Take 5 coins": ["Возьми монеты", "", ""]})
        self.assertEqual(Translator(proj, llm, {}).run()["warn"], 1)
        self.assertEqual(proj.translations()["Take 5 coins"], "Возьми монеты")

    def test_split_on_error(self):
        proj = self.project(*[Unit(f"Line {i}", "f") for i in range(7)])
        self.assertEqual(Translator(proj, FakeLLM(max_batch=2), {}).run()["ok"], 7)

    def test_usage_and_cost(self):
        proj = self.project(*[Unit(f"Line {i}", "f") for i in range(30)], Unit("Later", "g"))
        Translator(proj, FakeLLM(), {}).run(20)
        Translator(proj, FakeLLM(), {}).run(10)
        first, second = proj.usage()
        self.assertEqual((first["strings"], first["tokens_in"], second["strings"]), (20, 1000, 10))
        out = self.run_cli("stats", "t")
        self.assertIn("вход 2 000, выход 200", out)
        self.assertIn("$0.0024", out)  # 2000 * 1e-6 + 200 * 2e-6
        self.assertIn("Осталось перевести: 1 строк", out)
        Project.create("t2", None, "generic", "English", "Russian")
        self.assertIn("Проектов: 2", self.run_cli("stats"))

    def test_batches_and_terms(self):
        units = [Unit("x" * 10, "a")] * 3 + [Unit("y", "b")]
        self.assertEqual([len(b) for b in make_batches(units, 2, 100)], [2, 1, 1])
        self.assertEqual(len(relevant_terms([("Orc", "Орк", ""), ("Elf", "Эльф", "")], ["Two orcs came"])), 1)

    def test_server(self):
        proj = self.project()
        llm = FakeLLM()
        server = make_server(Translator(proj, llm, {}), 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/translate?from=en&to=ru&text=" + urllib.parse.quote("New <b>Game</b>")
        for _ in range(2):
            with urllib.request.urlopen(url, timeout=5) as r:
                self.assertEqual(r.read().decode(), "ПЕР(New <b>Game</b>)")
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual(len(proj.rows("ok")), 1)


class RenPy(unittest.TestCase):
    TEMPLATE = '''\ufeff# game/script.rpy:1
translate russian start_1:

    # voice "a.ogg"
    # e happy "Say \\"hi\\"\\nnow" (what_size=20)
    voice "a.ogg"
    e happy "" (what_size=20)

translate russian start_2:

    # "Old Man" "Go."
    "Old Man" ""

translate russian start_3:

    # "Done."
    "Готово."

translate russian strings:

    # script.rpy:3
    old "Yes"
    new ""
'''

    def test_fill(self):
        seen = []

        def tr(source, **kw):
            seen.append((source, kw["kind"], kw.get("speaker", "")))
            return {"Yes": 'Да "точно"'}.get(source)

        out = renpy.fill(self.TEMPLATE, "x", tr, {"e": "Eileen"})
        self.assertEqual(seen, [('Say "hi"\nnow', "dialogue", "Eileen"), ("Go.", "dialogue", "Old Man"), ("Yes", "ui", "")])
        self.assertIn('    e happy "Say \\"hi\\"\\nnow" (what_size=20)', out)  # без перевода остаётся оригинал
        self.assertIn('    "Old Man" "Go."', out)
        self.assertIn('    new "Да \\"точно\\""', out)
        self.assertIn('    voice "a.ogg"', out)

    def test_escape_roundtrip(self):
        for s in ('a "b" \\ c', "x  y\nz"):
            self.assertEqual(renpy.decode(renpy.encode(s)), s)

    def test_archive(self):
        key, body = 0xDEADBEEF, b"label start:\n"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.rpa"
            index = {"script.rpy": [(40 ^ key, len(body) ^ key, "")], "../evil": [(40 ^ key, 1 ^ key, "")]}
            path.write_bytes(self._rpa(index, body, key))
            arc = Archive(path)
            self.assertEqual(list(arc.files), ["script.rpy"])
            self.assertEqual(arc.read("script.rpy"), body)

    @staticmethod
    def _rpa(index, body, key):
        head = b"RPA-3.0 %016x %08x\n" % (40 + len(body), key)
        return head.ljust(40, b"\0") + body + zlib.compress(pickle.dumps(index, 2))

    def test_archive_rejects_code(self):
        class Evil:
            def __reduce__(self):
                return (print, ("взлом",))

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.rpa"
            path.write_bytes(self._rpa({"a": Evil()}, b"", 0))
            with self.assertRaises(pickle.UnpicklingError):
                Archive(path)


def cmd(code, *params):
    return {"code": code, "indent": 0, "parameters": list(params)}


class RPGMaker(TempRoot):
    def setUp(self):
        super().setUp()
        self.game = self.root / "My Game"
        data = self.game / "www/data"
        data.mkdir(parents=True)
        files = {
            "System": {"gameTitle": "My Game", "currencyUnit": "Gold", "terms": {
                "basic": ["Level", None], "messages": {"actorDamage": "%1 took %2 damage!"}}},
            "Items": [None, {"id": 1, "name": "Potion", "description": "Heals 50 HP.", "note": "<keep:me>"}],
            "Map001": {"displayName": "Old Town", "events": [None, {"name": "EV001", "pages": [{"list": [
                cmd(101, "Actor1", 0, 0, 2, "Harold"),
                cmd(401, "This is a rather long line of dialogue"), cmd(401, "that continues here."),
                cmd(102, ["Yes", "No"], 1), cmd(402, 0, "Yes"),
                cmd(101, "", 0, 0, 2),
                cmd(401, "\\n<Bob>Hello there."),
                cmd(355, "$gameVariables.setValue(1, 'Yes')"), cmd(0)]}]}]},
        }
        for name, content in files.items():
            (data / f"{name}.json").write_text(json.dumps(content), encoding="utf-8")
        self.before = {p.name: p.read_bytes() for p in data.iterdir()}
        self.data = data

    def test_full_cycle(self):
        self.assertEqual(detect(self.game)[0], "rpgmaker")
        self.run_cli("extract", self.game)
        with mock.patch.object(cli, "LLM", lambda *a: FakeLLM()):
            self.run_cli("translate", "my-game")
        self.run_cli("apply", "my-game")
        self.run_cli("apply", "my-game")  # повторная сборка идёт из оригиналов, а не поверх

        item = json.loads((self.data / "Items.json").read_text())[1]
        self.assertEqual((item["name"], item["note"]), ("ПЕР(Potion)", "<keep:me>"))
        system = json.loads((self.data / "System.json").read_text())
        self.assertEqual(system["gameTitle"], "My Game")
        self.assertEqual(system["terms"]["basic"], ["ПЕР(Level)", None])
        ev = json.loads((self.data / "Map001.json").read_text())["events"][1]["pages"][0]["list"]
        lines = [c["parameters"][0] for c in ev if c["code"] == 401]
        self.assertEqual(" ".join(lines[:2]), "ПЕР(This is a rather long line of dialogue that continues here.)")
        self.assertTrue(all(len(x) <= 38 for x in lines[:-1]))
        self.assertEqual(lines[-1], "\\n<ПЕР(Bob)>ПЕР(Hello there.)")
        self.assertEqual(next(c for c in ev if c["code"] == 355)["parameters"], ["$gameVariables.setValue(1, 'Yes')"])

        self.run_cli("restore", "my-game")
        self.assertEqual({p.name: p.read_bytes() for p in self.data.iterdir()}, self.before)

    def test_untranslated_keeps_original_data(self):
        self.run_cli("extract", self.game)
        self.run_cli("apply", "my-game")
        for name, raw in self.before.items():
            self.assertEqual(json.loads((self.data / name).read_text()), json.loads(raw), name)

    def test_game_update_is_not_overwritten(self):
        self.run_cli("extract", self.game)
        self.run_cli("apply", "my-game")
        updated = self.before["Items.json"].replace(b"Potion", b"Elixir")
        (self.data / "Items.json").write_bytes(updated)
        self.assertIn("изменился после extract", self.run_cli("apply", "my-game", code=1))
        self.assertIn("Items.json", self.run_cli("restore", "my-game"))
        self.assertEqual((self.data / "Items.json").read_bytes(), updated)

    def test_pack(self):
        self.run_cli("extract", self.game)
        out = self.run_cli("pack", "my-game", "--author", "Я")
        self.assertIn("изменённых файлов самой игры", out)
        with zipfile.ZipFile(self.root / "projects/my-game/release/my-game-ru.zip") as z:
            self.assertIn("www/data/Items.json", z.namelist())
            notes = z.read("ПЕРЕВОД_ПРОЧТИ.txt").decode("utf-8-sig")
        self.assertIn("заменит файлы игры в www/data", notes)
        self.assertEqual({p.name: p.read_bytes() for p in self.data.iterdir()}, self.before)  # игру не трогает

    def test_load_and_forget(self):
        self.run_cli("extract", self.game)
        fixes = self.root / "fix.jsonl"
        fixes.write_text('{"source":"Potion","target":"Зелье"}\n{"source":"%1 took %2 damage!","target":"Урон"}\n')
        self.assertIn("отклонено", self.run_cli("load", "my-game", fixes))
        self.run_cli("forget", "my-game", "--grep", ".")
        self.assertEqual(Project.open("my-game").translations(), {"Potion": "Зелье"})

    def test_wrap(self):
        self.assertEqual(rpgmaker.wrap("\\C[2]один\\C[0] два три", 8), ["\\C[2]один\\C[0] два", "три"])
        self.assertEqual(rpgmaker.join_lines(["Short.", "Lines."]), "Short.\nLines.")


class Generic(TempRoot):
    def test_import_export(self):
        src, dst = self.root / "in.jsonl", self.root / "out.jsonl"
        src.write_text('{"id":"a","text":"Start"}\n{"id":"b","text":"123"}\n', encoding="utf-8")
        self.run_cli("import", "g", src)
        with mock.patch.object(cli, "LLM", lambda *a: FakeLLM()):
            self.run_cli("translate", "g")
        self.run_cli("export", "g", dst)
        self.assertEqual([json.loads(l)["translation"] for l in dst.read_text().splitlines()], ["ПЕР(Start)"])


if __name__ == "__main__":
    unittest.main()
