"""Ошибки, найденные ревью: по тесту на каждую."""

import http.client
import json
import struct
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from gametl import cli, project
from gametl.checks import check
from gametl.config import ROOT, UserError
from gametl.formats import renpy, unity, unreal
from gametl.langs import lang_code
from gametl.llm import LLM
from gametl.project import Project
from gametl.release import readme
from gametl.textfilter import document_strings, foreign_name

from .test_gametl import TempRoot
from .test_unity_unreal import ustr


def docs(name, text, source="English"):
    return list(document_strings(name, text, source))


class Files(TempRoot):
    def setUp(self):
        super().setUp()
        self.game = self.root / "game"
        self.game.mkdir()
        self.file = self.game / "f.json"
        self.file.write_bytes(b"original")
        self.proj = Project.create("p", self.game, "rpgmaker", None, None)
        self.proj.snapshot(["f.json"])

    def interrupted(self, action, **where):
        """Обрывает action при замене файла игры: до неё или сразу после."""
        real = project.os.replace

        def replace(src, dst):
            if Path(dst) == self.file:
                if where["after"]:
                    real(src, dst)
                raise KeyboardInterrupt
            real(src, dst)

        with mock.patch.object(project.os, "replace", replace), self.assertRaises(KeyboardInterrupt):
            action()

    def test_interrupted_apply_and_restore_keep_original(self):
        for after in (False, True):
            self.proj.write_game("f.json", b"first")
            self.interrupted(lambda: self.proj.write_game("f.json", b"second"), after=after)
            fresh = Project.open("p")  # как после перезапуска программы
            self.interrupted(fresh.restore, after=after)
            self.proj = Project.open("p")
            self.assertEqual(self.proj.restore()[1], [])
            self.assertEqual(self.file.read_bytes(), b"original")
            self.assertEqual([p.name for p in self.game.iterdir()], ["f.json"])

    def test_interrupted_apply_can_be_repeated(self):
        for after in (False, True):
            self.interrupted(lambda: self.proj.write_game("f.json", b"new"), after=after)
            self.proj = Project.open("p")
            self.proj.write_game("f.json", b"new2")
            self.assertEqual(self.file.read_bytes(), b"new2")

    def test_unmounted_disk(self):
        self.proj.write_game("f.json", b"tr")
        self.proj.write_game("extra.txt", b"x")
        self.game.rename(self.root / "away")
        before = self.proj.meta_path.read_bytes()
        self.assertIn("недоступна", self.run_cli("restore", "p", code=1))
        with self.assertRaises(UserError):
            self.proj.write_game("f.json", b"tr2")
        self.assertFalse(self.game.exists())
        self.assertEqual(self.proj.meta_path.read_bytes(), before)
        (self.root / "away").rename(self.game)
        self.run_cli("restore", "p")
        self.assertEqual({p.name: p.read_bytes() for p in self.game.iterdir()}, {"f.json": b"original"})

    def test_changed_parameters_are_rejected(self):
        Project.create("p", self.game, "rpgmaker", None, "russian")  # то же самое другим регистром
        for args in (("rpgmaker", None, "German"), ("rpgmaker", "Japanese", None), ("unity", None, None)):
            with self.assertRaises(UserError):
                Project.create("p", self.game, *args)


class Languages(unittest.TestCase):
    def test_cjk_target(self):
        self.assertEqual(check("New Game", "新しいゲーム", "unity", target_lang="Japanese"), ([], []))
        self.assertTrue(check("New Game", "Новая 新しい", "unity", target_lang="Russian")[0])

    def test_codes(self):
        self.assertEqual([lang_code(n) for n in ("Dutch", "Swedish", "Greek", "Traditional Chinese", "nl", "pt-br")],
                         ["nl", "sv", "el", "zh-TW", "nl", "pt-BR"])
        with self.assertRaises(UserError):
            lang_code("Dutsch")


class RenPy(TempRoot):
    def test_dynamic_characters(self):
        stage = self.root / "s"
        (stage / "game").mkdir(parents=True)
        (stage / "game/a.rpy").write_text(
            'define a = DynamicCharacter("player_name")\ndefine b = Character("pname", color="#fff", dynamic=True)\n'
            'define c = Character("Ann (dynamic=True)", what_prefix="(",\n    dynamic=False)\ndefine d = Character("Bob")\n'
            'define e = Character("Eve", who_color=f(1))\ndefine z = foo(dynamic=True)\n')
        names, raw = renpy._characters(stage)
        self.assertEqual(names, {"c": "Ann (dynamic=True)", "d": "Bob", "e": "Eve"})
        self.assertEqual(raw, ["c", "d", "e"])

    def test_strings_use_python_literals(self):
        text = 'translate russian strings:\n    old "Save  slot\\tA\\\\b"\n    new ""\n'
        seen = []
        out = renpy.fill(text, "x", lambda s, **k: seen.append(s), {})
        self.assertEqual(seen, ["Save  slot\tA\\b"])
        self.assertIn('new "Save  slot\\tA\\\\b"', out)

    def test_uninstall_mentions_compiled_files(self):
        proj = Project.create("r", self.root, "renpy", None, None)
        files = ["game/tl/russian/a.rpy", "game/zz_gametl.rpy"]
        proj.meta["options"] = {"tl_folder": "game/tl/russian/"}
        text = readme(proj, files, [], 0, "", "")
        self.assertIn("game/tl/russian/ (всю папку)", text)
        self.assertIn("game/zz_gametl.rpyc", text)
        proj.meta["options"] = {"tl_folder": ""}  # папка была в игре до нас: удалять её целиком нельзя
        text = readme(proj, files, [], 0, "", "")
        self.assertNotIn("всю папку", text)
        self.assertIn("game/tl/russian/a.rpyc", text)


