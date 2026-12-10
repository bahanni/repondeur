"""Capture de l'audio du PC (WASAPI loopback) + découpage en phrases (VAD).

L'audio est capturé en 16 kHz sur les canaux du périphérique, puis converti en
mono pour Gemini. WASAPI peut produire du son corrompu avec une capture mono.
"""

from __future__ import annotations

import io
import math
import threading
import wave
import warnings
from collections import deque
from dataclasses import dataclass
from typing import Callable

import numpy as np
import soundcard as sc

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME = SAMPLE_RATE * FRAME_MS // 1000  # 480 échantillons

DEFAULT_OUTPUT = "__default_output__"  # = sortie audio par défaut de Windows
DEFAULT_INPUT = "__default_input__"    # = micro par défaut de Windows

# soundcard émet un avertissement à chaque petite coupure du flux : inutile ici.
warnings.filterwarnings("ignore", message="data discontinuity")


@dataclass
class Device:
    id: str
    label: str


def list_devices() -> list[Device]:
    """Sources disponibles : sorties audio (loopback = audio du PC) puis micros."""
    devices = [Device(DEFAULT_OUTPUT, "🔊 PC audio (default output)")]
    try:
        mics = sc.all_microphones(include_loopback=True)
    except Exception:
        return devices
    for m in mics:
        if m.isloopback:
            devices.append(Device(m.id, f"🔊 {m.name}"))
    for m in mics:
        if not m.isloopback:
            devices.append(Device(m.id, f"🎤 {m.name}"))
    return devices


def list_inputs() -> list[Device]:
    """Micros seulement (pas de loopback) : la voix de l'utilisateur, utilisée comme CONTEXTE."""
    devices = [Device(DEFAULT_INPUT, "🎤 Default microphone")]
    try:
        for m in sc.all_microphones(include_loopback=False):
            devices.append(Device(m.id, f"🎤 {m.name}"))
    except Exception:
        pass
    return devices


def _resolve(device_id: str):
    if device_id == DEFAULT_OUTPUT:
        return sc.get_microphone(id=sc.default_speaker().id, include_loopback=True)
    if device_id == DEFAULT_INPUT:
        return sc.default_microphone()
    return sc.get_microphone(id=device_id, include_loopback=True)


def encode(samples: np.ndarray) -> tuple[bytes, str]:
    """Audio prêt à envoyer : OGG Opus (~10× plus léger que le WAV, donc envoyé plus vite ;
    mesuré : 1,10 s contre 1,21 s en médiane, sans les pics à 6 s). WAV si l'encodage échoue."""
    try:
        import soundfile as sf

        buf = io.BytesIO()
        sf.write(buf, np.clip(samples, -1.0, 1.0), SAMPLE_RATE, format="OGG", subtype="OPUS")
        return buf.getvalue(), "audio/ogg"
    except Exception:
        return to_wav(samples), "audio/wav"


