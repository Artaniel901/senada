"""Settings, the text-translation history and the user's corrections, as small JSON files in data/ (written
through a temp file and a rename, so a crash never leaves half a file)."""
from __future__ import annotations

import copy
import json
import os
import re
import secrets
import threading
import time
import unicodedata

from . import catalog, paths

DEFAULTS = {
    "mtModel": catalog.DEFAULT["mt"],
    "asrModel": catalog.DEFAULT["asr"],
    "llmModel": catalog.DEFAULT["llm"],
    "reasoning": True,  # Penalar translates when its model is downloaded; NLLB when this is off
    "uiLang": "id",  # the window's own language: id | en | ko (ui/i18n.js)
    "style": "casual",  # casual (Sehari-hari) | formal: how Penalar's translations read (reason.STYLES)
    "thinkDeep": False,  # text tab: let Penalar think before answering (slower, for hard sentences)
    "textContext": "",  # text tab: what the text is about
    "liveTopic": "",  # live: what the meeting is about
    "words": "",  # names and terms, one per line: spelled this way in every translation
    "slang": "",  # the user's own slang, one per line `word = meaning`, on top of senada/slang/ (slang.py)
    "device": "auto",  # auto | cpu
    "textSrc": "auto",
    "textTgt": "ko",
    "liveSource": "system",  # system | mic
    "liveSrc": "auto",
    "liveLangs": ["id", "ko", "en"],  # what "auto" chooses from while listening (speech.py, asr.py)
    "liveTgt": "id",
    "overlay": False,
    "overlaySize": 28,
    "translateAsYouType": True,
    "keepHistory": True,
}
HISTORY_MAX = 200


def _read(path: str, fallback):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return fallback


def _write(path: str, value, to_disk: bool = False) -> None:
    """`to_disk`: not only handed to Windows but on the disk, so it outlives a power cut (some ms)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=1)
        if to_disk:
            f.flush()
            os.fsync(f.fileno())
    os.replace(tmp, path)


class Settings:
    def __init__(self):
        self.path = os.path.join(paths.data(), "settings.json")
        self._gate = threading.Lock()
        saved = _read(self.path, {})
        self.values = {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}

    def get(self, key: str):
        return self.values[key]

    def update(self, patch: dict) -> dict:
        with self._gate:
            for k, v in patch.items():
                if k in DEFAULTS and isinstance(v, type(DEFAULTS[k])):
                    self.values[k] = v
            _write(self.path, self.values)
            return dict(self.values)


class History:
    def __init__(self):
        self.path = os.path.join(paths.data(), "history.json")
        self._gate = threading.Lock()
        self.items: list = _read(self.path, [])

    def add(self, src: str, tgt: str, text: str, out: str) -> dict:
        item = {"at": time.time(), "src": src, "tgt": tgt, "text": text, "out": out}
        with self._gate:
            # Typing as you go would leave every prefix; keep only the latest of a growing text.
            if self.items and (text.startswith(self.items[0]["text"]) or self.items[0]["text"].startswith(text)) \
                    and self.items[0]["tgt"] == tgt and time.time() - self.items[0]["at"] < 120:
                self.items[0] = item
            else:
                self.items.insert(0, item)
            del self.items[HISTORY_MAX:]
            _write(self.path, self.items)
        return item

    def correct(self, tgt: str, text: str, out: str) -> None:
        """The user corrected this text's translation: the list shows theirs."""
        with self._gate:
            for item in self.items:
                if item["tgt"] == tgt and item["text"].strip() == text:
                    item["out"] = out
            _write(self.path, self.items)

    def clear(self) -> None:
        with self._gate:
            self.items = []
            _write(self.path, self.items)


_NO_SPACES = re.compile(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff]")  # Thai to Khmer, kana, Han
_HANGUL = re.compile(r"[가-힣]")


def _stems(text: str) -> set[str]:
    """The words of a text without their endings, to compare it with another ("sambelnya", "sambel"). Where a
    language writes no spaces, every two characters."""
    out = set()
    # \w leaves out the vowel signs of Hindi and its like: every word fell apart into single letters.
    for w in "".join(ch if ch.isalnum() or unicodedata.category(ch)[0] == "M" else " " for ch in text.lower()).split():
        if _NO_SPACES.search(w):
            out.update(w[i:i + 2] for i in range(max(1, len(w) - 1)))
        else:
            out.add(w[:2] if _HANGUL.match(w) else w[:5])
    return out


