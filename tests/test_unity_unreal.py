import json
import struct
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from gametl import cli
from gametl.config import ROOT
from gametl.formats import unity, unreal
from gametl.textfilter import document_strings, is_text, other_language

from .test_gametl import FakeLLM, TempRoot


def ustr(s: str) -> bytes:
    raw = s.encode()
    return struct.pack("<i", len(raw)) + raw + b"\0" * (-len(raw) % 4)


class Filter(unittest.TestCase):
    def test_is_text(self):
        for s in ("Sword", "NEW GAME", "Press {0} to jump", "It's over.", "Yes, sir", "Hello, <b>friend</b>!"):
            self.assertTrue(is_text(s), s)
        for s in ("player_run", "Assets/UI/icon.png", "m_Speed", "{0}/{1}", "OnClick", "a", "https://x.y/z",
                  "Foo, Assembly-CSharp", "0123456789abcdef0123456789abcdef", "Привет, друг"):
            self.assertFalse(is_text(s), s)
        self.assertFalse(is_text("Object reference is null here", "code"))
        self.assertTrue(is_text("no saves yet.", "code"))

    def test_documents(self):
        self.assertEqual(list(document_strings("t", '{"id":"Sword of X","name":"Iron Sword","tags":["a_b"]}')), ["Iron Sword"])
        self.assertEqual(list(document_strings("t", '[{"en":"Good day","fr":"Bonjour toi"}]')), ["Good day"])
        self.assertEqual(list(document_strings("t", "key,English,French\nk1,Open door,Ouvrir porte\nk2,\"Go, now\",Allez\n")),
                         ["Open door", "Go, now"])
        self.assertEqual(list(document_strings("ui_fr.json", '{"a":"Good day"}')), [])
        self.assertEqual(list(document_strings("t", "<<if $x>>\nHello there.\n// note here\n")), ["Hello there."])

    def test_language(self):
        self.assertTrue(other_language("Ich habe das nicht gesehen", "english"))
        self.assertFalse(other_language("I have not seen that", "english"))
        self.assertFalse(other_language("Hee-hee", "english"))


class Unity(TempRoot):
    def test_scan(self):
        blob = struct.pack("<iq", 1, 5) + ustr("Hello") + struct.pack("<f", 1.0) + ustr("Две строки\nтекста") + ustr("ok!")
        self.assertEqual([s for _, s in unity.scan_strings(blob)], ["Hello", "Две строки\nтекста", "ok!"])

    def test_language_table(self):
        rows = [("Le chat et la porte", "The cat and the door"), ("", "You are here")] + [("Oui", "Yes")] * 4
        blob = b"".join(ustr(f"key{i}") + struct.pack("<i", 2) + ustr(a) + ustr(b) for i, (a, b) in enumerate(rows))
        self.assertEqual(unity.language_tables(blob, 0), [b for _, b in rows])

    def test_il2cpp(self):
        texts = ["New game", "Ещё"]
        blob = b"".join(t.encode() for t in texts)
        table = b"".join(struct.pack("<II", len(t.encode()), len("".join(texts[:i]).encode())) for i, t in enumerate(texts))
        head = struct.pack("<I5i", 0xFAB11BAF, 29, 32, len(table), 32 + len(table), len(blob)).ljust(32, b"\0")
        self.assertEqual(unity.il2cpp_strings(head + table + blob), texts)
        with self.assertRaises(ValueError):
            unity.il2cpp_strings(b"\0" * 64)

    def test_regex_rules(self):
        self.assertEqual(unity.regex_entry("Day {0}", "День {0}"), 'r:"^Day (?<a0>[\\\\S\\\\s]+?)$"="День ${a0}"')
        self.assertIn("(?<a0>[\\\\S\\\\s]+)$", unity.regex_entry("Name: ", "Имя: "))
        self.assertIn("[\\\\d.,", unity.regex_entry("Level ", "Уровень "))
        self.assertIsNone(unity.regex_entry("{0} of {1}", "{0} из {1}"))  # слишком общий
        self.assertIsNone(unity.regex_entry("The door", "Дверь"))

    def test_escape(self):
        self.assertEqual(unity.escape("a=b\n//c\\"), "a\\=b\\n/\\u002Fc\\\\")

    def test_install_and_restore(self):
        game = self.root / "game"
        game.mkdir()
        proj = cli.Project.create("u", game, "unity", "English", "Russian")
        (proj.path / "unity.json").write_text(json.dumps([["Start", "level0", "ui", "Text"], ["HP: ", "x.dll", "code", ""]]))
        proj.meta["options"] = {"unity": "2021.3", "il2cpp": False, "arch": "x64", "has_bepinex": True, "has_xunity": False, "has_config": False}
        proj.save()
        proj.put("Start", "Начать", "ok")
        proj.put("HP:", "ОЗ:", "ok")
        (game / "BepInEx/plugins").mkdir(parents=True)
        with mock.patch.object(unity, "_font_bundle", lambda v: ("font", b"f")):
            with mock.patch.object(unity, "download", lambda *a: ROOT / "tests/empty.zip"):
                self.run_cli("apply", "u")
            text = (game / "BepInEx/Translation/ru/Text/gametl.txt").read_text(encoding="utf-8")
            self.assertIn("Start=Начать\nHP:=ОЗ:\n", text)
            self.assertIn('"ОЗ: ${a0}"', text)
            config = game / "BepInEx/config/AutoTranslatorConfig.ini"
            self.assertIn("MaxCharactersPerTranslation=1000", config.read_text())
            config.write_text(config.read_text() + "\n[Extra]")  # плагин дописывает настройки сам
            # повторный apply не трогает дописанные настройки и не спорит с ними
            with mock.patch.object(unity, "download", lambda *a: ROOT / "tests/empty.zip"):
                self.run_cli("apply", "u")
            self.assertIn("[Extra]", config.read_text())
            # у автора плагин уже стоит, но в архив для других всё равно входит полный набор
            asked = []
            with mock.patch.object(unity, "download", lambda *a: asked.append(a[0]) or ROOT / "tests/empty.zip"):
                self.run_cli("pack", "u", "--game-version", "1.2")
            self.assertEqual(len(asked), 2)
        with zipfile.ZipFile(proj.path / "release/u-ru.zip") as z:
            self.assertIn("BepInEx/Translation/ru/Text/gametl.txt", z.namelist())
            self.assertIn(b"MaxCharactersPerTranslation=400", z.read("BepInEx/config/AutoTranslatorConfig.ini"))
            self.assertNotIn(b"[Extra]", z.read("BepInEx/config/AutoTranslatorConfig.ini"))
            notes = z.read("ПЕРЕВОД_ПРОЧТИ.txt").decode("utf-8-sig")
        self.assertIn("Версия игры: 1.2", notes)
        self.assertNotIn(str(self.root), notes)
        out = self.run_cli("restore", "u")
        self.assertIn("AutoTranslatorConfig.ini", out)
        self.assertFalse((game / "BepInEx/Translation").exists())


