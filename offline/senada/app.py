"""The window: pywebview (Edge WebView2) showing ui/index.html, with `Api` as window.pywebview.api.
Engines load in the background after the window opens; everything they report reaches the page as
window.senadaEvent({...}). A second, frameless window shows the floating subtitles."""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
from concurrent.futures import Future
from contextlib import contextmanager
from itertools import takewhile

from . import __version__, catalog, detect, export, languages, paths, reason, slang, speech
from .store import Corrections, History, Settings

catalog.use_gpu_libraries()

from .core import LineFix, Paths, SessionStore  # noqa: E402

LOG = os.path.join(paths.data(), "senada.log")
FINISHING = 120  # s: how long Senada stays on, unseen, for what is still to be saved; its longest text takes 58 to translate again


def record_title(local, lang: str) -> str:
    """A record's name from when it started: "Rekaman 26 Nov 01.21", "Recording Nov 26, 01:21", "녹음 11월 26일 01:21"."""
    if lang == "en":  # not %b: that follows the system's locale
        month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[local.month - 1]
        return f"Recording {month} {local.day}, {local:%H:%M}"
    if lang == "ko":
        return f"녹음 {local.month}월 {local.day}일 {local:%H:%M}"
    months = "Jan Feb Mar Apr Mei Jun Jul Agu Sep Okt Nov Des".split()
    return f"Rekaman {local.day} {months[local.month - 1]} {local:%H.%M}"


def log(message: str) -> None:
    try:
        os.makedirs(paths.data(), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + message + "\n")
    except OSError:
        pass


def _hearable(ids) -> list:
    """The languages "auto" may choose from while listening: known ones Whisper can hear, no repeats."""
    out = []
    for lid in ids if isinstance(ids, list) else []:
        if isinstance(lid, str) and lid in languages.BY_ID and languages.BY_ID[lid].whisper and lid not in out:
            out.append(lid)
    return out[:12]


def _fresh_ui(storage: str) -> None:
    """The page is served from 127.0.0.1 and WebView2 keeps its files in an HTTP cache, so after an update
    the window kept the old app.css (the new language checkboxes showed unstyled). When anything in ui/
    changed since the last start, the browser cache (not settings, records or local storage) is emptied."""
    import hashlib
    import shutil
    stamp = hashlib.sha1()
    for root, _, files in os.walk(paths.UI):
        for name in sorted(files):
            st = os.stat(os.path.join(root, name))
            stamp.update(f"{os.path.relpath(os.path.join(root, name), paths.UI)}:{st.st_size}:{st.st_mtime_ns};".encode())
    marker = os.path.join(storage, "ui-stamp.txt")
    try:
        with open(marker, encoding="utf-8") as f:
            if f.read() == stamp.hexdigest():
                return
    except OSError:
        pass
    for cache in ("Cache", "Code Cache"):
        shutil.rmtree(os.path.join(storage, "EBWebView", "Default", cache), ignore_errors=True)
    os.makedirs(storage, exist_ok=True)
    with open(marker, "w", encoding="utf-8") as f:
        f.write(stamp.hexdigest())


def _drive_script() -> str | None:
    path = os.environ.get("SENADA_DRIVE")
    if not path:
        return None
    with open(path, encoding="utf-8") as f:
        return f.read()


