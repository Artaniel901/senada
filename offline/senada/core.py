"""The parts of upstream Cicada used as they are, from its Linux port's standard-library engine:
the loudness segmenter (same numbers on every Cicada platform), the WAV reader, and the meeting
record format and store (records stay readable by Cicada itself)."""
import threading

from . import paths

paths.use_cicada_core()

from cicada.core.audio import RATE, Wav  # noqa: E402
from cicada.core.models import LineFix, Session, TranscriptLine  # noqa: E402
from cicada.core.roommic import VoiceGate  # noqa: E402
from cicada.core.segmenter import Segment, Segmenter  # noqa: E402
from cicada.core import session_store  # noqa: E402
from cicada.core.support import Paths  # noqa: E402


class SessionStore(session_store.SessionStore):
    """Cicada's, but one thread at a time writes. Its timer and a correction could save one record at the same moment,
    through the same session.json.tmp, and leave a mix of both."""

    def __init__(self):
        self._writing = threading.RLock()
        super().__init__()

    def flush(self) -> None:
        with self._writing:
            super().flush()


__all__ = ["RATE", "Wav", "LineFix", "Session", "TranscriptLine", "Segment", "Segmenter", "SessionStore", "Paths", "VoiceGate"]
