"""Keeping Senada quick on a 6 GB graphics card, without a model: who has the card while nobody listens and
while someone does, where Penalar's layers go, dropping a text nobody waits for any more, and waiting for an
engine that is still loading. Run: python -m unittest discover -s tests"""
from __future__ import annotations

import http.server
import io
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_home = tempfile.TemporaryDirectory(prefix="senada-test-", ignore_cleanup_errors=True)  # gone again when Python ends
os.environ.setdefault("SENADA_HOME", _home.name)

from senada import app, asr, catalog, reason  # noqa: E402

RTX = "Available devices:\n  Vulkan0: NVIDIA GeForce RTX 4050 Laptop GPU (5920 MiB, 5143 MiB free)\n"
RADEON = "Available devices:\n  Vulkan0: AMD Radeon RX 7600 (8176 MiB, 7900 MiB free)\n"


def until(true, limit: float = 5.0) -> bool:
    end = time.monotonic() + limit
    while not true() and time.monotonic() < end:
        time.sleep(0.01)
    return bool(true())


class Placement(unittest.TestCase):
    """llama.cpp counts what other programs hold as free, so the difference goes into the margin it keeps."""

    def test_other_programs_memory_is_kept_out(self):
        self.assertEqual(reason.placement(RTX, 2992), ["-fitt", str(5143 - 2992 + reason.KEEP_FREE)])

    def test_an_empty_card_never_asks_for_less_than_nothing(self):
        self.assertEqual(reason.placement(RTX, 5921), ["-fitt", "0"])

    def test_a_card_whose_free_memory_is_unknown_takes_the_whole_model(self):
        self.assertEqual(reason.placement(RADEON, None), ["-ngl", "99"])
        self.assertEqual(reason.placement(RTX, None), ["-ngl", "99"])
        self.assertEqual(reason.placement(RADEON, 4000), ["-ngl", "99"])  # 4000 is another card's

    def test_no_card_is_the_processor(self):
        self.assertEqual(reason.placement("", None)[:2], ["-ngl", "0"])


class FreeMemory(unittest.TestCase):
    def said(self, out):
        run = mock.Mock(side_effect=out) if isinstance(out, Exception) else mock.Mock(return_value=mock.Mock(stdout=out))
        with mock.patch.object(subprocess, "run", run):
            return catalog.gpu_free_mb()

    def test_one_card(self):
        self.assertEqual(self.said("4776\n"), 4776)

    def test_no_card_two_cards_or_no_answer(self):
        self.assertIsNone(self.said("4776\n8000\n"))  # which one Penalar gets isn't known
        self.assertIsNone(self.said("[N/A]\n"))
        self.assertIsNone(self.said(FileNotFoundError("nvidia-smi")))
        self.assertIsNone(self.said(subprocess.TimeoutExpired("nvidia-smi", 10)))


