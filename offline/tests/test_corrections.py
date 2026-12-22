"""What the user corrected, without a model: kept until they delete it, used as it is for the same text, handed to
Penalar as their wording for similar ones, and written into the record it came from. Every sentence is made up.
Run: python -m unittest discover -s tests"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_home = tempfile.TemporaryDirectory(prefix="senada-test-", ignore_cleanup_errors=True)  # gone again when Python ends
os.environ.setdefault("SENADA_HOME", _home.name)

from senada import app, export, paths, reason  # noqa: E402
from senada.core import LineFix, TranscriptLine  # noqa: E402
from senada.live import LiveSession, interpret  # noqa: E402
from senada.store import Corrections  # noqa: E402


class OwnFolder(unittest.TestCase):
    """Each test starts with no corrections."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="senada-test-", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        patch = mock.patch.dict(os.environ, {"SENADA_HOME": folder.name})
        patch.start()
        self.addCleanup(patch.stop)


class Kept(OwnFolder):
    def test_the_same_text_gets_the_users_words(self):
        c = Corrections()
        c.keep("id", "en", "Boleh juga idemu.", "Not a bad idea.")
        self.assertEqual(c.find(" Boleh juga idemu.\n", "en")["out"], "Not a bad idea.")
        for text, tgt in (("Boleh juga idemu.", "ko"), ("Boleh juga idemu?", "en"), ("", "en")):
            self.assertIsNone(c.find(text, tgt), (text, tgt))

    def test_they_are_there_after_a_restart(self):
        Corrections().keep("id", "en", "Boleh juga idemu.", "Not a bad idea.", meaning="idenya lumayan bagus")
        again = Corrections().items
        self.assertEqual([(f["text"], f["out"], f["meaning"]) for f in again], [("Boleh juga idemu.", "Not a bad idea.", "idenya lumayan bagus")])

    def test_a_second_correction_replaces_the_first(self):
        c = Corrections()
        c.keep("id", "en", "Boleh juga idemu.", "Not a bad idea.")
        c.keep("id", "ko", "Boleh juga idemu.", "네 아이디어 괜찮은데.")
        c.keep("id", "en", "Boleh juga idemu.", "Pretty good idea.")
        self.assertEqual([(f["tgt"], f["out"]) for f in c.items], [("en", "Pretty good idea."), ("ko", "네 아이디어 괜찮은데.")])

    def test_one_row_for_what_was_really_said(self):
        """However it came about. A typed correction of the words Whisper wrote by mistake is about something else."""
        c = Corrections()
        c.keep("id", "en", "Ruang tamu.", "Living room.")
        c.keep("id", "en", "Ruang tiga.", "Room three.")
        c.keep("id", "en", "Ruang tiga.", "Guest room.", said="Ruang tamu.")
        self.assertEqual([(r["text"], r["said"], r["out"]) for r in c.items],
                         [("Ruang tiga.", "Ruang tamu.", "Guest room."), ("Ruang tiga.", "", "Room three.")])

    def test_what_was_heard_and_what_was_said_lead_to_it(self):
        c = Corrections()
        c.keep("ko", "id", "내일 연구실에서 배요.", "Sampai ketemu besok di lab.", said="내일 연구실에서 봬요.", heard="내일 연구 실에서 배요.")
        for text in ("내일 연구실에서 배요.", "내일 연구실에서 봬요.", "내일 연구 실에서 배요."):
            self.assertEqual(c.find(text, "id", heard=True)["said"], "내일 연구실에서 봬요.")

    def test_only_a_heard_text_can_have_been_misheard(self):
        c = Corrections()
        c.keep("id", "en", "Aku mau beli kucing.", "I want to buy a key.", said="Aku mau beli kunci.")
        self.assertEqual(c.find("Aku mau beli kunci.", "en")["out"], "I want to buy a key.")
        self.assertIsNone(c.find("Aku mau beli kucing.", "en"))
        c.keep("id", "en", "Aku mau beli kucing.", "I want to buy a cat.")  # typed: both of them count from now on
        self.assertEqual([f["out"] for f in c.items], ["I want to buy a cat.", "I want to buy a key."])
        c.keep("id", "en", "Aku mau beli kucing.", "I'd like to buy a key.", said="Aku mau beli kunci.")  # misheard once more
        self.assertEqual([f["out"] for f in c.items], ["I'd like to buy a key.", "I want to buy a cat."])

    def test_correcting_it_once_more_does_not_forget_what_it_was_misheard_as(self):
        c = Corrections()
        c.keep("ko", "id", "내일 연구실에서 배요.", "Besok di lab.", said="내일 연구실에서 봬요.")
        c.keep("ko", "id", "내일 연구실에서 봬요.", "Sampai ketemu besok di lab.")
        self.assertEqual(len(c.items), 1)
        self.assertEqual(c.find("내일 연구실에서 배요.", "id", heard=True)["out"], "Sampai ketemu besok di lab.")
        c.keep("ko", "id", "내일 연구실에서 봬요.", "Besok ketemu di lab ya.")
        self.assertEqual(c.find("내일 연구실에서 배요.", "id", heard=True)["out"], "Besok ketemu di lab ya.")
        c.keep("ko", "id", "내일 연구실에서 봐용.", "Sampai besok di lab.", said="내일 연구실에서 봬요.")  # misheard in another way
        self.assertEqual(len(c.items), 1)
        for heard in ("내일 연구실에서 배요.", "내일 연구실에서 봐용."):
            self.assertEqual(c.find(heard, "id", heard=True)["out"], "Sampai besok di lab.")

    def test_a_deleted_one_can_come_back_to_its_place(self):
        c = Corrections()
        with mock.patch("senada.store.time.time", lambda: 1000.0):  # Windows' clock moves every 15 ms only
            for text in ("satu", "dua", "tiga"):
                c.keep("id", "en", text, text.upper())
        gone = c.items[1]
        c.delete(gone["id"])
        self.assertIsNone(c.find("dua", "en"))
        self.assertEqual([f["text"] for f in Corrections().items], ["tiga", "satu"])
        c.restore(json.loads(json.dumps(gone)))  # as the page hands it back
        c.restore(gone)  # pressed twice
        self.assertEqual([f["text"] for f in Corrections().items], ["tiga", "dua", "satu"])

    def test_a_file_that_cannot_be_read_is_put_aside_not_written_over(self):
        os.makedirs(paths.data())
        path = os.path.join(paths.data(), "corrections.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write('[{"text": "Boleh juga')
        Corrections().keep("id", "en", "Halo.", "Hi.")
        with open(path + ".broken", encoding="utf-8") as f:
            self.assertEqual(f.read(), '[{"text": "Boleh juga')
        self.assertEqual(len(Corrections().items), 1)

    def test_a_row_someone_edited_by_hand_breaks_nothing(self):
        os.makedirs(paths.data())
        with open(os.path.join(paths.data(), "corrections.json"), "w", encoding="utf-8") as f:
            json.dump([{"src": "id", "tgt": "en", "text": "Halo.", "out": "Hi."}, {"text": 5}, "junk", {"text": "tanpa terjemahan"}], f)
        c = Corrections()
        self.assertEqual(c.find("Halo.", "en")["out"], "Hi.")
        self.assertEqual(c.similar("Halo semua.", "id", "en"), c.items)
        self.assertEqual(len(c.items), 1)


class Similar(OwnFolder):
    """Which corrections Penalar is told about. It decides itself whether they fit; here it only counts that the
    right ones reach it and that a common word alone doesn't bring one along."""

    def offered(self, corrected: str, text: str, src: str = "id") -> bool:
        c = Corrections()
        c.items = []
        c.keep(src, "en", corrected, "x")
        return bool(c.similar(text, src, "en"))

    def test_the_same_phrase_in_another_sentence(self):
        for corrected, text in (("Boleh juga idemu.", "Boleh juga idemu, nanti gue sampaikan ke atasan."), ("Boleh juga idemu.", "Hmm, boleh juga idenya si Rani."),
                                ("Nanti gue kabarin.", "Soal harganya nanti gue kabarin lagi."), ("Rapat bubar jam 3", "Rapatnya bubar jam berapa?"),
                                ("Pak Kades datang telat", "Pak Kades belum datang juga."), ("Sambelnya nampol", "Gila, sambel di sini nampol banget."),
                                ("Santuy.", "Santuy aja, masih lama kok.")):
            self.assertTrue(self.offered(corrected, text), (corrected, text))

    def test_a_shared_common_word_is_not_enough(self):
        for corrected, text in (("Boleh juga idemu.", "Aku juga mau ikut."), ("Nanti gue kabarin.", "Nanti ketemu di sana ya."), ("Santuy.", "Aku lagi masak."),
                                ("Maaf baru balas, tadi rapatnya molor sampai sore.", "Maaf ya.")):
            self.assertFalse(self.offered(corrected, text), (corrected, text))

    def test_korean_endings_and_languages_without_spaces(self):
        self.assertTrue(self.offered("수고하셨습니다.", "오늘도 수고하셨어요!", "ko"))
        self.assertTrue(self.offered("お疲れ様でした。", "今日もお疲れ様でした。", "ja"))
        self.assertFalse(self.offered("お疲れ様でした。", "今日は雨でした。", "ja"))

    def test_a_letter_and_its_marks_are_one(self):
        self.assertFalse(self.offered("किताब", "कल बात करते हैं", "hi"))
        self.assertTrue(self.offered("किताब कहाँ है?", "मेरी किताब कहाँ है?", "hi"))

    def test_only_for_the_same_two_languages(self):
        c = Corrections()
        c.keep("id", "en", "Boleh juga idemu.", "Not a bad idea.")
        self.assertEqual(c.similar("Boleh juga idemu ya.", "id", "ko"), [])
        self.assertEqual(c.similar("Boleh juga idemu ya.", "ms", "en"), [])

    def test_the_closest_four_and_never_a_whole_page(self):
        c = Corrections()
        c.keep("id", "en", "Boleh juga idemu. " + "Kalimat lain yang panjang sekali. " * 12, "x")
        c.keep("id", "en", "Boleh juga idemu.", "whole")
        for i in range(5):
            c.keep("id", "en", f"Boleh juga usul{i}", f"half {i}")
        self.assertEqual([f["out"] for f in c.similar("Boleh juga idemu, Rani.", "id", "en")], ["whole", "half 4", "half 3", "half 2"])


class Asked(reason.Reasoner):
    """Penalar with its answers written down here: `says` in turn, the last one again and again. `asked`: (question, rules).
    `fits`: what it says when asked whether a corrected phrase means the same in a text; `checked`: those questions."""
    fits = "yes"

    def __init__(self, *says):
        self.says, self.asked, self.checked = list(says), [], []

    def _chat(self, user, system, wanted=lambda: True, **k):
        if system == reason.FITS_SYSTEM:
            if not wanted():
                raise reason.Superseded
            self.checked.append(user)
            return self.fits
        self.asked.append((user, system))
        return self.says.pop(0) if len(self.says) > 1 else self.says[0]


HI = '{"translation": "Hi.", "note": ""}'


class Wording(OwnFolder):
    """A corrected phrase in another text. 19 made-up texts with the real model: the phrase came back in the user's
    words in 17 of 39 answers as a list of corrections, in 35 of 39 next to the slang with the rule beside it."""

    def questions(self, *a, **k):
        plain, told = Asked(HI), Asked(HI)
        for r, corrections in ((plain, None), (told, self.kept)):
            getattr(r, k["way"])(*a, corrections=corrections)
        return plain.asked[0], told.asked[0]

    def setUp(self):
        super().setUp()
        self.kept = Corrections()
        self.kept.keep("id", "en", "Boleh juga\nidemu.", "Not a bad idea.")

    def test_penalar_is_told_the_users_wording_with_the_text_or_the_line(self):
        for way in ("translate_text", "translate_line"):
            (plain, rules), (told, same) = self.questions("Boleh juga idemu, gokil.", "id", "en", way=way)
            self.assertNotIn("wording", plain)
            slang_line = next(row for row in told.splitlines() if row.startswith("Slang: "))
            self.assertTrue(slang_line.startswith('Slang: "Boleh juga idemu." = "Not a bad idea." (the user\'s wording); '), slang_line)
            self.assertIn("; gokil = ", slang_line)  # the dictionary after it
            self.assertIn("how the user wants a phrase put", told)
            self.assertEqual(rules, same)  # the rules stay the same for every text: the server has them read already

    def test_a_text_like_none_of_them_is_asked_as_before(self):
        for way in ("translate_text", "translate_line"):
            (plain, _), (told, _) = self.questions("Besok hujan.", "id", "en", way=way)
            self.assertEqual(plain, told)
            r = Asked(HI)
            getattr(r, way)("Besok hujan.", "id", "en", corrections=self.kept)
            self.assertEqual(r.checked, [])  # and no time goes to a question about it

    def test_only_where_penalar_says_it_means_the_same(self):
        for way in ("translate_text", "translate_line"):
            r = Asked(HI)
            r.fits = " No."
            getattr(r, way)("Boleh juga dong pinjam idemu?", "id", "en", corrections=self.kept)
            self.assertEqual(r.checked, ['Phrase: "Boleh juga idemu." = "Not a bad idea."\nText: "Boleh juga dong pinjam idemu?"'])
            self.assertNotIn("wording", r.asked[0][0])

    def test_typing_on_stops_that_question_too(self):
        with self.assertRaises(reason.Superseded):
            Asked(HI).translate_text("Boleh juga idemu, gokil.", "id", "en", corrections=self.kept, wanted=lambda: False)

    def test_each_piece_of_a_long_text_gets_its_own(self):
        r = Asked(HI)
        r.translate_text("\n".join(["Kalimat ini cukup panjang untuk satu baris penuh."] * 40 + ["Boleh juga idemu."]), "id", "en", corrections=self.kept)
        self.assertEqual(["wording" in q for q, _ in r.asked], [False, True])


class Meant(unittest.TestCase):
    """The user says what they meant, in any language. Their words take the place of the sentence they are about."""

    def test_a_sentence_among_others(self):
        r = Asked(" 2")
        got = r.meant("Makasih ya. Nanti gue kabarin! Salam buat yang lain.", "id", "aku telepon kamu besok")
        self.assertEqual(got, ("Makasih ya. Aku telepon kamu besok! Salam buat yang lain.", "id", "", ""))
        self.assertIn("1. Makasih ya. 2. Nanti gue kabarin! 3. Salam buat yang lain. / New words: aku telepon kamu besok ->", r.asked[0][0])

    def test_a_whole_text_takes_their_language_too(self):
        self.assertEqual(Asked("1").meant("Titip salam, ya.", "id", "가족한테 안부 전해 줘"), ("가족한테 안부 전해 줘.", "ko", 'The writer first put it as: "Titip salam, ya."', ""))
        self.assertEqual(Asked("1").meant("Udah?", "id", "sudah selesai belum?")[0], "Sudah selesai belum?")
        for text in ("Sorry I'm late.\nTraffic was crazy.", "Sorry!"):
            self.assertEqual(Asked("all").meant(text, "en", "maaf telat,\nmacetnya parah")[:2], ("Maaf telat, macetnya parah" + text[-1], "id"))

    def test_words_typed_in_lower_case_start_like_the_sentence_they_replace(self):
        self.assertEqual(Asked("1").meant("Titip salam, ya.", "id", "bilang halo dari aku")[0], "Bilang halo dari aku.")
        self.assertEqual(Asked("2").meant("Oke. nanti gue kabarin", "id", "aku telepon besok")[0], "Oke. aku telepon besok")

    def test_a_remark_goes_along_with_the_text(self):
        for says in ("0", "", "none", "7"):
            text, src, context, remark = Asked(says).meant("Kapan balik?", "id", "balik ke Korea, bukan ke rumah")
            self.assertEqual((text, src, context), ("Kapan balik?", "id", ""))
            self.assertTrue(remark.startswith('The writer\'s meaning, in other words: "balik ke Korea, bukan ke rumah"'), remark)

    def test_numbers_and_lines_are_not_cut_apart(self):
        text = "Harganya Rp1.500.000, ya?\nOke... 내일 봐요。네"
        r = Asked("0")
        r.meant(text, "id", "x")
        self.assertTrue(r.asked[0][0].startswith("1. Harganya Rp1.500.000, ya? 2. Oke... 3. 내일 봐요。 4. 네 / New words: x"), r.asked[0][0])

    def test_a_long_meaning_beside_a_long_text_keeps_what_is_asked(self):
        """translate_text cuts the context after 600 letters."""
        long = "\n".join(["Kalimat ini cukup panjang untuk satu baris penuh."] * 40)
        context = Asked("0", "0").meant(long, "id", "dengan kata lain begini " * 40)[2]
        self.assertTrue(context[:600].endswith("translate the rest of the text as usual."), context[:600])

    def test_a_long_text_is_searched_piece_by_piece(self):
        long = "\n".join(["Kalimat ini cukup panjang untuk satu baris penuh."] * 40 + ["Boleh juga idemu."])
        r = Asked("0", "5")
        self.assertEqual(r.meant(long, "id", "idenya bagus")[0].count("Idenya bagus."), 1)
        self.assertEqual(len(r.asked), 2)


class Penalar(Asked):
    """In place of the running model. `finds`: the sentence it says the user's meaning is about."""
    model_id, device, alive = "gemma4-e4b", "gpu", True

    def __init__(self, *says, finds="1"):
        super().__init__(*says or (HI,))
        self.finds = finds

    def _chat(self, user, system, so_far=None, **k):
        if system == reason.MEANT_SYSTEM:
            return self.finds
        reply = super()._chat(user, system)
        if isinstance(reply, Exception):
            raise reply
        if so_far:
            so_far("Hal")
        return reply

    def language(self, text, wanted=lambda: True):
        return None


class Nllb:
    device, model_id = "cpu", "nllb-1.3b"

    def __init__(self):
        self.asked = []

    def translate(self, text, src, tgt, **k):
        self.asked.append((text, src, tgt))
        return text if src == tgt else f"[{src}>{tgt}] {text}"


class OnThePage(OwnFolder):
    """What the window calls: api.translate, api.correct and the list on the Model page."""

    def setUp(self):
        super().setUp()
        self.api = app.Api()
        self.api._emit = lambda event: self.events.append(event)
        self.events = []
        self.penalar, self.nllb = Penalar(), Nllb()
        self.api._engines.reasoner, self.api._engines.translator = self.penalar, self.nllb

    def fix(self, text="Boleh juga idemu.", src="id", tgt="en", **k):
        return self.api.correct({"text": text, "src": src, "tgt": tgt, "meaning": "", "translation": "", "said": "", **k})


class CorrectedText(OnThePage):
    def test_a_finished_translation_is_kept_without_asking_a_model(self):
        self.assertEqual(self.fix(translation="Not a bad idea.", meaning="yang dulu"), {"text": "Not a bad idea.", "note": ""})
        self.assertEqual((self.penalar.asked, self.nllb.asked), ([], []))
        self.assertEqual([(f["text"], f["out"]) for f in self.api.corrections()], [("Boleh juga idemu.", "Not a bad idea.")])
        self.assertEqual(self.api.init()["corrections"], self.api.corrections())

    def test_the_same_text_then_comes_back_in_the_users_words_at_once(self):
        self.fix(translation="Not a bad idea.")
        self.api._engines.reasoner = self.api._engines.translator = None  # it needs neither
        for src, deep in (("id", False), ("auto", True)):
            got = self.api.translate("Boleh juga idemu.\n", src, "en", True, deep)
            self.assertEqual((got["text"], got["src"], got["note"]), ("Not a bad idea.", "id", ""))
        self.assertEqual(got["guessed"], "id")
        self.assertEqual(self.api.history_items()[0]["out"], "Not a bad idea.")

    def test_a_meaning_translates_it_again(self):
        self.penalar.says = ['{"translation": "That idea is not bad.", "note": "praise"}']
        self.penalar.finds = "2"
        got = self.fix(text="Halo. Boleh juga idemu.", meaning="idenya lumayan bagus", ask=7)
        self.assertEqual(got, {"text": "That idea is not bad.", "note": "praise"})
        self.assertTrue(self.penalar.asked[0][0].endswith("Halo. Idenya lumayan bagus."), self.penalar.asked[0][0])
        self.assertNotIn("Boleh juga", self.penalar.asked[0][0])
        self.assertEqual(self.events, [{"type": "words", "ask": 7, "text": "Hal"}])
        kept = self.api.corrections()[0]
        self.assertEqual((kept["text"], kept["meaning"], kept["out"]), ("Halo. Boleh juga idemu.", "idenya lumayan bagus", "That idea is not bad."))

    def test_a_remark_is_told_with_the_text_and_never_translated_as_one(self):
        self.penalar.finds = "0"
        short, full = "Kapan balik?", "Kalimat ini cukup panjang ya. " * 58  # with the remark it is longer than one question takes
        several = "\n".join(["Kalimat ini cukup panjang untuk satu baris penuh."] * 60)
        for text, questions in ((short, 1), (full, 1), (several, 2)):
            self.penalar.asked.clear()
            self.fix(text=text, meaning="memuji")
            self.assertEqual(len(self.penalar.asked), questions)
            for asked, _ in self.penalar.asked:
                before, to_translate = asked.split("Translate from Indonesian into English:\n")
                self.assertTrue(to_translate.startswith(("Kapan balik?", "Kalimat ini")), to_translate[:80])
                self.assertIn('in other words: "memuji"', before if questions > 1 else to_translate)

    def test_a_typed_text_is_not_a_misheard_one(self):
        self.api.translate("Aku mau beli kucing.", "id", "en")
        self.fix("Aku mau beli kucing.", said="Aku mau beli kunci.", translation="I want to buy a key.")
        self.assertEqual(self.api.history_items()[0]["out"], "Hi.")
        self.assertEqual(self.api.translate("Aku mau beli kucing.", "id", "en")["text"], "Hi.")
        self.assertEqual(self.api.translate("Aku mau beli kunci.", "id", "en")["text"], "I want to buy a key.")

    def test_a_meaning_in_the_target_language_is_still_translated_from_the_texts(self):
        self.fix(meaning="your idea is not that bad")
        self.assertIn("Translate from Indonesian into English", self.penalar.asked[0][0])
        self.assertIn('Context: The writer first put it as: "Boleh juga idemu."', self.penalar.asked[0][0])

    def test_words_show_for_a_typed_text_too(self):
        self.api.translate("Halo.", "id", "en", True, False, 3)
        self.assertEqual(self.events, [{"type": "words", "ask": 3, "text": "Hal"}])

    def test_a_similar_text_is_translated_with_the_users_wording(self):
        self.fix(translation="Not a bad idea.")
        self.api.translate("Boleh juga idemu, nanti gue sampaikan.", "id", "en")
        self.assertIn('= "Not a bad idea." (the user\'s wording)', self.penalar.asked[0][0])

    def test_correcting_it_once_more_does_not_bring_the_first_try_along(self):
        self.penalar.finds = "0"  # only a remark: the text itself is asked again
        self.penalar.says = ['{"translation": "Your idea is also allowed.", "note": ""}', HI]
        self.fix(text="Halo. Boleh juga idemu.", translation="Hi. Your idea is OK.")
        self.fix(translation="Not a bad idea.")
        self.fix(text="Halo. Boleh juga idemu.", meaning="memuji")
        asked = self.penalar.asked[0][0]
        self.assertNotIn("Your idea is OK", asked)
        self.assertIn('"Boleh juga idemu." = "Not a bad idea." (the user\'s wording)', asked)  # the other one stays

    def test_typing_on_does_not_stop_a_correction(self):
        waiting, go, got = threading.Event(), threading.Event(), {}

        def slow(user, system, wanted=lambda: True, **k):
            if "idemu" not in user:
                return HI
            if system == reason.MEANT_SYSTEM:
                return "1"
            waiting.set()
            go.wait(5)
            if not wanted():
                raise reason.Superseded
            return '{"translation": "Not bad.", "note": ""}'
        self.penalar._chat = slow
        fixing = threading.Thread(target=lambda: got.update(self.fix(meaning="idenya lumayan bagus")))
        fixing.start()
        self.assertTrue(waiting.wait(5))
        self.api.translate("Besok hujan.", "id", "en")
        go.set()
        fixing.join(5)
        self.assertEqual((got, self.api.corrections()[0]["out"]), ({"text": "Not bad.", "note": ""}, "Not bad."))

    def test_the_later_of_two_counts_however_long_the_first_takes(self):
        waiting, go, real = threading.Event(), threading.Event(), self.penalar._chat
        self.penalar._chat = lambda *a, **k: waiting.set() or go.wait(5) and real(*a, **k)
        first = threading.Thread(target=self.fix, kwargs={"meaning": "idenya lumayan bagus"})
        second = threading.Thread(target=self.fix, kwargs={"translation": "Not a bad idea."})
        first.start()
        self.assertTrue(waiting.wait(5))
        second.start()
        second.join(0.2)
        go.set()
        first.join(5)
        second.join(5)
        self.assertEqual([c["out"] for c in self.api.corrections()], ["Not a bad idea."])

    def test_recent_translations_show_the_corrected_one(self):
        self.api.translate("Boleh juga idemu. ", "id", "en")
        self.api.translate("Besok hujan.", "id", "en")
        self.fix(translation="Not a bad idea.")
        self.assertEqual([h["out"] for h in self.api.history_items()], ["Hi.", "Not a bad idea."])
        self.assertEqual([h["out"] for h in app.History().items], ["Hi.", "Not a bad idea."])

    def test_deleted_it_is_the_models_turn_again_and_restored_it_is_not(self):
        self.fix(translation="Not a bad idea.")
        kept = self.api.corrections()[0]
        self.api.delete_correction(kept["id"])
        self.assertEqual(self.api.translate("Boleh juga idemu.", "id", "en")["text"], "Hi.")
        self.api.restore_correction(kept)
        self.assertEqual(self.api.translate("Boleh juga idemu.", "id", "en")["text"], "Not a bad idea.")

    def test_clearing_the_history_leaves_them_alone(self):
        self.fix(translation="Not a bad idea.")
        self.api.clear_history()
        self.assertEqual(len(self.api.corrections()), 1)

    def test_a_penalar_that_fails_keeps_nothing(self):
        # NLLB would only have the meaning to go on: of three sentences, two would be gone.
        for wrong in (TimeoutError("slow"), "no json"):
            self.penalar.says = [wrong]
            self.assertIn("error", self.fix(meaning="idenya lumayan bagus"))
        self.assertEqual((self.api.corrections(), self.nllb.asked), ([], []))


class CorrectedWithoutPenalar(OnThePage):
    def setUp(self):
        super().setUp()
        self.api._engines.reasoner = None

    def test_nllb_translates_the_meaning_itself(self):
        self.assertEqual(self.fix(meaning="idenya lumayan bagus")["text"], "[id>en] idenya lumayan bagus")
        self.assertEqual(self.fix(meaning="your idea is not that bad")["text"], "your idea is not that bad")

    def test_a_meaning_for_one_of_several_sentences_does_not_replace_them_all(self):
        text, wrong = "Besok aku ke kantor. Kuncinya di bank.", {"error": "Tanpa Penalar, maksud hanya bisa untuk satu kalimat. Tulis terjemahannya."}
        self.assertEqual(self.fix(text, meaning="kuncinya di tepi sungai"), wrong)
        self.api._engines.reasoner = self.penalar
        self.assertEqual(self.fix(text, tgt="min", meaning="kuncinya di tepi sungai"), wrong)  # a language it doesn't know
        self.assertEqual((self.api.corrections(), self.nllb.asked), ([], []))

    def test_a_meaning_in_a_language_nobody_can_tell_is_the_apps(self):
        with mock.patch("senada.detect.guess", return_value=("ms", False)):
            self.assertEqual(self.fix(tgt="ko", meaning="mager")["text"], "[id>ko] mager")
            self.assertEqual(self.fix("밥 먹었어?", "ko", "id", meaning="ok")["text"], "[ko>id] ok")

    def test_a_language_penalar_does_not_know_goes_the_same_way(self):
        self.api._engines.reasoner = self.penalar
        self.assertEqual(self.fix(tgt="min", meaning="idenya lumayan bagus")["text"], "[id>min] idenya lumayan bagus")
        self.assertEqual(self.penalar.asked, [])


class OnARecord(OnThePage):
    """With a record of three lines: the second one was misheard, the third is in the language it is shown in."""

    def setUp(self):
        super().setUp()
        self.sid = self.api._records.begin().id
        for i, (src, dst, lang, fixes) in enumerate([("안녕하세요.", "Halo.", "ko", None), ("내일 연구실에서 배요.", "Besok sakit perut di lab.", "ko", None),
                                                    ("Koefisien naik.", None, "id", None)], 1):
            self.api._records.append(self.sid, TranscriptLine(id=f"h1-{i}", t=i, src=src, dst=dst, srcLang=lang, dstLang="id", fixes=fixes))
        self.api._records.flush()  # as it is on disk 1.5 s after the last line

    def fix(self, line, text, src="ko", **k):
        return super().fix(text, src, "id", sid=self.sid, line=line, **k)

    def shown(self, api=None):
        return [(l["src"], l["dst"], l["corrected"], l["meaning"]) for l in (api or self.api).session(self.sid)["lines"]]


class CorrectedLine(OnARecord):
    """`said` where Senada misheard, `meaning` or `translation` as on the Text page."""

    def test_misheard_words_are_translated_again_from_what_was_said(self):
        self.penalar.says = ['{"translation": "Sampai ketemu besok di lab.", "note": ""}']
        self.assertEqual(self.fix("h1-2", "내일 연구실에서 배요.", said="내일 연구실에서 봬요.")["text"], "Sampai ketemu besok di lab.")
        asked, _ = self.penalar.asked[0]
        self.assertIn("내일 연구실에서 봬요.", asked)
        self.assertNotIn("배요", asked)
        self.assertIn("Said just before: 안녕하세요.", asked)
        self.assertEqual(self.events, [{"type": "line-words", "sid": self.sid, "id": "h1-2", "text": "Hal"}])
        self.assertEqual(self.shown()[1], ("내일 연구실에서 봬요.", "Sampai ketemu besok di lab.", True, ""))

    def test_the_record_has_it_after_a_restart_with_what_was_heard(self):
        self.fix("h1-2", "내일 연구실에서 배요.", said="내일 연구실에서 봬요.", translation="Sampai ketemu besok.")
        again = app.Api()  # at once: records are otherwise written 1.5 s later, and the window may be closed by then
        self.assertEqual(self.shown(again)[1], ("내일 연구실에서 봬요.", "Sampai ketemu besok.", True, ""))
        self.assertEqual(again._records.lines(self.sid)[1].src, "내일 연구실에서 배요.")

    def test_a_second_one_goes_on_from_what_the_first_leaves(self):
        """The record was opened again, with the old words in it, while the first was still being translated."""
        for fails in (False, True):
            with self.subTest(first_fails=fails):
                self.setUp()
                waiting, go, real = threading.Event(), threading.Event(), self.penalar._chat

                def slow(*a, **k):
                    waiting.set()
                    go.wait(5)
                    if fails:
                        raise TimeoutError("no answer")
                    return real(*a, **k)
                self.penalar._chat = slow
                if fails:
                    self.api._engines.translator = None
                first = threading.Thread(target=self.fix, args=("h1-2", "내일 연구실에서 배요."), kwargs={"said": "내일 연구실에서 봐요."})
                second = threading.Thread(target=self.fix, args=("h1-2", "내일 연구실에서 배요."),
                                          kwargs={"said": "내일 연구실에서 봬요.", "translation": "Sampai ketemu besok."})
                first.start()
                self.assertTrue(waiting.wait(5))
                second.start()
                second.join(0.2)
                go.set()
                first.join(5)
                second.join(5)
                self.assertEqual(self.shown(app.Api())[1], ("내일 연구실에서 봬요.", "Sampai ketemu besok.", True, ""))
                self.assertEqual([(c["said"], c["out"], c["heard"]) for c in self.api.corrections()],
                                 [("내일 연구실에서 봬요.", "Sampai ketemu besok.", "" if fails else "내일 연구실에서 배요.")])

    def test_putting_the_heard_words_back_translates_them_again(self):
        self.fix("h1-2", "내일 연구실에서 배요.", said="내일 연구실에서 배워요.", translation="Besok belajar di lab.")
        self.penalar.says = ['{"translation": "Besok sakit perut.", "note": ""}']
        self.fix("h1-2", "내일 연구실에서 배워요.", said="내일 연구실에서 배요.")
        self.assertEqual(self.shown()[1], ("내일 연구실에서 배요.", "Besok sakit perut.", True, ""))

    def test_the_list_of_records_shows_what_was_really_said(self):
        sid = self.api._records.begin(datetime(2026, 1, 2, tzinfo=timezone.utc)).id
        self.api._records.append(sid, TranscriptLine(id="h1-1", t=0, src="Ruang tiga.", srcLang="id", dstLang="id"))
        self.api.correct({"text": "Ruang tiga.", "src": "id", "tgt": "id", "said": "Ruang tamu.", "sid": sid, "line": "h1-1"})
        self.assertEqual([s["preview"] for s in self.api.sessions() if s["id"] == sid], ["Ruang tamu."])

    def test_what_was_said_may_have_been_corrected_before(self):
        self.api.correct({"text": "내일 연구실에서 봬요.", "src": "ko", "tgt": "id", "translation": "Sampai ketemu besok di lab."})
        got = self.fix("h1-2", "내일 연구실에서 배요.", said="내일 연구실에서 봬요.")
        self.assertEqual((got["text"], self.penalar.asked), ("Sampai ketemu besok di lab.", []))

    def test_a_translation_or_a_meaning_leaves_the_heard_words_alone(self):
        self.fix("h1-1", "안녕하세요.", translation="Selamat pagi.")
        self.assertEqual(self.shown()[0], ("안녕하세요.", "Selamat pagi.", True, ""))
        self.penalar.says = ['{"translation": "Permisi.", "note": ""}']
        self.fix("h1-1", "안녕하세요.", meaning="permisi, mau lewat")
        self.assertEqual(self.shown()[0], ("안녕하세요.", "Permisi.", True, "permisi, mau lewat"))

    def test_a_line_in_the_target_language_only_changes_its_words(self):
        got = self.fix("h1-3", "Koefisien naik.", src="id", said="Koefisiennya naik.")
        self.assertEqual((got, self.penalar.asked, self.nllb.asked), ({"text": "Koefisiennya naik.", "note": ""}, [], []))
        self.assertEqual(self.shown()[2], ("Koefisiennya naik.", None, True, ""))
        # Typed, the same words are what the user typed: nothing was misheard.
        self.assertEqual(self.api.translate("Koefisien naik.", "id", "id")["text"], "Koefisien naik.")

    def test_the_words_whisper_heard_lead_to_it_as_well(self):
        # Penalar had already fixed a word, so the page showed (and sent) something else than Whisper heard.
        self.api._records.append(self.sid, TranscriptLine(id="h1-4", t=4, src="Coevisien 상승.", dst="x", srcLang="ko", dstLang="id",
                                                          fixes=[LineFix("Coevisien", "Koefisien")]))
        self.fix("h1-4", "Koefisien 상승.", said="Koefisien 하락.", translation="Koefisiennya turun.")
        self.assertEqual(self.api._corrections.find("Coevisien 상승.", "id", heard=True)["out"], "Koefisiennya turun.")
        self.assertEqual(self.shown()[3][:2], ("Koefisien 하락.", "Koefisiennya turun."))

    def test_correcting_twice_replaces_what_was_said(self):
        self.fix("h1-2", "내일 연구실에서 배요.", said="내일 연구실에서 봐요.", translation="Besok di lab.")
        self.fix("h1-2", "내일 연구실에서 봐요.", said="내일 연구실에서 봬요.", translation="Besok di lab ya.")
        self.assertEqual(self.shown()[1], ("내일 연구실에서 봬요.", "Besok di lab ya.", True, ""))

    def test_a_deleted_correction_takes_its_mark_along_but_not_the_words(self):
        self.fix("h1-1", "안녕하세요.", translation="Selamat pagi.")
        self.api.delete_correction(self.api.corrections()[0]["id"])
        self.assertEqual(self.shown()[0], ("안녕하세요.", "Selamat pagi.", False, ""))

    def test_an_error_changes_nothing(self):
        self.penalar.says = [TimeoutError("slow")]
        self.api._engines.translator = None
        self.assertIn("error", self.fix("h1-2", "내일 연구실에서 배요.", said="내일 연구실에서 봬요."))
        for api in (self.api, app.Api()):  # on the page, and in the record on disk
            self.assertEqual(self.shown(api)[1], ("내일 연구실에서 배요.", "Besok sakit perut di lab.", False, ""))


class ClosingTheWindow(OnARecord):
    """Its own thread may not wait for one that has something to finish: that one tells the page about it, and the page
    only hears it through this thread. Closed while someone was speaking, Senada stood still for good."""

    def setUp(self):
        super().setUp()
        self.window = mock.Mock()
        self.api._windows = {"main": self.window}
        self.penalar.close = lambda: self.events.append("Penalar off")

    def close(self):
        """What the window's own thread does. Returns whether the window goes now, and never takes long."""
        t = time.monotonic()
        now = self.api._closing() is not False
        self.assertLess(time.monotonic() - t, 0.5)
        return now

    def gone(self):
        for _ in range(200):
            if self.window.destroy.called:
                return True
            time.sleep(0.02)

    def test_at_once_with_nothing_to_finish(self):
        self.assertTrue(self.close())
        self.assertEqual((self.events, self.window.hide.called), (["Penalar off"], False))

    def test_what_was_heard_a_moment_ago_is_on_the_disk(self):
        self.api._records.append(self.sid, TranscriptLine(id="h1-4", t=9, src="수고하셨습니다.", dst="Terima kasih.", srcLang="ko", dstLang="id"))
        self.close()
        self.assertEqual(self.shown(app.Api())[-1][:2], ("수고하셨습니다.", "Terima kasih."))

    def test_a_correction_still_being_translated_gets_to_the_disk(self):
        waiting, real = threading.Event(), self.penalar._chat
        self.penalar._chat = lambda *a, **k: waiting.set() or time.sleep(0.6) or real(*a, **k)
        threading.Thread(target=self.fix, args=("h1-2", "내일 연구실에서 배요."), daemon=True,
                         kwargs={"said": "내일 연구실에서 봬요.", "meaning": "sampai besok"}).start()
        self.assertTrue(waiting.wait(5))
        self.assertFalse(self.close())
        self.assertTrue(self.gone())
        self.assertEqual(self.shown(app.Api())[1], ("내일 연구실에서 봬요.", "Hi.", True, "sampai besok"))
        self.assertTrue(self.window.hide.called and "Penalar off" not in self.events)
        self.assertTrue(self.close())
        self.assertIn("Penalar off", self.events)

    def test_so_do_the_last_lines_heard(self):
        spoken = threading.Event()
        self.api._live = mock.Mock(sid=self.sid, lines=2, stop=lambda: spoken.wait(5))
        self.assertFalse(self.close())
        time.sleep(0.1)
        self.assertEqual((self.window.hide.called, self.window.destroy.called), (True, False))
        spoken.set()
        self.assertTrue(self.gone())
        self.assertTrue(self.close())

    def test_also_when_it_closes_right_after_stop(self):
        spoken, stopping = threading.Event(), threading.Event()
        self.api._live = mock.Mock(sid=self.sid, lines=2, stop=lambda: stopping.set() or spoken.wait(5))
        threading.Thread(target=self.api.stop_live, daemon=True).start()  # the button
        self.assertTrue(stopping.wait(5))
        self.assertFalse(self.close())
        time.sleep(0.1)
        self.assertFalse(self.window.destroy.called or "Penalar off" in self.events)
        spoken.set()
        self.assertTrue(self.gone())

    def test_what_never_ends_does_not_keep_it_there_for_good(self):
        self.api._unfinished.append("a line nobody finishes")
        with mock.patch.object(app, "FINISHING", 0.2):
            self.assertFalse(self.close())
            self.assertTrue(self.gone())

    def test_a_session_that_cannot_be_stopped_does_not_keep_it_open(self):
        self.api._live = mock.Mock(stop=mock.Mock(side_effect=OSError("no such device")))
        self.assertFalse(self.close())
        self.assertTrue(self.gone())


class OpenedAgain(unittest.TestCase):
    """One Senada at a time, also while the one just closed is still saving, unseen."""

    def setUp(self):
        self.name = f"Local\\SenadaTest{os.getpid()}"  # not the one a Senada in use holds
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        first = ctypes.c_void_p(kernel32.CreateMutexW(None, False, self.name))
        self.ends = lambda: kernel32.CloseHandle(first)

    def again(self, on_screen):
        t = time.monotonic()
        with mock.patch.object(app, "_on_screen", lambda: on_screen):
            return app._first_instance(self.name), time.monotonic() - t

    def test_it_opens_once_the_one_before_it_has_saved(self):
        threading.Timer(0.5, self.ends).start()
        opens, waited = self.again(on_screen=False)
        self.assertTrue(opens and 0.4 < waited < 2, (opens, waited))

    def test_one_that_can_be_seen_is_not_waited_for(self):
        opens, waited = self.again(on_screen=True)
        self.assertTrue(not opens and waited < 0.3, (opens, waited))
        self.ends()


class Files(OwnFolder):
    def test_an_empty_row_in_a_correction_does_not_cut_a_subtitle_in_two(self):
        lines = [TranscriptLine(id=str(t), t=t, src="x", dst=dst, srcLang="ko", dstLang="id") for t, dst in ((0, "Halo.\n \nApa kabar?"), (5, "Baik."))]
        cues = export.as_srt(lines).strip().split("\n\n")
        self.assertEqual([c.split("\n")[2:] for c in cues], [["Halo.", "Apa kabar?"], ["Baik."]])

    def test_two_threads_never_write_a_record_at_the_same_moment(self):
        records, busy, most, real = app.Api()._records, [], [], os.replace
        sid = records.begin().id
        records.append(sid, TranscriptLine(id="1", t=0, src="a", srcLang="id", dstLang="id"))

        def slow(*paths):
            busy.append(1)
            most.append(len(busy))
            time.sleep(0.05)
            real(*paths)
            busy.pop()

        def save():
            records._mark_dirty(sid)
            records.flush()
        with mock.patch("os.replace", slow):
            threads = [threading.Thread(target=save) for _ in range(3)]
            for th in threads:
                th.start()
            for th in threads:
                th.join(5)
        self.assertEqual(max(most), 1)


class Heard(OwnFolder):
    """Lines as they are heard, in a session or a file."""

    def setUp(self):
        super().setUp()
        self.kept, self.recent = Corrections(), []

    def heard(self, text, r, src="ko", tgt="id", fixes=None):
        line = TranscriptLine(id="h1-1", t=0.0, src=text, srcLang=src, dstLang=tgt, fixes=fixes)
        interpret(line, r, Nllb(), self.recent, ("", ""), corrections=self.kept)
        return line

    def test_the_same_line_again_needs_no_model(self):
        self.kept.keep("ko", "id", "내일 연구실에서 배요.", "Sampai ketemu besok di lab.", said="내일 연구실에서 봬요.")
        for r in (Penalar(), None):  # None: sentences are piling up behind Penalar
            line = self.heard("내일 연구실에서 배요.", r)
            self.assertEqual((line.shown, line.src, line.dst), ("내일 연구실에서 봬요.", "내일 연구실에서 배요.", "Sampai ketemu besok di lab."))
            self.assertEqual(self.kept.mark(line), {"corrected": True, "meaning": ""})
            self.assertEqual(self.recent[-1], (line.shown, line.dst))
            self.assertEqual(getattr(r, "asked", []), [])

    def test_nor_does_one_in_the_language_it_is_shown_in(self):
        self.kept.keep("id", "id", "Koevisien naik.", "Koefisien naik.", said="Koefisien naik.")
        r = Penalar()
        line = self.heard("Koevisien naik.", r, src="id")
        self.assertEqual((line.shown, line.dst, r.asked), ("Koefisien naik.", None, []))
        self.assertTrue(self.kept.mark(line)["corrected"])

    def test_a_similar_line_is_translated_with_the_users_wording(self):
        self.kept.keep("ko", "id", "수고하셨습니다.", "Makasih ya buat hari ini.")
        r = Penalar('{"translation": "Makasih ya buat hari ini semuanya.", "note": "", "fixes": []}')
        line = self.heard("다들 수고하셨습니다.", r)
        self.assertIn('= "Makasih ya buat hari ini." (the user\'s wording)', r.asked[0][0])
        self.assertEqual(self.kept.mark(line), {"corrected": False, "meaning": ""})


class Session(OnThePage):
    """A running session, from the heard words on: only the microphone and Whisper are missing."""

    def setUp(self):
        super().setUp()
        self.live = LiveSession(None, self.nllb, self.api._records, "system", "ko", "id", self.events.append, reasoner=self.penalar,
                                corrections=self.api._corrections)
        self.live.sid = self.api._records.begin().id
        self.api._live = self.live
        self.heard = 0

    def hear(self, text, src="ko"):
        """One sentence, up to the finished line. Its events, without their kind."""
        self.heard += 1
        self.events.clear()
        self.live.src = src
        self.live.recognizer = mock.Mock(hear=lambda *a, **k: mock.Mock(text=text, lang=src, probability=1.0, confidence=1.0))
        self.live._hear(mock.Mock(index=self.heard, start=float(self.heard), samples=[]))
        self.live._complete(*self.live._finish.get(timeout=2))
        return self.events

    def test_the_words_of_a_line_show_while_they_are_written(self):
        first, words, last = self.hear("안녕하세요.")
        self.assertEqual(words, {"type": "line-words", "sid": self.live.sid, "id": "h1-1", "text": "Hal"})
        self.assertEqual((first["translating"], first["final"], last["dst"], last["corrected"]), (True, False, "Hi.", False))
        self.assertNotIn("final", last)

    def test_a_line_in_the_target_language_is_only_final_once_it_is_in_the_record(self):
        first, last = self.hear("Koefisien naik.", src="id")
        self.assertEqual((first["translating"], first["final"], "final" in last), (False, False, False))
        self.assertEqual(self.api._records.line(self.live.sid, last["id"]).src, "Koefisien naik.")

    def test_a_correction_counts_for_the_lines_after_it(self):
        self.hear("내일 연구실에서 배요.")
        self.api.correct({"sid": self.live.sid, "line": "h1-1", "text": "내일 연구실에서 배요.", "src": "ko", "tgt": "id", "said": "내일 연구실에서 봬요.",
                          "translation": "Sampai ketemu besok di lab."})
        self.penalar.asked.clear()
        self.hear("시간은 아직 몰라요.")
        self.assertIn("- 내일 연구실에서 봬요.  =>  Sampai ketemu besok di lab.", self.penalar.asked[0][0])
        self.assertNotIn("배요", self.penalar.asked[0][0])
        last = self.hear("내일 연구실에서 배요.")[-1]
        self.assertEqual((last["src"], last["dst"], last["corrected"]), ("내일 연구실에서 봬요.", "Sampai ketemu besok di lab.", True))


if __name__ == "__main__":
    unittest.main()