class Documents(unittest.TestCase):
    def test_source_language_column(self):
        self.assertEqual(docs("t", '[{"en":"Good day","ja":"こんにちは"}]', "Japanese"), ["こんにちは"])
        self.assertEqual(docs("t", "key,English,Japanese\nk,Good day,こんにちは\n", "Japanese"), ["こんにちは"])
        self.assertEqual(docs("ui_de.json", '["Guten Tag"]', "German"), ["Guten Tag"])
        self.assertEqual(docs("ui_en.json", '["Good day"]', "German"), [])
        self.assertEqual(docs("ui_pt-BR.json", '["Good day"]'), [])

    def test_language_table_of_source(self):
        rows = [("The cat and the door", "Der Hund und die Katze", "猫とドア")] * 6
        blob = b"".join(ustr(f"k{i}") + struct.pack("<i", 3) + b"".join(map(ustr, r)) for i, r in enumerate(rows))
        for i, source in enumerate(("English", "German", "Japanese")):
            self.assertEqual(unity.language_tables(blob, 0, source), [r[i] for r in rows])

    def test_ordinary_words_are_not_languages(self):
        for name in ("Getting Over It/a", "id_table", "no_sound.json", "What is it.txt", "items", "ui"):
            self.assertFalse(foreign_name(name), name)

    def test_generic_columns_keep_the_rest(self):
        self.assertEqual(docs("t", "id,speaker,text,choice\n1,Old Man,Good day,Go away now\n"), ["Old Man", "Good day", "Go away now"])
        self.assertEqual(docs("t", "id,text,French\n1,Good day,Bon jour\n"), ["Good day"])

        self.assertEqual(docs("t", '{"id":"Some Id","text":"Good day","name":"Old Man"}'), ["Good day", "Old Man"])
        self.assertEqual(docs("t", '{"en":"Good day","it":"Buon giorno"}'), ["Good day"])

    def test_nested_service_keys(self):
        text = '{"scene":{"lines":["Good day to you"]},"class":{"name":"Brave Warrior"},"type":"Some Type"}'
        self.assertEqual(docs("t", text), ["Good day to you", "Brave Warrior"])

    def test_prose_is_not_csv(self):
        lines = ["Well, hello there.", "Come in, sit down.", "No, thanks. I must go."]
        self.assertEqual(docs("dialogue", "\n".join(lines)), lines)


class Unity(TempRoot):
    def make_game(self, name):
        game = self.root / name
        data = game / f"{name}_Data"
        (data / "StreamingAssets").mkdir(parents=True)
        (data / "Managed").mkdir()
        (data / "globalgamemanagers").write_bytes(b"")
        (data / "StreamingAssets/lines.json").write_text('["Good day to you"]')
        return game, data

    def extract(self, game):
        class Env:
            objects, files = [], {}

        fake = mock.Mock(load=lambda p: Env)
        with mock.patch.object(unity, "_unitypy", lambda: fake):
            return self.run_cli("extract", game, "--engine", "unity", "--name", "u")

    def test_title_like_language_and_broken_dll(self):
        game, data = self.make_game("Getting Over It")
        (data / "Managed/Protected.dll").write_bytes(b"x" * 8 + b"BSJB")
        self.assertIn("Protected.dll", self.extract(game))
        rows = json.loads((self.root / "projects/u/unity.json").read_text())
        self.assertEqual([r[0] for r in rows], ["Good day to you"])

    def test_existing_xunity_survives_second_apply(self):
        game, _ = self.make_game("G")
        mine = game / "BepInEx/plugins/XUnity.AutoTranslator/core.dll"
        mine.parent.mkdir(parents=True)
        mine.write_bytes(b"mine")
        (game / "BepInEx/core").mkdir()
        self.extract(game)
        package = self.root / "x.zip"
        with zipfile.ZipFile(package, "w") as z:
            z.writestr("BepInEx/plugins/XUnity.AutoTranslator/core.dll", b"other")
        with mock.patch.object(unity, "_font_bundle", lambda v: ("font", b"f")), \
                mock.patch.object(unity, "download", lambda *a: package):
            self.run_cli("apply", "u")
            self.run_cli("apply", "u")
        self.assertEqual(mine.read_bytes(), b"mine")

    def test_missing_7z(self):
        with mock.patch.object(unity, "DOWNLOADS", self.root), mock.patch.object(unity, "download", lambda *a: self.root / "f.7z"), \
                mock.patch.object(subprocess, "run", side_effect=FileNotFoundError), self.assertRaisesRegex(UserError, "7z"):
            unity._font_bundle("2021.3")
        self.assertEqual(list(self.root.glob("arial*")), [])


class Tools(TempRoot):
    def test_interrupted_repak_unpack(self):
        archive = self.root / "r.tar"
        import tarfile
        (self.root / "repak").write_bytes(b"#!/bin/sh\n")
        with tarfile.open(archive, "w") as t:
            t.add(self.root / "repak", "x/repak")
        with mock.patch.object(unreal, "ROOT", self.root), mock.patch.object(unreal, "download", lambda *a: archive):
            with mock.patch.object(Path, "chmod", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                unreal._repak()
            exe = unreal._repak()
        self.assertTrue(exe.stat().st_mode & 0o100)

    def test_dropped_connection_is_retried(self):
        cfg = {"providers": {"local": {"base_url": "http://x", "model": "m"}}}
        llm = LLM(cfg)
        good = {"choices": [{"message": {"content": '{"1":"а"}'}}]}
        with mock.patch.object(llm, "_request", side_effect=[http.client.IncompleteRead(b""), good]), \
                mock.patch("gametl.llm.time.sleep"):
            self.assertEqual(llm.ask("", "", ["1"]), {"1": "а"})


if __name__ == "__main__":
    unittest.main()