class Companion(unittest.TestCase):
    """The small model that guesses Penalar's next words. It came later than Penalar itself, so an install
    without it must stay whole and work as before."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="senada-models-")
        self.addCleanup(folder.cleanup)
        self.models = folder.name
        patch = mock.patch.dict(os.environ, {"SENADA_MODELS": self.models})
        patch.start()
        self.addCleanup(patch.stop)

    def put(self, folder, *names):
        os.makedirs(os.path.join(self.models, folder), exist_ok=True)
        for n in names:
            open(os.path.join(self.models, folder, n), "w").close()

    def test_used_when_it_is_there(self):
        m = catalog.BY_ID["gemma4-e4b"]
        self.assertEqual(reason.companion("gemma4-e4b"), [])
        self.put("llama-vulkan", ".complete", "llama-server.exe")
        self.put("gemma4-e4b", ".complete", *m.files)
        self.assertTrue(catalog.installed("gemma4-e4b"))
        self.put("gemma4-e4b", *m.extra)
        args = reason.companion("gemma4-e4b")
        self.assertEqual(args[args.index("-md") + 1], os.path.join(self.models, "gemma4-e4b", "mtp-gemma-4-E4B-it.gguf"))
        self.assertEqual(args[args.index("--spec-type") + 1], "draft-mtp")

    def test_downloaded_with_the_model_and_not_missed_when_the_publisher_drops_it(self):
        m = catalog.BY_ID["gemma4-e4b"]
        self.put("llama-vulkan", ".complete", "llama-server.exe")
        for listed, got in ((m.files + m.extra, set(m.files + m.extra)), (m.files, set(m.files))):
            fetched = []

            def fetch(req, timeout=0):
                fetched.append(req.full_url.rsplit("/", 1)[1])
                return io.BytesIO(b"x")
            with mock.patch.object(catalog, "_listing", lambda repo: {f: {"size": 1} for f in listed}), \
                    mock.patch.object(catalog.urllib.request, "urlopen", fetch):
                for f in os.listdir(os.path.join(self.models, "gemma4-e4b")) if os.path.isdir(os.path.join(self.models, "gemma4-e4b")) else []:
                    os.remove(os.path.join(self.models, "gemma4-e4b", f))
                catalog.download("gemma4-e4b")
            self.assertEqual(set(fetched), got)
            self.assertTrue(catalog.installed("gemma4-e4b"))


class SlowServer:
    """llama-server's side of a request, as it does it: the headers at once, the first word after `delay` seconds,
    the rest letter by letter with `pace` seconds in between, and the connection stays open. It stops when the
    caller hangs up. `thinks`: the words Gemma would spend thinking first; what is left of max_tokens is for the
    answer."""

    def __init__(self, delay: float = 0.0, status: int = 200, thinks: int = 0, pace: float = 0.0, says: str = "Hi."):
        self.hung_up = threading.Event()
        me = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def left(self, seconds):
                end = time.monotonic() + seconds
                while time.monotonic() < end:
                    if select.select([self.connection], [], [], 0.005)[0] and not self.connection.recv(1, socket.MSG_PEEK):
                        me.hung_up.set()
                        return True
                return False

            def chunk(self, data):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))

            def do_POST(self):
                asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if status != 200:
                    body = b'{"error": {"message": "no"}}'
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                allowed = asked.get("thinking_budget_tokens", -1)
                spent = thinks if allowed < 0 else min(thinks, allowed)
                answer = json.dumps({"translation": says, "note": ""}) if spent < asked["max_tokens"] else ""
                if asked["response_format"]["type"] == "text":
                    answer = "id"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                if self.left(delay):
                    return
                for delta in [{"role": "assistant", "content": None}, *({"content": c} for c in answer)]:
                    self.chunk(b"data: " + json.dumps({"choices": [{"delta": delta}]}).encode() + b"\n\n")
                    if pace and self.left(pace):
                        return
                self.chunk(b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\n')
                self.chunk(b"data: [DONE]\n\n")
                self.chunk(b"")

            def log_message(self, *a):
                pass
        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def penalar(self) -> reason.Reasoner:
        r = reason.Reasoner.__new__(reason.Reasoner)
        r.port, r._key = self.http.server_address[1], "key"
        return r


class HangingUp(unittest.TestCase):
    def serve(self, **k):
        s = SlowServer(**k)
        self.addCleanup(s.http.server_close)
        self.addCleanup(s.http.shutdown)
        return s

    def test_an_answer_comes_back(self):
        self.assertEqual(self.serve(delay=0.1).penalar().translate_text("Halo.", "id", "en"), ("Hi.", ""))

    def test_an_answer_that_is_there_at_once_is_not_waited_for(self):
        # The server keeps the connection open afterwards: waiting for it to say more would take 90 s.
        penalar, t0 = self.serve().penalar(), time.monotonic()
        for _ in range(20):
            self.assertEqual(penalar.translate_text("Halo.", "id", "en"), ("Hi.", ""))
        self.assertLess(time.monotonic() - t0, 3)

    def test_the_words_show_while_they_are_written(self):
        seen = []
        got = self.serve(pace=0.02, says="Not a bad idea.").penalar().translate_text(
            "Boleh juga idemu.", "id", "en", so_far=lambda text: seen.append((time.monotonic(), text)))
        self.assertEqual(got, ("Not a bad idea.", ""))
        words = [text for _, text in seen]
        self.assertGreater(len(words), 2)
        self.assertEqual(words, sorted(set(words), key=len))  # it only ever grows
        self.assertTrue(all(w and "Not a bad idea.".startswith(w) for w in words), words)
        # Not at every letter: the page would redraw 80 times a second.
        self.assertGreater(min(b - a for (a, _), (b, _) in zip(seen, seen[1:])), 0.03)

    def test_a_text_in_pieces_shows_the_pieces_before(self):
        seen, long = [], "\n".join(["Kalimat ini cukup panjang untuk satu baris penuh."] * 80)
        self.serve(pace=0.01).penalar().translate_text(long, "id", "en", so_far=seen.append)
        self.assertTrue(any(s.startswith("Hi.\nHi.\nH") for s in seen), seen[-3:])

    def test_a_text_nobody_wants_any_more_stops_in_the_middle_of_its_answer(self):
        s, seen, t0 = self.serve(pace=0.03), [], time.monotonic()
        with self.assertRaises(reason.Superseded):
            s.penalar().translate_text("Halo.", "id", "en", wanted=lambda: not seen, so_far=seen.append)
        self.assertLess(time.monotonic() - t0, 3)
        self.assertTrue(s.hung_up.wait(2))

    def test_an_answer_that_never_ends_is_an_error(self):
        with self.assertRaises(TimeoutError):
            self.serve(pace=0.05, says="a" * 200).penalar()._chat("x", "y", 10, timeout=0.5)

    def test_a_text_that_sets_it_thinking_still_gets_its_answer(self):
        # Asked for JSON, Gemma thinks about some sentences even with thinking off, until no words are left for
        # the answer. The page then showed NLLB's word-for-word translation, after the longest wait of all.
        penalar = self.serve(thinks=5000).penalar()
        for think in (False, True):
            self.assertEqual(penalar.translate_text("가는 날이 장날", "ko", "id", think=think), ("Hi.", ""))

    def test_the_language_is_asked_for_as_a_bare_word(self):
        self.assertEqual(self.serve().penalar().language("Mager ah"), "id")  # as JSON it took twice as long

    def test_a_text_nobody_wants_any_more_is_dropped_at_the_server_too(self):
        s, t0 = self.serve(delay=5), time.monotonic()
        with self.assertRaises(reason.Superseded):
            s.penalar().translate_text("Halo.", "id", "en", wanted=lambda: time.monotonic() - t0 < 0.3)
        self.assertLess(time.monotonic() - t0, 2)
        self.assertTrue(s.hung_up.wait(2))  # what makes llama-server stop working on it

    def test_a_long_text_stops_between_its_pieces(self):
        r, asked = self.serve().penalar(), []
        real = r._chat
        r._chat = lambda *a, **k: asked.append(1) or real(*a, **k)
        long = "\n".join(["Kalimat ini cukup panjang untuk satu baris penuh."] * 80)
        self.assertGreater(len(reason.chunks(long)), 2)
        with self.assertRaises(reason.Superseded):
            r.translate_text(long, "id", "en", wanted=lambda: len(asked) < 2)
        self.assertEqual(len(asked), 2)

    def test_a_silent_server_and_a_failing_one_are_errors(self):
        with self.assertRaises(TimeoutError):
            self.serve(delay=5).penalar()._chat("x", "y", 10, timeout=0.2)
        with self.assertRaisesRegex(RuntimeError, "500"):
            self.serve(status=500).penalar()._chat("x", "y", 10, timeout=5)


class FakePenalar:
    device, model_id = "gpu", "gemma4-e4b"

    def __init__(self, size: int = 0, on_close=lambda: None, busy: bool = False):
        self.size, self.on_close, self.busy, self.alive = size, on_close, busy, True
        self.asked: list = []

    def translate_text(self, text, src, tgt, *a, wanted=lambda: True, **k):
        self.asked.append(text)
        while self.busy and text == self.asked[0]:  # the first text takes forever
            if not wanted():
                raise reason.Superseded
            time.sleep(0.01)
        return f"<{text}>", ""

    def close(self):
        self.alive = False
        self.on_close()


class TypingOn(unittest.TestCase):
    """Every pause while typing asks again. Left running, the older ones made the last sentence wait for them."""

    def test_the_newer_text_stops_the_older_one(self):
        api = app.Api()
        api._history.clear()
        api._engines.reasoner = rs = FakePenalar(busy=True)
        older = {}
        first = threading.Thread(target=lambda: older.update(api.translate("Besok jadi", "id", "en")))
        first.start()
        self.assertTrue(until(lambda: rs.asked))
        self.assertEqual(api.translate("Besok jadi nggak?", "id", "en")["text"], "<Besok jadi nggak?>")
        first.join(2)
        self.assertFalse(first.is_alive())
        # The page may have asked the very same thing twice (style switched, button pressed again), so the
        # older call must not come back with nothing: it brings the newer answer.
        self.assertEqual(older["text"], "<Besok jadi nggak?>")
        self.assertEqual([h["text"] for h in api.history_items()], ["Besok jadi nggak?"])

    def test_a_newer_text_that_breaks_does_not_leave_the_older_waiting(self):
        api = app.Api()
        api._engines.reasoner = rs = FakePenalar(busy=True)
        failed = []

        def older():
            try:
                api.translate("Besok jadi", "id", "en")
            except Exception as e:
                failed.append(type(e))
        first = threading.Thread(target=older)
        first.start()
        self.assertTrue(until(lambda: rs.asked))
        with mock.patch.object(reason, "handles", side_effect=KeyError("id")), self.assertRaises(KeyError):
            api.translate("Besok jadi nggak?", "id", "en")
        first.join(2)
        self.assertEqual(failed, [KeyError])


class StillLoading(unittest.TestCase):
    """The first seconds after the start: the app used to say its models were missing."""

    def api(self, load):
        api = app.Api()
        api._engines._load = lambda kind, *a, **k: load(api._engines, kind)
        return api

    def test_typed_text_waits_for_penalar_and_only_for_penalar(self):
        order, hold = [], threading.Event()

        def load(engines, kind):
            order.append(kind)
            if kind == "llm":
                time.sleep(0.3)
                engines.reasoner = FakePenalar()
            else:
                hold.wait(5)
        api = self.api(load)
        with mock.patch.object(catalog, "gpu_free_mb", lambda: None):
            api._start_engines()
            self.assertTrue(until(lambda: order))
            got = api.translate("Halo", "id", "en", remember=False)
            self.assertEqual((got.get("text"), got.get("engine")), ("<Halo>", "penalar"))
            self.assertNotIn("asr", order)  # Whisper comes last: nobody needs it to translate a text
            hold.set()
            self.assertTrue(until(lambda: not api._engines._coming))

    def test_a_missing_model_is_said_at_once(self):
        api = self.api(lambda engines, kind: None)
        api._start_engines()
        self.assertTrue(until(lambda: not api._engines._coming))
        t0 = time.monotonic()
        self.assertIn("error", api.translate("Halo", "id", "en", remember=False))
        self.assertIn("error", api.start_live("mic", "id", "en"))
        self.assertLess(time.monotonic() - t0, 0.5)


class FakeWhisper:
    model_id = "whisper-turbo"

    def __init__(self, device="cuda", later=False):
        later = later and device == "cuda"
        self.device, self.parked, self.loaded = device, later, not later

    def park(self):
        self.parked = True

    def wake(self):
        self.parked, self.loaded = False, True


class Card:
    """A graphics card with `total` MB, `others` of it held by other programs. Whisper takes 1300, Penalar 3330
    or, placed beside something, as much as leaves KEEP_FREE. `worst` is the fullest it ever got."""

    def __init__(self, total: int, others: int = 1500, whisper: str = "cuda"):
        self.total, self.others, self.whisper = total, others, whisper
        self.events, self.placed, self.worst = [], [], 0
        settings = mock.Mock()
        settings.get = {"device": "auto", "reasoning": True, "asrModel": "whisper-turbo", "llmModel": "gemma4-e4b",
                        "mtModel": "nllb-1.3b"}.get
        self.engines = e = app.Engines(settings, self.events.append)
        e._load = self.load

    def used(self) -> int:
        e = self.engines
        w = e.recognizer
        return self.others + (1300 if w and w.device == "cuda" and not w.parked else 0) + (e.reasoner.size if e.reasoner and e.reasoner.alive else 0)

    def free(self) -> int:
        self.worst = max(self.worst, self.used())
        return max(0, self.total - self.used())

    def load(self, kind, model_id, device, later=False, **k):
        e = self.engines
        if kind == "llm":
            e.reasoner = FakePenalar(max(0, min(3330, self.free() - reason.KEEP_FREE)))
            self.placed.append(e.reasoner.size)
        elif kind == "asr":
            e.recognizer = FakeWhisper(self.whisper, later)
        else:
            e.translator = object()
        self.free()

    def playing(self):
        return mock.patch.object(catalog, "gpu_free_mb", self.free)


class SharingTheCard(unittest.TestCase):
    def test_six_gb_penalar_has_it_alone_until_someone_listens(self):
        card = Card(5920)
        e = card.engines
        with card.playing():
            e.load()
            self.assertTrue(e.recognizer.parked)
            self.assertEqual(e.reasoner.size, 3330)  # all of it, so typed text is as quick as it gets
            whole, card.worst = e.reasoner, 0

            e.listen()
            self.assertFalse(e.recognizer.parked)
            self.assertFalse(whole.alive)
            self.assertLess(e.reasoner.size, 3330)
            self.assertLessEqual(card.worst, card.total)  # never more than the card holds, not even in between

            e.rest()
            self.assertTrue(e.recognizer.parked)
            self.assertEqual(e.reasoner.size, 3330)
            self.assertLessEqual(card.worst, card.total)

    def test_whisper_waits_where_its_arrival_would_push_penalar_out(self):
        # It passed through a nearly full card as the app opened. For whoever typed from the first second on,
        # Penalar then stayed at 14 tokens/s instead of 48 until they paused for some seconds.
        card = Card(5920)
        e = card.engines
        with card.playing():
            e.load()
            self.assertLessEqual(card.worst, card.total)
            self.assertFalse(e.recognizer.loaded)
            e.listen()
            self.assertTrue(e.recognizer.loaded)
            self.assertLessEqual(card.worst, card.total)

    def test_whisper_is_in_memory_from_the_start_where_there_is_room_to_pass(self):
        card = Card(5920, others=900)  # nothing else open: listening then starts 3 s sooner
        with card.playing():
            card.engines.load()
        self.assertTrue(card.engines.recognizer.loaded)
        self.assertTrue(card.engines.recognizer.parked)

    def test_twelve_gb_nothing_moves(self):
        card = Card(12000)
        e = card.engines
        with card.playing():
            e.load()
            before = e.reasoner
            e.listen()
            self.assertFalse(e.recognizer.parked)
            e.rest()
            self.assertIs(e.reasoner, before)
            self.assertFalse(e.recognizer.parked)
        self.assertEqual(card.placed, [3330])

    def test_whisper_woken_early_still_gets_its_room(self):
        # Listening again while Penalar was coming back whole: hear() has already brought Whisper back.
        card = Card(5920)
        e = card.engines
        with card.playing():
            e.load()
            e.recognizer.wake()
            e.listen()
            self.assertLess(e.reasoner.size, 3330)

    def test_the_first_of_two_listeners_to_finish_changes_nothing(self):
        card = Card(5920)
        e = card.engines
        with card.playing():
            e.load()
            e.listen()
            shared = e.reasoner
            e.listen()
            e.rest()
            self.assertFalse(e.recognizer.parked)
            self.assertIs(e.reasoner, shared)
            e.rest()
            self.assertTrue(e.recognizer.parked)

    def test_whisper_does_not_stay_behind_where_room_is_scarce(self):
        # Few programs open: both fit while listening. The next video opened would push Penalar out.
        card = Card(5920, others=400)
        e = card.engines
        with card.playing():
            e.load()
            whole = e.reasoner
            e.listen()
            self.assertIs(e.reasoner, whole)
            self.assertFalse(e.recognizer.parked)
            card.others = 900
            e.rest()
            self.assertIs(e.reasoner, whole)
            self.assertTrue(e.recognizer.parked)

    def test_whisper_failing_to_move_does_not_cost_penalar(self):
        card = Card(5920)
        e = card.engines
        with card.playing():
            e.load()
            e.recognizer.wake = mock.Mock(side_effect=RuntimeError("CUDA out of memory"))
            e.listen()
            self.assertTrue(e.reasoner.alive)

    def test_penalar_gets_the_card_back_when_whisper_is_gone(self):
        # Another Whisper picked while listening, and that one failed to load.
        card = Card(5920)
        e = card.engines
        with card.playing():
            e.load()
            e.listen()
            e.recognizer = None
            e.rest()
            self.assertEqual(e.reasoner.size, 3330)

    def test_a_penalar_picked_while_listening_gets_the_card_afterwards(self):
        # The small Penalar fitted beside Whisper; the big one picked meanwhile got what was left.
        card = Card(5920, others=400)
        e = card.engines
        with card.playing():
            e.load()
            e.listen()
            card.others = 900
            e.load(("llm", "mt"))
            self.assertLess(e.reasoner.size, 3330)
            e.rest()
            self.assertEqual(e.reasoner.size, 3330)

    def test_closing_the_window_while_listening_starts_nothing_new(self):
        # A server started as the app exits could outlive it, holding gigabytes of the card.
        card = Card(5920)
        e = card.engines
        with card.playing():
            e.load()
            e.listen()
            before = len(card.placed)
            e.closing = True
            e.rest()
            self.assertEqual(len(card.placed), before)

    def test_a_new_penalar_model_gets_the_whole_card(self):
        # Whisper was downloaded first and sits on the card; then Penalar arrives.
        card = Card(5920)
        e = card.engines
        with card.playing():
            e.load(("asr",))
            self.assertFalse(e.recognizer.parked)
            e.load(("llm", "mt"))
            self.assertEqual(e.reasoner.size, 3330)

    def test_nothing_to_share_nothing_moves(self):
        for card, free in ((Card(5920, whisper="cpu"), None), (Card(5920), lambda: None)):
            e = card.engines
            with card.playing(), mock.patch.object(catalog, "gpu_free_mb", free or card.free):
                e.load()
                before = e.reasoner
                e.listen()
                e.rest()
                self.assertFalse(e.recognizer.parked)
                self.assertIs(e.reasoner, before)

    def test_the_page_never_sees_penalar_leave(self):
        # On "loading" the page hides Penalar's controls: the topic field would vanish as listening starts.
        settings = mock.Mock()
        settings.get = {"device": "auto", "reasoning": True, "llmModel": "gemma4-e4b"}.get
        events = []
        e = app.Engines(settings, events.append)
        e.recognizer, e.reasoner = FakeWhisper(), FakePenalar(3330)
        e.recognizer.park()
        with mock.patch.object(catalog, "gpu_free_mb", lambda: 1100), mock.patch.object(catalog, "installed", lambda m: True), \
                mock.patch.object(reason, "Reasoner", lambda *a, **k: FakePenalar(2000)):
            e.listen()
            e.rest()
        self.assertEqual([x["state"] for x in events], ["ready", "ready"])

    def test_only_the_first_start_waits_for_a_trial_translation(self):
        # Beside Whisper it takes 2 s more, whenever listening starts, and NLLB does the lines heard meanwhile.
        settings, trials = mock.Mock(), []
        settings.get = {"device": "auto", "reasoning": True, "llmModel": "gemma4-e4b"}.get
        for p in (mock.patch.object(reason.subprocess, "Popen", lambda *a, **k: mock.Mock(poll=lambda: None)),
                  mock.patch.object(reason, "_devices", lambda exe: RTX), mock.patch.object(reason, "_kill_with_app", lambda server: None),
                  mock.patch.object(reason.Reasoner, "_wait_ready", lambda self: None),
                  mock.patch.object(reason.Reasoner, "_chat", lambda self, *a, **k: trials.append(1) or ""),
                  mock.patch.object(catalog, "installed", lambda m: True), mock.patch.object(catalog, "gpu_free_mb", lambda: 1100)):
            p.start()
            self.addCleanup(p.stop)
        e = app.Engines(settings, lambda event: None)
        e.load(("llm",))
        self.assertEqual(len(trials), 1)
        e.recognizer = FakeWhisper(later=True)
        e.listen()
        e.rest()
        self.assertTrue(e.reasoner.alive)
        self.assertEqual(len(trials), 1)
        e.close()


class Listening(unittest.TestCase):
    def test_a_session_gets_the_penalar_that_fits_beside_whisper(self):
        card = Card(5920)
        api = app.Api()
        api._engines = e = card.engines
        sessions = []

        class Session:
            sid, lines = "s1", 0

            def __init__(self, *a, reasoner=None, **k):
                self.reasoner = reasoner
                sessions.append(self)

            def start(self):
                return self.sid

            def stop(self):
                pass
        with card.playing(), mock.patch("senada.live.LiveSession", Session):
            e.load()
            whole = e.reasoner
            self.assertEqual(api.start_live("mic", "id", "en"), {"sid": "s1"})
            self.assertTrue(until(lambda: sessions[0].reasoner is not whole and sessions[0].reasoner is e.reasoner))
            self.assertLess(e.reasoner.size, 3330)
            api.stop_live()
            self.assertTrue(until(lambda: e.recognizer.parked and e.reasoner and e.reasoner.size == 3330))

    def test_a_text_caught_by_the_restart_is_asked_again(self):
        # Start listening while a long text is being translated: its Penalar leaves. The text used to come
        # back from NLLB then, word for word.
        api = app.Api()
        e = api._engines
        e.translator = mock.Mock(device="cpu", translate=lambda *a: "from NLLB")

        class Leaves(FakePenalar):
            def translate_text(self, text, *a, **k):
                self.asked.append(text)
                until(lambda: not self.alive)
                raise ConnectionResetError
        e.reasoner = old = Leaves()
        got = {}
        asking = threading.Thread(target=lambda: got.update(api.translate("Halo", "id", "en", remember=False)))
        asking.start()
        self.assertTrue(until(lambda: old.asked))
        e._coming.add("llm")
        e.close()
        time.sleep(0.1)
        e.reasoner = FakePenalar()
        e._coming.discard("llm")
        asking.join(3)
        self.assertEqual((got.get("text"), got.get("engine")), ("<Halo>", "penalar"))

    def test_a_penalar_that_fails_by_itself_is_not_asked_twice(self):
        api = app.Api()
        api._engines.translator = mock.Mock(device="cpu", translate=lambda *a: "from NLLB")
        api._engines.reasoner = rs = FakePenalar()
        rs.translate_text = mock.Mock(side_effect=TimeoutError)
        self.assertEqual(api.translate("Halo", "id", "en", remember=False)["engine"], "nllb")
        self.assertEqual(rs.translate_text.call_count, 1)

    def test_the_penalar_that_is_restarting_cannot_be_deleted(self):
        api, removed = app.Api(), []
        api._settings.get = {"llmModel": "gemma4-e4b"}.get
        api._engines._coming.add("llm")
        with mock.patch.object(catalog, "remove", removed.append):
            self.assertIn("error", api.remove_model("gemma4-e4b"))
        self.assertEqual(removed, [])

    def test_pressing_start_twice_while_whisper_loads_is_one_session(self):
        api, made = app.Api(), []

        class Session:
            sid, lines, reasoner = "s1", 0, None

            def __init__(self, *a, **k):
                time.sleep(0.05)
                made.append(self)

            def start(self):
                return self.sid
        e = api._engines
        e._coming.add("asr")
        got = []
        with mock.patch("senada.live.LiveSession", Session), mock.patch.object(catalog, "gpu_free_mb", lambda: None):
            presses = [threading.Thread(target=lambda: got.append(api.start_live("mic", "id", "en"))) for _ in range(2)]
            for t in presses:
                t.start()
            time.sleep(0.2)
            e.recognizer, e.translator = FakeWhisper(), object()
            e._coming.discard("asr")
            for t in presses:
                t.join(3)
        self.assertEqual(len(made), 1)
        self.assertEqual(sorted(k for r in got for k in r), ["error", "sid"])


class Weights:
    """What ctranslate2's Whisper offers for moving in and out of the card."""

    def __init__(self):
        self.model_is_loaded = True

    def unload_model(self, to_cpu=False):
        assert to_cpu, "from disk it takes 4 s to come back, from memory 0.3 s"
        self.model_is_loaded = False

    def load_model(self):
        self.model_is_loaded = True