class Engines:
    """Whisper, NLLB and Penalar, loaded once and swapped when Settings picks another model. With Penalar on,
    NLLB only covers the regional languages and failures, so it moves to the CPU and leaves the GPU's
    memory to Whisper and Gemma (all three on a 6 GB card did not fit).

    Those two don't fit a 6 GB card together either: with Whisper there as well, Penalar wrote 5 tokens a
    second instead of 45. So where room is short Penalar has the card to itself while nobody listens, and
    listen() starts it again beside Whisper with as many layers as fit (0.7 s a sentence, 1.2 without its
    helper model)."""

    ORDER = ("llm", "mt", "asr")  # typed text first: it is the page the app opens on
    WHISPER = 1300  # MB Whisper turbo takes on the card, with what it needs while hearing
    SPARE = 700  # MB that must stay free with both there: Windows moves memory out before the card is quite full

    def __init__(self, settings: Settings, emit):
        self._settings, self.emit = settings, emit
        self.translator = None
        self.recognizer = None
        self.reasoner = None
        self._gate = threading.Lock()
        self._coming: set = set()  # kinds being loaded right now
        self._listeners = 0  # live sessions and files being heard
        self._shared = False  # Penalar runs with fewer layers, beside Whisper
        self.closing = False

    def state(self) -> dict:
        return {
            "mt": {"model": self.translator.model_id, "device": self.translator.device} if self.translator else None,
            "asr": {"model": self.recognizer.model_id, "device": self.recognizer.device} if self.recognizer else None,
            "llm": {"model": self.reasoner.model_id, "device": self.reasoner.device} if self.reasoner else None,
        }

    def reasoning_wanted(self) -> bool:
        return bool(self._settings.get("reasoning")) and catalog.installed(self._settings.get("llmModel"))

    def load(self, which=ORDER) -> None:
        self._coming.update(which)
        try:
            with self._gate:
                device = self._settings.get("device")
                for kind in (k for k in self.ORDER if k in which):
                    if kind == "llm":  # Penalar measures what is free as it starts
                        if self._listeners:
                            self._shared = True  # it gets what Whisper leaves of the card, and rest() the whole
                        elif self.recognizer:
                            self.recognizer.park()
                        self.close()
                        if self._settings.get("reasoning"):
                            self._load("llm", self._settings.get("llmModel"), device)
                        else:
                            self.emit({"type": "engine", "kind": "llm", "state": "off"})
                    elif kind == "mt":
                        self.translator = None
                        self._load("mt", self._settings.get("mtModel"), "cpu" if self.reasoning_wanted() else device)
                    else:
                        self.recognizer = None
                        # Loading puts it on the card for a moment. A card without room for that pushed part of
                        # Penalar out, and while the user typed on, that part stayed out (48 -> 14 tokens a
                        # second). Whisper then waits for listen(), whose first words come 3 s later for it.
                        self._load("asr", self._settings.get("asrModel"), device,
                                   later=not self._listeners and self._less_free_than(self.WHISPER))
                        self._tidy()
                    self._coming.discard(kind)
        finally:
            self._coming.difference_update(which)

    def wait(self, kind: str, limit: float = 180.0) -> None:
        """Until `kind` has loaded or failed, if it is on its way. Without this, whatever was asked in the
        first seconds after the start was told to go and download a model."""
        until = time.monotonic() + limit
        while kind in self._coming and time.monotonic() < until:
            time.sleep(0.05)

    def _less_free_than(self, need: int) -> bool:
        """Whether Penalar is on a card that Whisper uses too (or is about to), with less than `need` MB free."""
        rec, rs = self.recognizer, self.reasoner
        if (rec and rec.device != "cuda") or not rs or rs.device != "gpu":
            return False
        free = catalog.gpu_free_mb()
        return free is not None and free < need

    def _tidy(self) -> None:
        """Nobody listens: Whisper leaves the card unless there is plenty of room. Were it to stay on a card
        that is just big enough, the next video opened would push part of Penalar out."""
        if self.recognizer and not self._listeners and self._less_free_than(self.SPARE + self.WHISPER):
            self.recognizer.park()

    def listen(self) -> None:
        """Someone starts listening: Whisper comes onto the card, and Penalar makes room when both don't fit.
        That takes it some seconds, during which NLLB translates what is heard."""
        self._listeners += 1
        with self._gate:
            if not self.recognizer:
                return
            need = self.SPARE + (self.WHISPER if self.recognizer.parked else 0)
            if self._shared or not self._less_free_than(need):
                self.recognizer.wake()
                return
            self._shared = True
            self._restart_penalar(self.recognizer.wake)

    def rest(self) -> None:
        """Done listening: Penalar gets the whole card back."""
        self._listeners -= 1
        with self._gate:
            if self.closing or self._listeners:
                return
            if self._shared:
                self._shared = False
                self._restart_penalar(self.recognizer.park if self.recognizer else lambda: None)
            else:
                self._tidy()

    def _restart_penalar(self, once_gone) -> None:
        """Penalar starts again with the layers that fit then. `once_gone` runs in between: Whisper moves
        while Penalar is off the card, or the two of them would overflow it."""
        self._coming.add("llm")
        try:
            self.close()
            try:
                once_gone()
            except Exception:  # Penalar must come back all the same
                log("whisper did not move: " + traceback.format_exc())
            if self._settings.get("reasoning"):
                self._load("llm", self._settings.get("llmModel"), self._settings.get("device"), quiet=True)
        finally:
            self._coming.discard("llm")

    def close(self) -> None:
        old, self.reasoner = self.reasoner, None
        if old:
            old.close()

    def _load(self, kind: str, model_id: str, device: str, quiet: bool = False, later: bool = False) -> None:
        """`quiet`: one that was here a moment ago comes back, and the page isn't told (it would hide Penalar's
        controls meanwhile). `later`: Whisper stays on the disk until someone listens."""
        if not catalog.installed(model_id):
            self.emit({"type": "engine", "kind": kind, "state": "missing", "model": model_id})
            return
        if not quiet:
            self.emit({"type": "engine", "kind": kind, "state": "loading", "model": model_id})
        t = time.time()
        try:
            if kind == "mt":
                from .translate import Translator
                self.translator = Translator(model_id, device)
                got = self.translator
            elif kind == "asr":
                from .asr import Recognizer
                self.recognizer = Recognizer(model_id, device, later)
                got = self.recognizer
            else:
                from .reason import Reasoner
                self.reasoner = Reasoner(model_id, device, log, tried=quiet)
                got = self.reasoner
            log(f"{kind} {model_id} on {got.device} in {time.time() - t:.1f}s" + (", loads once someone listens" if later else ""))
            self.emit({"type": "engine", "kind": kind, "state": "ready", "model": model_id, "device": got.device})
        except Exception as e:
            log(f"{kind} {model_id} failed: {traceback.format_exc()}")
            self.emit({"type": "engine", "kind": kind, "state": "error", "model": model_id, "message": str(e)})


