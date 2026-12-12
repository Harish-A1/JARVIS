"""Split a streamed LLM reply into speakable sentences.

TTS starts on the first complete sentence while the LLM keeps generating; on a bandwidth-bound
CPU this is the single biggest win for time-to-first-audio.
"""

from __future__ import annotations

import re

_BOUNDARY = re.compile(r"[.!?…]+[\"')\]]*\s+|\n+")
_ABBREVIATIONS = frozenset({"mr", "mrs", "ms", "dr", "prof", "st", "vs", "etc", "e.g", "i.e", "jr", "sr", "no"})
_SOFT_BREAK = re.compile(r"[,;:]\s+")


class SentenceChunker:
    """``first_min_chars`` / ``first_soft_chars`` (optional) make the *first* chunk of a reply
    short: tiny sentences ("Hello.") are emitted on their own, and once ``first_soft_chars``
    characters have arrived without a sentence end, the text is cut at the first clause boundary
    (comma, semicolon, colon). Speech then starts after a handful of tokens; later chunks stay
    sentence-sized because they are synthesised while earlier audio plays."""

    def __init__(self, min_chars: int = 12, max_chars: int = 220,
                 first_min_chars: int | None = None, first_soft_chars: int | None = None):
        self.min_chars = min_chars
        self.max_chars = max_chars
        self.first_min_chars = first_min_chars
        self.first_soft_chars = first_soft_chars
        self._buf = ""
        self._emitted = 0

    def feed(self, text: str) -> list[str]:
        """Add streamed text; return any sentences that are now complete."""
        self._buf += text
        out: list[str] = []
        while True:
            cut = self._find_cut()
            if cut is None:
                break
            sentence, self._buf = self._buf[:cut].strip(), self._buf[cut:]
            if sentence:
                out.append(sentence)
                self._emitted += 1
        return out

    def flush(self) -> list[str]:
        """End of stream: return whatever is left."""
        rest, self._buf = self._buf.strip(), ""
        return [rest] if rest else []

    def _find_cut(self) -> int | None:
        buf = self._buf
        first = self._emitted == 0
        min_chars = self.first_min_chars if first and self.first_min_chars is not None else self.min_chars
        for m in _BOUNDARY.finditer(buf):
            end = m.end()
            if len(buf[:end].strip()) < min_chars:
                continue  # too short to be worth a TTS call; merge with the next sentence
            if m.group().startswith(".") and self._is_abbreviation(buf, m.start()):
                continue
            return end
        if first and self.first_soft_chars is not None and len(buf) >= self.first_soft_chars:
            for m in _SOFT_BREAK.finditer(buf):
                if m.end() >= min(self.first_soft_chars, 16):
                    return m.end()
        if len(buf) > self.max_chars:
            # Run-on text: break at the last clause boundary, else the last space.
            window = buf[: self.max_chars]
            soft = [m.end() for m in _SOFT_BREAK.finditer(window)]
            if soft and soft[-1] >= self.min_chars:
                return soft[-1]
            space = window.rfind(" ")
            return space + 1 if space >= self.min_chars else self.max_chars
        return None

    @staticmethod
    def _is_abbreviation(buf: str, dot: int) -> bool:
        word = re.search(r"([A-Za-z.]+)$", buf[:dot])
        return bool(word) and word.group(1).lower().rstrip(".") in _ABBREVIATIONS


_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL = re.compile(r"https?://\S+")
_MD_CHARS = re.compile(r"[*_`#>|~]+")
_LIST_MARK = re.compile(r"^\s*(?:[-•]|\d+[.)])\s+", re.M)
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
_SPACES = re.compile(r"\s+")


def speakable(text: str) -> str:
    """Make a sentence safe to read aloud: drop markdown, list markers, emoji; shorten URLs.

    The persona asks for plain sentences, but small models still emit markdown now and then.
    The transcript in the UI keeps the original text; only the audio is cleaned.
    """
    text = _MD_LINK.sub(r"\1", text)
    text = _URL.sub("a link", text)
    text = _LIST_MARK.sub("", text)
    text = _MD_CHARS.sub("", text)
    text = _EMOJI.sub("", text)
    return _SPACES.sub(" ", text).strip()