class Parking(unittest.TestCase):
    def whisper(self, device):
        r = asr.Recognizer.__new__(asr.Recognizer)
        r.device, r._gate = device, threading.Lock()
        r.model = mock.Mock(model=Weights())
        r.model.transcribe = lambda *a, **k: (self.assertTrue(r.model.model.model_is_loaded), ([], None))[1]
        return r

    def test_hearing_brings_whisper_back_by_itself(self):
        r = self.whisper("cuda")
        r.park()
        self.assertTrue(r.parked)
        r.hear(b"\0" * 3200, language="id")
        self.assertFalse(r.parked)
        r.park()
        r.wake()
        self.assertFalse(r.parked)

    def test_waking_takes_the_working_memory_too(self):
        # Penalar measures what is free right after this. Without a first pass 300 MB were still to come, and
        # pushed part of Penalar off the card as soon as someone spoke (24 -> 7 tokens/s).
        r = self.whisper("cuda")
        heard, real = [], r.model.transcribe
        r.model.transcribe = lambda *a, **k: heard.append(1) or real(*a, **k)
        r.wake()
        self.assertEqual(heard, [])  # it never left
        r.park()
        r.wake()
        self.assertEqual(heard, [1])

    def waiting(self, refused=()):
        """A Whisper told to wait, and the devices it was loaded on since. `refused`: those that fail."""
        loaded = []

        def model(folder, device, **k):
            loaded.append(device)
            if device in refused:
                raise RuntimeError("CUDA out of memory")
            return mock.Mock(model=Weights(), transcribe=lambda *a, **k: ([], None))
        for p in (mock.patch("faster_whisper.WhisperModel", model), mock.patch("ctranslate2.get_cuda_device_count", lambda: 1),
                  mock.patch.object(catalog, "installed", lambda m: True)):
            p.start()
            self.addCleanup(p.stop)
        return asr.Recognizer("whisper-turbo", "auto", later=True), loaded

    def test_whisper_can_wait_on_the_disk_until_someone_speaks(self):
        r, loaded = self.waiting()
        r.park()  # nothing to move yet
        self.assertEqual((loaded, r.device, r.parked), ([], "cuda", True))
        r.hear(b"\0" * 3200, language="id")
        self.assertEqual((loaded, r.parked), (["cuda"], False))
        r.park()
        r.wake()
        self.assertEqual((loaded, r.parked), (["cuda"], False))  # from memory this time

    def test_a_card_that_refuses_it_then_leaves_it_to_the_processor(self):
        r, loaded = self.waiting(refused=("cuda",))
        r.wake()
        self.assertEqual((loaded, r.device, r.parked), (["cuda", "cpu"], "cpu", False))

    def test_on_the_processor_there_is_nothing_to_park(self):
        r = self.whisper("cpu")
        r.park()
        self.assertFalse(r.parked)


if __name__ == "__main__":
    unittest.main()