class Api:
    def __init__(self):
        Paths.home_override = paths.data()
        os.makedirs(paths.data(), exist_ok=True)
        self._settings = Settings()
        slang.set_user(self._settings.get("slang"))
        self._history = History()
        self._corrections = Corrections()
        self._unfinished = []  # what still has to get to the disk before the window may go: corrections, a session's last lines
        self._turns = {}
        self._records = SessionStore()
        self._engines = Engines(self._settings, self._emit)
        self._live = None
        self._starting = threading.Lock()
        self._asked: Future | None = None  # the newest text to translate, and its answer once there
        self._windows: dict = {}
        self._download_cancel = threading.Event()
        self._downloading: str | None = None

    # Plumbing ------------------------------------------------------------------------------

    def _emit(self, event: dict) -> None:
        payload = json.dumps(event, ensure_ascii=False)
        for name, w in list(self._windows.items()):
            if name == "overlay" and event.get("type") not in ("line", "partial", "overlay-style", "stopped", "started"):
                continue
            try:
                w.evaluate_js(f"window.senadaEvent && window.senadaEvent({payload})")
            except Exception:
                pass

    def _words(self, **event):
        """What the page is told while Penalar writes: `event` with the translation so far."""
        return lambda text: self._emit({**event, "text": text})

    def _start_engines(self) -> None:
        threading.Thread(target=self._engines.load, name="engines", daemon=True).start()

    # Called from the page ------------------------------------------------------------------

    def init(self) -> dict:
        return {
            "version": __version__,
            "languages": languages.as_json(),
            "settings": self._settings.values,
            "models": catalog.status(),
            "gpu": {"nvidia": catalog.has_nvidia(), "installed": catalog.gpu_installed(),
                    "title": catalog.GPU["title"], "blurb": catalog.GPU["blurb"], "sizeMb": catalog.GPU["size"] // 1_000_000},
            "engines": self._engines.state(),
            "history": self._history.items[:50],
            "corrections": self._corrections.items,
            "dataFolder": paths.data(),
            # Development only: a script the page runs after it starts, to drive the real UI in checks.
            "drive": _drive_script(),
        }

    def save_settings(self, patch: dict) -> dict:
        before = dict(self._settings.values)
        patch = dict(patch or {})
        if "liveLangs" in patch:
            patch["liveLangs"] = _hearable(patch["liveLangs"]) or before["liveLangs"]
        values = self._settings.update(patch)
        if "slang" in patch:
            slang.set_user(values["slang"])
        if self._live and "liveLangs" in patch:
            self._live.candidates = list(values["liveLangs"])
        reload = []
        if values["asrModel"] != before["asrModel"]:
            reload.append("asr")
        if values["llmModel"] != before["llmModel"] or values["reasoning"] != before["reasoning"]:
            reload += ["llm", "mt"]  # NLLB's device follows whether Penalar is on
        if values["mtModel"] != before["mtModel"] and "mt" not in reload:
            reload.append("mt")
        if values["device"] != before["device"]:
            reload = ["asr", "llm", "mt"]
        if reload and not self._live:
            threading.Thread(target=self._engines.load, args=(tuple(reload),), daemon=True).start()
        if "overlaySize" in (patch or {}):
            self._emit({"type": "overlay-style", "size": values["overlaySize"]})
        return values

    def detect(self, text: str):
        return detect.detect(text)

    def translate(self, text: str, src: str, tgt: str, remember: bool = True, deep: bool = False, ask: int = 0) -> dict:
        """One text at a time: a newer one (the user typed on) stops the one before it. Left running, four
        pauses while typing made the last sentence wait for all four. The older call returns the newer
        answer, never nothing: the page may have asked the same thing twice. `ask`: the page's own number
        for this request, sent along with its words while they are written."""
        mine = self._asked = Future()
        try:
            try:
                got = self._translate(text, src, tgt, remember, deep, lambda: self._asked is mine, self._words(type="words", ask=ask))
            except reason.Superseded:
                got = self._asked.result(300)
        except Exception as e:
            mine.set_exception(e)
            raise
        mine.set_result(got)
        return got

    def _translate(self, text: str, src: str, tgt: str, remember: bool, deep: bool, wanted, so_far) -> dict:
        """The user's own words where they corrected this very text before, otherwise what the engines make of it."""
        guessed, theirs = None, self._corrections.find(text, tgt)
        if theirs and theirs["src"] == tgt:  # about a line Whisper misheard, not about what someone typed
            theirs = None
        if theirs and src == "auto":
            src = guessed = theirs["src"]
        if src == "auto":
            guessed, sure = detect.guess(text)
            if not sure:
                guessed = self._ask_language(text, wanted) or guessed
            src = guessed or ("en" if tgt != "en" else "id")
        if src == tgt:
            # Nothing to translate: no engine needed (one still loading must not turn this into an error).
            return {"text": text, "note": "", "src": src, "guessed": guessed, "ms": 0, "device": None,
                    "engine": "none", "deep": False}
        if theirs:
            got = {"text": theirs["out"], "note": "", "ms": 0, "device": None, "engine": "corrected"}
        else:
            got = self._ask_engines(text, src, tgt, self._settings.get("textContext"), self._corrections, deep, wanted, so_far)
        if "error" in got:
            return got
        if remember and self._settings.get("keepHistory") and text.strip():
            self._history.add(src, tgt, text, got["text"])
        return {**got, "src": src, "guessed": guessed, "deep": bool(deep and got["engine"] == "penalar")}

    def _ask_engines(self, text: str, src: str, tgt: str, context: str, corrections: Corrections, deep: bool = False,
                     wanted=lambda: True, so_far=None, meaning: str = "") -> dict:
        """Penalar when it is on and knows both languages, NLLB otherwise (and when Penalar gives nothing
        usable). `deep` lets Penalar think first: the Translate button with Pikir lebih dalam, never typing.
        `meaning`: what the user says the text means, in any language, for the translation to say."""
        handled = reason.handles(src, tgt)
        if handled:
            self._engines.wait("llm")
        rs = self._engines.reasoner
        if rs is None or not handled:
            self._engines.wait("mt")
        tr = self._engines.translator
        if rs is None and tr is None:
            return {"error": "Penerjemah belum siap. Unduh atau pilih modelnya di tab Model."}
        t = time.time()
        out, note, engine, device = None, "", "nllb", None
        asked = rs is not None and handled
        while rs is not None and handled:
            try:
                now, lang, before, remark = rs.meant(text, src, meaning) if meaning else (text, src, "", "")
                if lang == tgt or not reason.handles(lang, tgt):
                    lang = src
                got = rs.translate_text(now, lang, tgt, "\n".join(c for c in (before, context) if c), self._settings.get("words"), deep,
                                        style=self._style(), wanted=wanted, so_far=so_far, corrections=corrections, remark=remark)
                if got:
                    out, note = got
                    engine, device = "penalar", rs.device
                break
            except reason.Superseded:
                raise
            except Exception:
                log("penalar text failed: " + traceback.format_exc())
                self._engines.wait("llm")
                if self._engines.reasoner is rs:
                    break
                rs = self._engines.reasoner  # the one asked left for a listening session: ask its successor
        if out is None:
            if asked and meaning:
                return {"error": "Terjemahan gagal: Penalar tidak menjawab."}
            if meaning and reason.sentences(text) > 1:  # all NLLB could translate is the meaning: the others would be gone
                return {"error": "Tanpa Penalar, maksud hanya bisa untuk satu kalimat. Tulis terjemahannya."}
            if tr is None:
                return {"error": "Penalar tidak memberi terjemahan, dan NLLB belum siap."}
            if meaning:
                app_lang = self._settings.get("uiLang")
                lang, sure = detect.guess(meaning)
                text, src = meaning, lang if sure and lang else app_lang if app_lang != tgt else src
            try:
                out = tr.translate(text, src, tgt)
                device = tr.device
            except Exception as e:
                log("translate failed: " + traceback.format_exc())
                return {"error": f"Terjemahan gagal: {e}"}
        return {"text": out, "note": note, "ms": round((time.time() - t) * 1000), "device": device, "engine": engine}

    def _ask_language(self, text: str, wanted) -> str | None:
        """Penalar names the language that the words leave open. None without it, or when it can't."""
        self._engines.wait("llm")
        rs = self._engines.reasoner
        try:
            return rs.language(text, wanted) if rs else None
        except reason.Superseded:
            raise
        except Exception:
            log("penalar language failed: " + traceback.format_exc())
            return None

    def correct(self, fix: dict) -> dict:
        """The pencil beside a text, or beside a line of a record (`sid`, `line`): what its translation should have
        been. `translation`: the user's own words, kept as they are. Without one it is translated again, from what was
        really `said` where Whisper misheard, and to say the user's `meaning`. No newer text stops this one: what the
        user wrote must not get lost because they typed on."""
        text, src, tgt, meaning, out, said, sid, lid = (
            str(fix.get(k) or "").strip() for k in ("text", "src", "tgt", "meaning", "translation", "said", "sid", "line"))
        with self._its_turn((sid, lid) if lid else (tgt, text)):
            note, line = "", self._records.line(sid, lid)
            if line:
                was = line.shown, line.dst
                text = line.shown  # the page may not know yet what the one before this made of it
                said = said if said != text else ""
            known = None if meaning else self._corrections.find(said, tgt)
            if src == tgt:  # nothing was translated: only the heard words can be wrong
                out = said or text
            elif not out and known:
                out = known["out"]
            elif not out:
                got = self._ask_engines(
                    said or text, src, tgt, self._around(sid, lid) if sid else self._settings.get("textContext"), self._corrections.but(text, tgt),
                    so_far=self._words(type="line-words", sid=sid, id=lid) if sid else self._words(type="words", ask=fix.get("ask")), meaning=meaning)
                if "error" in got:
                    return got
                out, note = got["text"], got["note"]
            self._corrections.keep(src, tgt, text, out, meaning, said, line.src if line and line.src != text else "")
            self._history.correct(tgt, said or text, out)
            if line:
                if said:
                    line.fixes = [LineFix(from_=line.src, to=said, user=True)]
                    self._records.set_fixes(sid, lid, line.fixes)
                if src != tgt:
                    line.dst = out
                self._records.replace(sid, line)
                self._records.flush()  # now, not 1.5 s later
                if (live := self._live) and live.sid == sid:
                    live.corrected(was, (line.shown, line.dst))
            return {"text": out, "note": note}

    @contextmanager
    def _its_turn(self, about: tuple):
        """One correction at a time for the same line or text: a second one goes on from what the first leaves."""
        self._unfinished.append(about)
        try:
            with self._turns.setdefault(about, threading.Lock()):
                yield
        finally:
            self._unfinished.remove(about)

    def _closing(self) -> bool | None:
        """The window is closing; False: not yet. This is its own thread, so nothing here waits for one that has
        something to finish: that one tells the page about it, and the page only hears it through this thread."""
        if (self._live or self._unfinished) and not self._engines.closing:
            self._engines.closing = True
            threading.Thread(target=self._leave, daemon=True).start()
            return False
        self._engines.closing = True
        self._records.flush()
        self._engines.close()
        bar = self._windows.pop("overlay", None)
        if bar:
            bar.destroy()

    def _leave(self) -> None:
        """Unseen, the last lines heard and the user's last correction still get to the disk."""
        try:
            for w in list(self._windows.values()):
                w.hide()
            self.stop_live()
            until = time.monotonic() + FINISHING
            while self._unfinished and time.monotonic() < until:
                time.sleep(0.02)
        except Exception:
            log("leaving failed: " + traceback.format_exc())
        self._windows["main"].destroy()

    def _around(self, sid: str, lid: str) -> str:
        """What a line of a record is about, for translating it again: the topic, and the lines said before it."""
        before = [l.shown for l in takewhile(lambda l: l.id != lid, self._records.lines(sid))][-6:]
        return "\n".join(c for c in (self._settings.get("liveTopic"), before and "Said just before: " + " ".join(before)) if c)

    def corrections(self) -> list:
        return self._corrections.items

    def delete_correction(self, cid: str) -> bool:
        self._corrections.delete(cid)
        return True

    def restore_correction(self, fix: dict) -> bool:
        self._corrections.restore(fix)
        return True

    def clear_history(self) -> bool:
        self._history.clear()
        return True

    def history_items(self) -> list:
        return self._history.items

    # Live ------------------------------------------------------------------------------------

    def start_live(self, source: str, src: str, tgt: str, path: str | None = None) -> dict:
        with self._starting:  # pressed twice while Whisper was still loading
            if self._live:
                return {"error": "Sudah sedang mendengarkan."}
            self._engines.wait("asr")
            if not self._engines.recognizer or not (self._engines.translator or self._engines.reasoner):
                return {"error": "Pendengar atau penerjemah belum siap. Cek tab Model."}
            from .live import LiveSession
            self._live = LiveSession(self._engines.recognizer, self._engines.translator, self._records, source, src, tgt,
                                    self._live_event, wav_path=path, wav_speed=1.0, reasoner=self._engines.reasoner,
                                    hints=self._hints, candidates=self._settings.get("liveLangs"), style=self._style,
                                    corrections=self._corrections)
            try:
                sid = self._live.start()
            except Exception as e:
                self._live = None
                return {"error": str(e)}
            threading.Thread(target=self._make_room, args=(self._live,), daemon=True).start()
        log(f"live started {source} {src}->{tgt} {sid}")
        return {"sid": sid}

    def _make_room(self, live) -> None:
        self._engines.listen()
        live.reasoner = self._engines.reasoner  # read per line, so the next one already goes to it

    def _hints(self) -> tuple[str, str]:
        """The meeting's topic and the word list, read per line so edits apply mid-meeting."""
        return self._settings.get("liveTopic"), self._settings.get("words")

    def _style(self) -> str:
        """Sehari-hari or Formal (reason.STYLES): how Penalar's translations read, text and live alike."""
        return self._settings.get("style")

    def _live_event(self, event: dict) -> None:
        if event.get("type") == "device":
            log(f"live device {'switched to ' if event.get('switched') else ''}{event.get('name')}")
        if event.get("type") in ("error", "file-done"):
            if event.get("type") == "error":
                log("live: " + event.get("message", ""))
            threading.Thread(target=self.stop_live, daemon=True).start()
        self._emit(event)

    def stop_live(self) -> dict:
        live, self._live = self._live, None
        if live:
            self._unfinished.append(live)
            try:
                live.stop()
            finally:
                self._unfinished.remove(live)
            threading.Thread(target=self._engines.rest, daemon=True).start()
            log(f"live stopped {live.sid} lines={live.lines}")
            return {"sid": live.sid, "lines": live.lines}
        return {}

    def set_live_target(self, tgt: str) -> bool:
        if self._live:
            self._live.set_target(tgt)
        return True

    def translate_file(self, src: str, tgt: str) -> dict:
        """Picks an audio or video file and translates it whole (Whisper reads any format through FFmpeg)."""
        import webview
        self._engines.wait("asr")
        if not self._engines.recognizer or not (self._engines.translator or self._engines.reasoner):
            return {"error": "Pendengar atau penerjemah belum siap. Cek tab Model."}
        picked = self._windows["main"].create_file_dialog(
            webview.FileDialog.OPEN, file_types=("Audio dan video (*.wav;*.mp3;*.m4a;*.mp4;*.mkv;*.webm;*.ogg;*.flac;*.aac)", "Semua berkas (*.*)"))
        if not picked:
            return {"cancelled": True}
        path = picked[0]
        threading.Thread(target=self._transcribe_file, args=(path, src, tgt), daemon=True).start()
        return {"path": path, "name": os.path.basename(path)}

    def _transcribe_file(self, path: str, src: str, tgt: str) -> None:
        from .core import TranscriptLine
        from .live import interpret
        recent: list = []
        session = self._records.begin()
        sid = session.id
        self._records.rename(sid, os.path.splitext(os.path.basename(path))[0])
        self._emit({"type": "started", "sid": sid, "source": "file", "name": os.path.basename(path)})
        count = 0
        try:
            self._engines.listen()
            rec, tr, rs = self._engines.recognizer, self._engines.translator, self._engines.reasoner
            from faster_whisper import decode_audio
            audio = decode_audio(path, sampling_rate=16000)
            with rec._gate:
                if src == "auto":
                    # As live: the language is chosen among the ones the user expects, from the first minute.
                    picked, _ = rec._choose(audio[:60 * 16000], self._settings.get("liveLangs"))
                    lang = picked or "en"
                else:
                    lang = src
                segments, info = rec.model.transcribe(audio, language=languages.get(lang).whisper, beam_size=5,
                                                      vad_filter=True, condition_on_previous_text=False)
                total = float(info.duration or 0) or 1.0
                for s in segments:
                    text = s.text.strip()
                    if not text or s.avg_logprob < -1.4 or not speech.plausible(text, lang):
                        continue
                    count += 1
                    line = TranscriptLine(id=f"h1-{count}", t=round(s.start, 2), speaker="them", src=text, dst=None,
                                          srcLang=lang, dstLang=tgt)
                    note = interpret(line, rs, tr, recent, self._hints(), log, beam=4, style=self._style(), corrections=self._corrections)
                    self._records.append(sid, line)
                    self._emit({"type": "line", "sid": sid, "id": line.id, "t": line.t, "src": line.shown, "dst": line.dst,
                                "srcLang": lang, "dstLang": tgt, "note": note,
                                "fixes": [[f.from_, f.to] for f in line.fixes or []], **self._corrections.mark(line)})
                    self._emit({"type": "file-progress", "value": min(1.0, s.end / total)})
            self._emit({"type": "file-progress", "value": 1.0})
        except Exception as e:
            log("file failed: " + traceback.format_exc())
            self._emit({"type": "error", "message": f"Berkas tidak bisa dibaca: {e}"})
        finally:
            self._records.end(sid)
            self._emit({"type": "stopped", "sid": sid, "lines": count})
            self._engines.rest()

    # Records -------------------------------------------------------------------------------

    def _title(self, s) -> str:
        """Cicada names a record in Chinese (会议 11月25日 18:06); here it is in the app's language
        (Bahasa aplikasi) unless renamed, so an export reads the same as the window."""
        if s.renamed:
            return s.title
        return record_title(s.startedAt.astimezone(), self._settings.get("uiLang"))

    def sessions(self) -> list:
        out = []
        for s in sorted(self._records.all(), key=lambda s: s.startedAt, reverse=True):
            first = s.lines[0] if s.lines else None
            out.append({"id": s.id, "title": self._title(s), "startedAt": s.startedAt.isoformat(),
                        "seconds": round(s.duration), "lines": len(s.lines),
                        "langs": sorted({l.srcLang for l in s.lines if l.srcLang}),
                        "preview": (first.dst or first.shown) if first else ""})
        return out

    def session(self, sid: str) -> dict:
        s = self._records.get(sid)
        if not s:
            return {"error": "Rekaman tidak ditemukan."}
        return {"id": s.id, "title": self._title(s), "startedAt": s.startedAt.isoformat(),
                "lines": [{"id": l.id, "t": l.t, "src": l.shown, "dst": l.dst, "srcLang": l.srcLang, "dstLang": l.dstLang,
                           **self._corrections.mark(l)} for l in self._records.lines(sid)]}

    def delete_session(self, sid: str) -> bool:
        """Only from the record's own Delete button, after the page asked."""
        self._records.delete(sid)
        log(f"record deleted {sid}")
        return True

    def export_session(self, sid: str, fmt: str) -> dict:
        import webview
        s = self._records.get(sid)
        if not s:
            return {"error": "Rekaman tidak ditemukan."}
        lines = self._records.lines(sid)
        ext = {"txt": "txt", "srt": "srt", "md": "md"}.get(fmt, "txt")
        body = export.as_srt(lines) if ext == "srt" else export.as_markdown(self._title(s), lines) if ext == "md" else export.as_text(self._title(s), lines)
        picked = self._windows["main"].create_file_dialog(webview.FileDialog.SAVE, save_filename=f"{s.id}.{ext}")
        if not picked:
            return {"cancelled": True}
        target = picked if isinstance(picked, str) else picked[0]
        with open(target, "w", encoding="utf-8") as f:
            f.write(body)
        return {"path": target}

    # Models ----------------------------------------------------------------------------------

    def download(self, model_id: str) -> dict:
        if self._downloading:
            return {"error": "Satu unduhan sedang berjalan."}
        self._downloading = model_id
        self._download_cancel.clear()
        threading.Thread(target=self._download, args=(model_id,), daemon=True).start()
        return {"started": model_id}

    def _download(self, model_id: str) -> None:
        last = [0.0]

        def progress(done, total):
            now = time.monotonic()
            if now - last[0] > 0.25 or done >= total:
                last[0] = now
                self._emit({"type": "download", "id": model_id, "done": done, "total": total})
        try:
            if model_id == catalog.GPU["id"]:
                catalog.download_gpu(progress, self._download_cancel.is_set)
                catalog.use_gpu_libraries()
            else:
                catalog.download(model_id, progress, self._download_cancel.is_set)
            log(f"downloaded {model_id}")
            self._emit({"type": "download-done", "id": model_id})
            kind = "gpu" if model_id == catalog.GPU["id"] else catalog.BY_ID[model_id].kind
            if not self._live:
                if kind == "gpu":
                    self._engines.load()
                elif kind == "llm" and self._settings.get("llmModel") == model_id:
                    self._engines.load(("llm", "mt"))
                elif self._settings.get({"mt": "mtModel", "asr": "asrModel", "llm": "llmModel"}[kind]) == model_id:
                    self._engines.load((kind,))
        except InterruptedError:
            self._emit({"type": "download-failed", "id": model_id, "message": "Unduhan dibatalkan."})
        except Exception as e:
            log(f"download {model_id} failed: {traceback.format_exc()}")
            self._emit({"type": "download-failed", "id": model_id, "message": f"Unduhan gagal: {e}"})
        finally:
            self._downloading = None

    def cancel_download(self) -> bool:
        self._download_cancel.set()
        return True

    def remove_model(self, model_id: str) -> dict:
        in_use = model_id in (self._settings.get("mtModel"), self._settings.get("asrModel"))
        if model_id == self._settings.get("llmModel") and (self._engines.reasoner or "llm" in self._engines._coming):
            in_use = True
        if in_use:
            return {"error": "Model ini sedang dipakai. Pilih model lain dulu."}
        catalog.remove(model_id)
        return {"models": catalog.status(), "gpuInstalled": catalog.gpu_installed()}

    def models(self) -> dict:
        return {"models": catalog.status(), "gpuInstalled": catalog.gpu_installed(), "engines": self._engines.state()}

    def open_data_folder(self) -> bool:
        os.startfile(paths.data())  # noqa: S606 - the user's own folder in Explorer
        return True

    # Floating subtitles ----------------------------------------------------------------------

    OVERLAY_SIZE = (980, 118)

    def overlay(self, show: bool) -> bool:
        """The subtitle bar exists only while it is on: pywebview's hidden windows came back on their own
        in testing, so it is made when turned on and closed when turned off."""
        import webview
        w = self._windows.pop("overlay", None)
        if w:
            w.destroy()
        if show:
            width, height = self.OVERLAY_SIZE
            bar = webview.create_window(
                "Subtitle Senada", url=os.path.join(paths.UI, "overlay.html"), js_api=self, width=width, height=height,
                frameless=True, easy_drag=True, on_top=True, focus=False, background_color="#1D1A4A")
            bar.events.shown += lambda: (_place_at_bottom(bar), _mark_window(bar))
            self._windows["overlay"] = bar
        self._settings.update({"overlay": bool(show)})
        self._emit({"type": "overlay-state", "on": bool(show)})
        return True


def _place_at_bottom(window) -> None:
    """Puts the subtitle bar low and centred in the screen's work area, in physical pixels straight
    through Win32: pywebview's x/y and its screen sizes disagree on display scaling (at 150% the bar
    landed below the screen)."""
    import ctypes
    from ctypes import wintypes
    try:
        hwnd = window.native.Handle.ToInt64()
    except Exception:
        return
    user32 = ctypes.windll.user32
    work = wintypes.RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)  # SPI_GETWORKAREA
    rect = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    x = work.left + (work.right - work.left - w) // 2
    y = work.bottom - h - (work.bottom - work.top) // 12
    # HWND_TOPMOST, SWP_NOSIZE | SWP_NOACTIVATE
    user32.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-1), x, y, 0, 0, 0x0001 | 0x0010)


