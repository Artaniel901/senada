"""Typed text with the source on automatic. The script or the commonest words name the language; what those
leave open is asked of Penalar. A wrong name costs the meaning: Penalar is then told the wrong language and
gets no slang dictionary. Run: python -m unittest discover -s tests"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_home = tempfile.TemporaryDirectory(prefix="senada-test-", ignore_cleanup_errors=True)  # gone again when Python ends
os.environ.setdefault("SENADA_HOME", _home.name)

from senada import app, detect, reason  # noqa: E402


class Guess(unittest.TestCase):
    def test_everyday_indonesian_is_known(self):
        # These were taken for Spanish ("lo"), Malay ("boleh"), French and English.
        for text in ("Kok lo baper sih, gue kan cuma bercanda.", "Boleh juga idemu.", "Gue spill dikit ya, ternyata dia udah taken.",
                     "Kepo banget sih lo.", "Anak-anak boleh juga ikut kelas ini.", "Makanannya enak tapi harganya mahal"):
            self.assertEqual(detect.guess(text), ("id", True), text)

    def test_a_guess_called_sure_is_right(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "slang_cases.tsv"), encoding="utf-8") as f:
            rows = [r.rstrip("\n").split("\t") for r in f if r.strip() and not r.startswith("#")]
        self.assertGreater(len(rows), 60)
        for src, _, text, _ in rows:
            lang, sure = detect.guess(text)
            self.assertTrue(lang == src or not sure, f"{lang}: {text}")

    def test_a_language_without_a_word_list_is_left_open(self):
        for text in ("Jag har inte sett honom sedan i går.", "En tiedä, missä hän asuu.", "Nem tudom, hol lakik.", "Nevím, kde bydlí."):
            self.assertFalse(detect.guess(text)[1], text)

    def test_one_word_is_not_enough(self):
        for text in ("Thanks bro", "ok siap", "air", "Kangen"):
            self.assertFalse(detect.guess(text)[1], text)
        self.assertEqual(detect.detect("Kangen"), "id")  # still the best guess where nobody can be asked

    def test_neighbours_that_share_a_script(self):
        for lang, text in (("ru", "Я не знаю, где он сейчас."), ("uk", "Я не знаю, де він зараз є."), ("ar", "لا أعرف أين هو الآن"),
                           ("fa", "من نمی دانم او کجا است"), ("ur", "مجھے نہیں معلوم وہ کہاں ہے")):
            self.assertEqual(detect.guess(text)[0], lang, text)

    def test_nothing_to_ask_about(self):
        self.assertEqual(detect.guess("밥 먹었어?"), ("ko", True))
        self.assertEqual(detect.guess(""), (None, True))
        self.assertEqual(detect.guess("123 !!"), (None, True))


class Named(unittest.TestCase):
    """What Penalar's reply to "which language?" becomes."""

    def test_codes_become_the_apps_languages(self):
        r = reason.Reasoner.__new__(reason.Reasoner)
        for reply, lang in (("id", "id"), (" ID.\n", "id"), ("fil", "tl"), ("ind", "id"), ("nld", "nl"), ("msa", "ms"), ("nb", "no"), ("zh-Hant", "zh-Hant"),
                            ("xx", None), ("It is Indonesian", None), ("", None)):
            r._chat = lambda *a, reply=reply, **k: reply
            self.assertEqual(r.language("Mager ah"), lang, reply)


class FakePenalar:
    device, model_id, alive = "gpu", "gemma4-e4b", True

    def __init__(self, says):
        self.says, self.asked, self.told = says, [], []

    def language(self, text, wanted=lambda: True):
        self.asked.append(text)
        if isinstance(self.says, Exception):
            raise self.says
        return self.says

    def translate_text(self, text, src, tgt, *a, **k):
        self.told.append(src)
        return f"<{text}>", ""


class AutomaticSource(unittest.TestCase):
    OPEN = "Mager parah, rebahan."  # words too rare for the lists

    def translate(self, says, text, tgt="ko"):
        api = app.Api()
        api._engines.reasoner = rs = FakePenalar(says) if says != "off" else None
        return api.translate(text, "auto", tgt, remember=False), rs

    def test_an_open_guess_is_asked_of_penalar(self):
        got, rs = self.translate("id", self.OPEN)
        self.assertEqual((rs.asked, rs.told), ([self.OPEN], ["id"]))
        self.assertEqual((got["src"], got["guessed"], got["text"]), ("id", "id", f"<{self.OPEN}>"))

    def test_a_sure_guess_is_not(self):
        got, rs = self.translate("fr", "Kok lo baper sih, gue kan cuma bercanda.")
        self.assertEqual((rs.asked, rs.told, got["src"]), ([], ["id"], "id"))

    def test_text_already_in_the_target_language_comes_back_as_it_is(self):
        got, rs = self.translate("id", self.OPEN, tgt="id")
        self.assertEqual((got["text"], got["engine"], rs.told), (self.OPEN, "none", []))

    def test_no_answer_still_translates(self):
        for says in (None, RuntimeError("busy")):
            got, rs = self.translate(says, self.OPEN)
            self.assertEqual((got["text"], len(rs.told)), (f"<{self.OPEN}>", 1))

    def test_a_newer_text_stops_the_question_too(self):
        api, waiting, older = app.Api(), threading.Event(), {}
        api._engines.reasoner = rs = FakePenalar("id")

        def busy(text, wanted):
            waiting.set()
            while wanted():
                time.sleep(0.01)
            raise reason.Superseded
        rs.language = busy
        first = threading.Thread(target=lambda: older.update(api.translate(self.OPEN, "auto", "ko", remember=False)))
        first.start()
        self.assertTrue(waiting.wait(2))
        api.translate("Boleh juga idemu.", "auto", "ko", remember=False)
        first.join(2)
        self.assertEqual((older.get("text"), len(rs.told)), ("<Boleh juga idemu.>", 1))

    def test_without_penalar_nobody_is_asked(self):
        api = app.Api()
        asked = []

        class Nllb:
            device, model_id = "cpu", "nllb-1.3b"

            def translate(self, text, src, tgt, **k):
                asked.append(src)
                return "<" + text + ">"
        api._engines.translator = Nllb()
        self.assertEqual(api.translate("Makanannya enak tapi harganya mahal", "auto", "ko", remember=False)["src"], "id")
        self.assertEqual(asked, ["id"])


if __name__ == "__main__":
    unittest.main()