class Corrections:
    """What the user said a translation should have been. Theirs, so nothing here drops one but their own Delete.

    A correction: `text` as the page showed it and `out`, the right translation. `meaning`: what they said they
    meant, if Senada translated again with that. `said`: what was really said, where a line was misheard, and
    `heard` what Whisper made of it, where the page showed something else."""

    FIELDS = ("id", "src", "tgt", "text", "out", "meaning", "said", "heard")

    def __init__(self):
        self.path = os.path.join(paths.data(), "corrections.json")
        self._gate = threading.Lock()
        rows = []
        try:
            with open(self.path, encoding="utf-8") as f:
                rows = json.load(f)
        except FileNotFoundError:
            pass
        except ValueError:  # half a file: put aside, the next correction would write over it
            os.replace(self.path, self.path + ".broken")
        self.items: list = [c for c in map(self._whole, rows if isinstance(rows, list) else []) if c["text"] and c["out"]]

    def _whole(self, row) -> dict:
        """A correction with all its fields, whatever the file or the page hands over."""
        row = row if isinstance(row, dict) else {}
        at = row.get("at")
        return {**{k: row[k] if isinstance(row.get(k), str) else "" for k in self.FIELDS}, "at": at if isinstance(at, (int, float)) else 0}

    def keep(self, src: str, tgt: str, text: str, out: str, meaning: str = "", said: str = "", heard: str = "") -> None:
        """The newest first; an earlier one for the same text goes."""
        text, said = text.strip(), said.strip()
        with self._gate:
            # One that was typed goes when its text is what was really said, not when Whisper wrote it by mistake.
            old = [c for c in self.items if c["tgt"] == tgt and
                   (c["said"] == text or (c["text"], c["said"]) == (text, said) if c["said"] else c["text"] == (said or text))]
            for c in old:  # what Whisper made of these words still leads to them, however often they are corrected
                heard = heard or c["heard"] or (c["text"] if c["said"] == text else "")
            at = max(time.time(), self.items[0]["at"] + 0.001 if self.items else 0)  # never two at one moment: restore() sorts by it
            new = {"id": secrets.token_hex(6), "at": at, "src": src, "tgt": tgt, "text": text, "out": out.strip(),
                   "meaning": meaning.strip(), "said": said, "heard": heard.strip()}
            self._save([new, *(c for c in self.items if c not in old)])

    def find(self, text: str, tgt: str, heard: bool = False) -> dict | None:
        """The correction for exactly this text. `heard`: Whisper wrote it, so what it misheard before counts as well.
        For a typed "kucing" it does not: the user means a cat, even if a line that said "kunci" was once heard so."""
        text = text.strip()
        return next((c for c in self.items if text and c["tgt"] == tgt and
                     (text == (c["said"] or c["text"]) or heard and text in (c["text"], c["heard"]))), None)

    def mark(self, line) -> dict:
        """For the pencil beside a line of a record: whether its translation is the user's, and the meaning they gave."""
        c = self.find(line.shown, line.dstLang)
        theirs = bool(c) and c["out"] == (line.dst or line.shown)
        return {"corrected": theirs, "meaning": c["meaning"] if theirs else ""}

    def but(self, text: str, tgt: str) -> "Corrections":
        """All except the one for this text, for when it is corrected once more: that one was wrong."""
        rest, old = copy.copy(self), self.find(text, tgt)
        rest.items = [c for c in self.items if c is not old]
        return rest

    def similar(self, text: str, src: str, tgt: str, most: int = 4) -> list[dict]:
        """Corrections with at least half of their words in this text, the closest first."""
        here, found = _stems(text), []
        for c in self.items:
            now = c["said"] or c["text"]
            if (c["src"], c["tgt"]) == (src, tgt) and len(now) <= 300:
                stems = _stems(now)
                share = len(stems & here) / max(1, len(stems))
                if share >= 0.5:
                    found.append((share, len(stems), c))
        return [c for *_, c in sorted(found, key=lambda f: f[:2], reverse=True)[:most]]

    def delete(self, cid: str) -> None:
        with self._gate:
            self._save([c for c in self.items if c["id"] != cid])

    def restore(self, row) -> None:
        """A deleted one, back in its place."""
        back = self._whole(row)
        with self._gate:
            self._save(sorted([back, *(c for c in self.items if c["id"] != back["id"])], key=lambda c: c["at"], reverse=True))

    def _save(self, items: list) -> None:
        _write(self.path, items, to_disk=True)
        self.items = items  # a new list: whoever is reading the old one goes on with it