def _on_screen() -> bool:
    import ctypes
    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = ctypes.c_void_p
    return bool(user32.IsWindowVisible(ctypes.c_void_p(user32.FindWindowW(None, "Senada"))))


def _first_instance(name: str = "Local\\SenadaSingleInstance") -> bool:
    """One Senada at a time: a second copy loads the models onto the GPU again, and two of them
    overflowing 6 GB of video memory made each sentence take 35 s instead of 0.3 s in testing.
    One that was closed and is still saving has no window to look for: this one opens once it is done."""
    import ctypes
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    until = time.monotonic() + FINISHING
    while True:
        handle = kernel32.CreateMutexW(None, False, name)
        if kernel32.GetLastError() != 183:  # ERROR_ALREADY_EXISTS
            _first_instance.handle = handle
            return True
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        if _on_screen() or time.monotonic() > until:
            return False
        time.sleep(0.1)


def _own_taskbar_button() -> None:
    """The app runs inside pythonw.exe, so Windows would group it with every other Python window
    under Python's icon. Its own id (the one setup's shortcut carries) gives it its own button."""
    import ctypes
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(paths.APP_ID)


def _mark_window(window) -> None:
    """Puts Senada's app id on the window itself (System.AppUserModel.ID). Docks that name a window by
    the program running it see pythonw.exe and show Python's logo; with the id on the window they can
    find Senada's shortcut, its name and its icon instead. The process-wide id above does not reach them."""
    import ctypes
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("bytes", ctypes.c_ubyte * 16)]

    class PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]

    class PROPVARIANT(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_ushort), ("pad", ctypes.c_ushort * 3), ("value", ctypes.c_void_p),
                    ("pad2", ctypes.c_void_p)]

    def guid(text: str) -> GUID:
        g = GUID()
        g.bytes[:] = uuid.UUID(text).bytes_le
        return g

    try:
        hwnd = window.native.Handle.ToInt64()
        ctypes.windll.ole32.CoInitialize(None)  # pywebview runs event handlers on their own threads
        store = ctypes.c_void_p()
        shell32 = ctypes.windll.shell32
        shell32.SHGetPropertyStoreForWindow.argtypes = [wintypes.HWND, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        iid = guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99")  # IPropertyStore
        if shell32.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(iid), ctypes.byref(store)) != 0:
            return
        vtable = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        set_value = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY),
                                       ctypes.POINTER(PROPVARIANT))(vtable[6])
        commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtable[7])
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
        key = PROPERTYKEY(guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), 5)  # PKEY_AppUserModel_ID
        text = ctypes.create_unicode_buffer(paths.APP_ID)
        value = PROPVARIANT(31, (0, 0, 0), ctypes.cast(text, ctypes.c_void_p), None)  # VT_LPWSTR
        try:
            set_value(store, ctypes.byref(key), ctypes.byref(value))
            commit(store)
        finally:
            release(store)
    except Exception as e:  # a missing id only costs the dock icon
        log(f"window id not set: {e}")


def main() -> None:
    import ctypes
    import webview

    if not _first_instance():
        ctypes.windll.user32.MessageBoxW(None, "Senada sudah terbuka. Cari jendelanya di taskbar.", "Senada", 0x40)
        return
    _own_taskbar_button()
    api = Api()
    log(f"start {__version__}")
    main_window = webview.create_window(
        "Senada", url=os.path.join(paths.UI, "index.html"), js_api=api,
        width=1180, height=800, min_size=(820, 620), background_color="#F6F5FB", text_select=True)
    api._windows = {"main": main_window}

    def started():
        api._start_engines()
        if api._settings.get("overlay"):
            api.overlay(True)

    main_window.events.closing += api._closing
    main_window.events.shown += lambda: _mark_window(main_window)
    storage = os.path.join(paths.data(), "webview")
    _fresh_ui(storage)
    webview.start(started, gui="edgechromium", private_mode=False, icon=paths.ICON,
                  storage_path=storage, debug=os.environ.get("SENADA_DEBUG") == "1")