def locres(texts: list[str], version: int = 3) -> bytes:
    s = unreal.pack_string
    keys = b"".join((struct.pack("<I", 7) if version >= 2 else b"") + s(f"Key{i}") + struct.pack("<Ii", 9, i) for i in range(len(texts)))
    body = struct.pack("<I", len(texts)) if version >= 2 else b""
    body += struct.pack("<I", 1) + (struct.pack("<I", 7) if version >= 2 else b"") + s("Menu") + struct.pack("<I", len(texts)) + keys
    table = struct.pack("<i", len(texts)) + b"".join(s(t) + (struct.pack("<i", 1) if version >= 2 else b"") for t in texts)
    return unreal.MAGIC + bytes([version]) + struct.pack("<q", 25 + len(body)) + body + table


class Unreal(TempRoot):
    def test_rewrite(self):
        for version in (1, 2, 3):
            data, seen = locres(["Start", "Выход", ""], version), []
            self.assertEqual(unreal.rewrite_locres(data, lambda t, c: seen.append((t, c))), data)
            self.assertEqual(seen, [("Start", "Menu/Key0"), ("Выход", "Menu/Key1"), ("", "Menu/Key2")])
            out, back = unreal.rewrite_locres(data, lambda t, c: "Начать" if t == "Start" else None), []
            unreal.rewrite_locres(out, lambda t, c: back.append(t))
            self.assertEqual(back, ["Начать", "Выход", ""])

    @unittest.skipUnless((ROOT / "tools/repak/repak").exists(), "нет repak")
    def test_full_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            for lang in ("en", "fr"):
                src = Path(tmp) / f"MyGame/Content/Localization/Game/{lang}/Game.locres"
                src.parent.mkdir(parents=True)
                src.write_bytes(locres(["New Game", "Hello {Name}!"]))
            paks = self.root / "g/MyGame/Content/Paks"
            paks.mkdir(parents=True)
            subprocess.run([ROOT / "tools/repak/repak", "pack", "-q", "--version", "V11", tmp, paks / "MyGame-Windows.pak"], check=True)
        with mock.patch.object(unreal, "ROOT", ROOT):
            self.run_cli("extract", self.root / "g")
            with mock.patch.object(cli, "LLM", lambda *a: FakeLLM()):
                self.run_cli("translate", "g")
            self.run_cli("apply", "g")
            patch, seen = paks / unreal.PATCH, []
            self.assertEqual(unreal._run("list", patch).decode().split(), ["MyGame/Content/Localization/Game/en/Game.locres"])
            unreal.rewrite_locres(unreal._run("get", patch, "MyGame/Content/Localization/Game/en/Game.locres"),
                                  lambda t, c: seen.append(t))
            self.assertEqual(seen, ["ПЕР(New Game)", "ПЕР(Hello {Name}!)"])
            self.run_cli("restore", "g")
            self.assertEqual([p.name for p in paks.iterdir()], ["MyGame-Windows.pak"])
