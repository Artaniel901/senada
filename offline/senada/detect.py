"""Guesses the language of typed text with no model: the script settles most (Hangul, kana, Thai…);
for Latin, Cyrillic and Arabic script the commonest words of each language decide (words.tsv)."""
from __future__ import annotations

import math
import os
import re
import unicodedata

_SCRIPTS = [
    ("ko", re.compile(r"[가-힯ᄀ-ᇿ㄰-㆏]")),
    ("ja", re.compile(r"[぀-ヿ]")),
    ("th", re.compile(r"[฀-๿]")),
    ("lo", re.compile(r"[຀-໿]")),
    ("km", re.compile(r"[ក-៿]")),
    ("my", re.compile(r"[က-႟]")),
    ("he", re.compile(r"[֐-׿]")),
    ("el", re.compile(r"[Ͱ-Ͽ]")),
    ("ka", re.compile(r"[Ⴀ-ჿ]")),
    ("hy", re.compile(r"[԰-֏]")),
    ("hi", re.compile(r"[ऀ-ॿ]")),
    ("bn", re.compile(r"[ঀ-৿]")),
    ("ta", re.compile(r"[஀-௿]")),
    ("te", re.compile(r"[ఀ-౿]")),
    ("si", re.compile(r"[඀-෿]")),
    ("gu", re.compile(r"[઀-૿]")),
    ("pa", re.compile(r"[਀-੿]")),
    ("kn", re.compile(r"[ಀ-೿]")),
    ("ml", re.compile(r"[ഀ-ൿ]")),
    ("or", re.compile(r"[଀-୿]")),
    ("bo", re.compile(r"[ༀ-࿿]")),
    ("sat", re.compile(r"[᱐-᱿]")),
    ("tzm", re.compile(r"[ⴰ-⵿]")),
    ("am", re.compile(r"[ሀ-፿]")),
]
_HAN = re.compile(r"[一-鿿]")
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")
_ARABIC = re.compile(r"[؀-ۿ]")
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)

_FAMILY = {"cyrillic": ("ru", "uk"), "arabic": ("ar", "fa", "ur")}
# Malay shares most of its words with Indonesian, the likelier of the two here: only these make a text Malay.
_MALAY = """mahu kerana bahawa sahaja bercakap selepas sepatutnya inggeris sesiapa epal doktor soalan jepun bilakah
krismas kenderaan korang takde syarikat universiti kualiti aktiviti stesen tayar""".split()
_RARE = math.log(1e-5)  # how common a word is that a language's list doesn't have
_CLEAR = 4.0  # the best language must be e^4 times likelier than the next to be sure of it
_KNOWN = 0.34  # and have this share of the words: Swedish or Czech, without a list, have a few words of others


def _load() -> dict[str, dict[str, float]]:
    """{language: {word: log of how common it is}}. A word's place in words.tsv says how common (Zipf's law)."""
    lists = {}
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "words.tsv"), encoding="utf-8") as f:
        for row in f:
            if not row.startswith("#"):
                lang, words = row.rstrip("\n").split("\t")
                lists[lang] = {w: math.log(0.1 / (place + 2)) for place, w in enumerate(words.split())}
    lists["id"].update(dict.fromkeys(_MALAY, min(lists["id"].values())))
    return lists


_LISTS = _load()


def detect(text: str) -> str | None:
    return guess(text)[0]


def guess(text: str) -> tuple[str | None, bool]:
    """The language, and whether that is sure. If not, someone who knows languages should be asked."""
    text = unicodedata.normalize("NFC", text or "")
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 2:
        return None, True
    n = len(letters)
    for lang, rx in _SCRIPTS:
        if len(rx.findall(text)) / n > 0.2:
            return lang, True
    if len(_HAN.findall(text)) / n > 0.3:
        return "zh", True
    words = [w.lower() for w in _WORD.findall(text)]
    if len(_CYRILLIC.findall(text)) / n > 0.4:
        lang, sure = _by_words(words, _FAMILY["cyrillic"])
        return lang or "ru", sure
    if len(_ARABIC.findall(text)) / n > 0.4:
        lang, sure = _by_words(words, _FAMILY["arabic"])
        return lang or "ar", sure
    return _by_words(words, [l for l in _LISTS if l not in _FAMILY["cyrillic"] + _FAMILY["arabic"]])


def _by_words(words: list[str], langs) -> tuple[str | None, bool]:
    lists = {l: _LISTS[l] for l in langs}

    def known(w):
        return any(w in l for l in lists.values())
    # "harganya", "videonya": an ending only Indonesian and Malay have. The few others ("kanya") are in their lists.
    words = ["nya" if w.endswith("nya") and not known(w) else w for w in words]
    common = [w for w in words if known(w)]
    if not common:
        return None, False
    score = {lang: sum(l.get(w, _RARE) for w in common) for lang, l in lists.items()}
    best, second = sorted(score, key=score.get, reverse=True)[:2]
    # One word is never enough: "bro" and "air" are Indonesian and something else.
    sure = score[best] - score[second] >= _CLEAR and sum(w in lists[best] for w in words) >= max(2, _KNOWN * len(words))
    if best == "id" and any(w in _MALAY for w in words):
        best = "ms"
    return best, sure