def to_wav(samples: np.ndarray) -> bytes:
    """float32 [-1, 1] -> WAV PCM 16 bits mono."""
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class Segmenter:
    """Détection de parole par énergie, avec plancher de bruit adaptatif.

    Un segment commence quand le niveau dépasse le seuil et se termine après
    `silence_ms` de « silence ». Les segments trop courts (bruits, clics) sont ignorés.

    « Silence » = retour au niveau du bruit de fond, pas forcément silence total : le bruit de
    fond est mesuré EN PERMANENCE (même pendant la parole) comme le niveau bas des dernières
    secondes. Avant, il n'était mis à jour que sous le seuil : avec un bruit de fond au-dessus
    de -45 dB (appel bruité, ventilateur, musique douce), la phrase n'était jamais envoyée.
    """

    FLOOR_WINDOW_S = 6.0     # historique utilisé pour estimer le bruit de fond
    FLOOR_PERCENTILE = 10    # le bruit de fond = les 10 % de trames les plus calmes
    SPEECH_MARGIN_DB = 10.0  # la voix doit dépasser le bruit de fond d'au moins 10 dB
    LONG_SPEECH_S = 6.0      # après 6 s de parole, une pause plus courte suffit pour envoyer

    def __init__(
        self,
        threshold_db: float = -45.0,
        silence_ms: int = 700,
        min_speech_ms: int = 400,
        max_segment_s: float = 15.0,
        preroll_ms: int = 300,
    ):
        self.threshold_db = threshold_db
        self.silence_frames = max(1, silence_ms // FRAME_MS)
        self.min_speech_frames = max(1, min_speech_ms // FRAME_MS)
        self.max_frames = int(max_segment_s * 1000 / FRAME_MS)
        self.preroll: deque[np.ndarray] = deque(maxlen=max(1, preroll_ms // FRAME_MS))
        self.noise_floor = -70.0
        self._levels: deque[float] = deque(maxlen=int(self.FLOOR_WINDOW_S * 1000 / FRAME_MS))
        self._reset()

    def _reset(self):
        self.active = False
        self.buf: list[np.ndarray] = []
        self.trigger = 0
        self.speech = 0
        self.silence = 0

    def threshold(self) -> float:
        return max(self.threshold_db, self.noise_floor + self.SPEECH_MARGIN_DB)

    def _update_floor(self, db: float):
        self._levels.append(max(-90.0, db))
        if len(self._levels) < 15:
            return
        target = float(np.percentile(self._levels, self.FLOOR_PERCENTILE))
        # descend vite (le bruit s'arrête), monte doucement (ne pas confondre voix et bruit)
        self.noise_floor = target if target < self.noise_floor else self.noise_floor + 0.05 * (target - self.noise_floor)

    def _silence_needed(self) -> int:
        if self.speech * FRAME_MS >= self.LONG_SPEECH_S * 1000:
            return max(10, int(self.silence_frames * 0.6))  # longue question : pause plus courte
        return self.silence_frames

    def _emit(self, min_speech_frames: int | None = None) -> np.ndarray | None:
        seg = None
        minimum = self.min_speech_frames if min_speech_frames is None else min_speech_frames
        if self.speech >= minimum:
            # on garde ~200 ms de silence final, le reste est inutile
            keep = len(self.buf) - max(0, self.silence - 200 // FRAME_MS)
            seg = np.concatenate(self.buf[:keep])
        self._reset()
        return seg

    def flush(self) -> np.ndarray | None:
        """Force la fin du segment en cours (bouton « Envoyer maintenant »)."""
        if not self.active:
            return None
        self.silence = 0
        # Un envoi explicite doit aussi accepter une question très courte (« Why? »).
        return self._emit(min_speech_frames=2)

    def feed(self, frame: np.ndarray, db: float) -> np.ndarray | None:
        self._update_floor(db)
        thr = self.threshold()
        if not self.active:
            self.preroll.append(frame)
            if db > thr:
                self.trigger += 1
                if self.trigger >= 2:  # 60 ms au-dessus du seuil -> parole
                    self.active = True
                    self.buf = list(self.preroll)
                    self.preroll.clear()
                    self.speech = self.trigger
                    self.silence = 0
            else:
                self.trigger = 0
            return None

        self.buf.append(frame)
        if db > thr - 3.0:  # hystérésis : on tolère les syllabes plus faibles
            self.speech += 1
            self.silence = 0
        else:
            self.silence += 1

        if self.silence >= self._silence_needed():
            return self._emit()
        if len(self.buf) >= self.max_frames:
            self.silence = 0
            return self._emit()
        return None


class AudioListener(threading.Thread):
    """Thread de capture. Appelle `on_segment(np.ndarray)` à chaque phrase."""

    def __init__(
        self,
        device_id: str,
        on_segment: Callable[[np.ndarray], None],
        on_level: Callable[[float, bool], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_stream: Callable[[str, np.ndarray | None], None] | None = None,
        on_flush: Callable[[], None] | None = None,
        **vad_params,
    ):
        super().__init__(daemon=True, name="AudioListener")
        self.device_id = device_id
        self.on_segment = on_segment
        self.on_level = on_level
        self.on_error = on_error
        # mode Live : ("start", début + pré-enregistrement) puis ("frame", trame)… puis ("end", None)
        self.on_stream = on_stream
        # appelé après un « Send » (force_flush), une fois la phrase en cours terminée (mode manuel)
        self.on_flush = on_flush
        self.segmenter = Segmenter(**vad_params)
        self._stop_evt = threading.Event()
        self._flush_evt = threading.Event()

    def stop(self):
        self._stop_evt.set()

    def force_flush(self):
        self._flush_evt.set()

    def process(self, frame: np.ndarray, n: int = 0):
        """Traite une trame de 30 ms (séparé de run() pour pouvoir le tester avec des fichiers)."""
        rms = float(np.sqrt(np.mean(frame * frame))) if frame.size else 0.0
        db = 20.0 * math.log10(rms + 1e-9)

        was_active = self.segmenter.active
        seg = self.segmenter.feed(frame, db)
        flushed = self._flush_evt.is_set()
        if flushed:
            self._flush_evt.clear()
            seg = seg if seg is not None else self.segmenter.flush()
        if self.on_stream:  # mode Live : la parole part au fil de l'eau
            now_active = self.segmenter.active
            if now_active and not was_active:
                self.on_stream("start", np.concatenate(self.segmenter.buf))
            elif was_active:
                self.on_stream("frame", frame)
                if not now_active:
                    self.on_stream("end", None)
        if seg is not None:
            self.on_segment(seg)
        if flushed and self.on_flush:  # après on_segment : la phrase en cours est déjà comptée
            self.on_flush()

        if self.on_level and n % 2 == 0:  # ~16 mises à jour / s
            self.on_level(db, self.segmenter.active)

    def run(self):
        try:
            source = _resolve(self.device_id)
            # Ne pas forcer channels=1 : bug WASAPI connu de SoundCard. Le tampon
            # plus large limite aussi les discontinuités, sans changer les trames de 30 ms.
            with source.recorder(samplerate=SAMPLE_RATE, channels=source.channels,
                                 blocksize=FRAME * 4) as rec:
                n = 0
                while not self._stop_evt.is_set():
                    data = rec.record(numframes=FRAME)
                    n += 1
                    mono = data.mean(axis=1) if data.ndim > 1 else data
                    self.process(mono.astype(np.float32), n)
        except Exception as exc:  # périphérique débranché, accès refusé, ...
            if self.on_error:
                self.on_error(f"Audio capture: {exc}")
