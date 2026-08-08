"""Voice activity detection: the local gate in front of the network.

A state machine over fixed-size PCM frames. It decides one thing -- when an
utterance has ended -- and that decision is the only thing that sends a prompt to
an agent. No button, no Enter key (ADR-0003).

The gate is local rather than delegated to ElevenLabs' server-side VAD because a
round trip cannot feed a vu-meter, cannot cut barge-in playback instantly, and
would mean uploading a room's silence all day.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class VoiceState(StrEnum):
    """Where the speaker is in an utterance."""

    SILENCE = "silence"
    SPEECH = "speech"
    TRAILING = "trailing"  # speech stopped, waiting to see if it resumes


class VadEvent(StrEnum):
    """What the state machine wants the rest of the system to do."""

    STARTED = "started"  # speech began: arm the UI, cut any TTS playback
    COMMIT = "commit"  # utterance finished: send it
    DISCARDED = "discarded"  # too short to be a prompt; a cough, a door


class VadStrategy(Protocol):
    """Voice/silence decision for one frame.

    A protocol so ``webrtcvad`` can be swapped for Silero without touching the
    state machine, should noise robustness ever become a measured problem.
    """

    def is_speech(self, frame: bytes, sample_rate: int) -> bool: ...


class EnergyVad:
    """RMS threshold fallback, used when ``webrtcvad`` is not installed.

    Deliberately crude: it keeps ``jarvis listen`` usable in a quiet room without
    a compiled dependency, and it makes the state machine testable with synthetic
    audio. It is not a substitute for a real VAD in a noisy one.
    """

    def __init__(self, threshold: float = 0.02) -> None:
        self._threshold = threshold

    def is_speech(self, frame: bytes, sample_rate: int) -> bool:
        return rms(frame) >= self._threshold


def rms(frame: bytes) -> float:
    """Root mean square of 16-bit little-endian PCM, normalised to 0..1.

    Used for the vu-meter as well as the fallback VAD, so it lives here rather
    than in the capture layer: both callers want the same number.
    """
    if len(frame) < 2:
        return 0.0
    total = 0
    for index in range(0, len(frame) - 1, 2):
        sample = int.from_bytes(frame[index : index + 2], "little", signed=True)
        total += sample * sample
    return math.sqrt(total / (len(frame) // 2)) / 32768.0


class NoiseFloor:
    """Adaptive estimate of the room's ambient level, gating quiet frames.

    The whole gate is only as good as its notion of "quiet", and that notion is
    a room property the code cannot know in advance. The floor is the low
    percentile of recent levels: a room's hum is always present -- between words
    as much as anywhere -- so the quiet end of the window is the room, and real
    speech can never raise it, because loud frames are not the quiet end of
    anything.

    Two guards keep the estimate honest:

    *A cap during the warm-up.* A frame louder than plausible room noise is a
    voice or a door, and with only a handful of frames the "quiet end" is
    whatever happened to arrive first -- one opening sentence could become the
    room. The cap lapses once a full window has gone by, because an absolute
    cap that never lapses kills the estimate in precisely the loud room it
    exists for: measured at 0.28--0.40 ambient, every frame was rejected, the
    window stayed empty and the floor stayed 0.0 forever.

    *A window, not an all-time low.* A room that gets noisier is followed once
    the old quiet ages out.
    """

    def __init__(
        self,
        *,
        margin: float = 0.02,
        window_frames: int = 300,
        cap: float = 0.10,
    ) -> None:
        # ``margin`` is headroom over the floor before a frame is let through:
        # a frame has to be clearly above the room to be worth asking a VAD
        # about. 300 frames is 6 s at 20 ms. The cap matches the vu-meter's
        # measured scale -- speech at a normal distance sits around 0.1--0.2.
        self._margin = margin
        self._window_frames = window_frames
        self._cap = cap
        self._levels: deque[float] = deque()
        self._floor = 0.0
        self._seen = 0

    @property
    def level(self) -> float:
        return self._floor

    def observe(self, level: float) -> None:
        self._seen += 1
        if level > self._cap and self._seen <= self._window_frames:
            # Warm-up only. Past a full window the percentile is protection
            # enough, and a room louder than the cap has to be learnable --
            # otherwise the floor stays 0.0 for the whole session.
            return
        self._levels.append(level)
        if len(self._levels) > self._window_frames:
            self._levels.popleft()
        ordered = sorted(self._levels)
        # The 10th percentile: the level the room spends a tenth of its time
        # below. A single loud frame cannot reach it; a constant hum sits on it.
        self._floor = ordered[max(0, len(ordered) // 10 - 1)]

    def blocks(self, level: float) -> bool:
        """Whether a frame at ``level`` is too quiet to be speech."""
        return level < self._floor + self._margin


def load_strategy(aggressiveness: int = 2) -> VadStrategy:
    """Return ``webrtcvad`` if available, else the energy fallback.

    Degrading rather than raising: a missing optional dependency should cost
    accuracy, not the whole session.
    """
    try:
        import webrtcvad
    except ImportError:
        return EnergyVad()

    return _WebrtcVad(webrtcvad.Vad(aggressiveness))


class _WebrtcVad:
    """Thin adapter, so the third-party object never leaks into the machine."""

    def __init__(self, vad: object) -> None:
        self._vad = vad

    def is_speech(self, frame: bytes, sample_rate: int) -> bool:
        try:
            return bool(self._vad.is_speech(frame, sample_rate))  # type: ignore[attr-defined]
        except Exception:
            # webrtcvad rejects frames that are not exactly 10/20/30 ms. A short
            # final frame at end of stream is normal, not an error.
            return False


@dataclass(frozen=True, slots=True)
class VadSettings:
    """Timings, in milliseconds, converted to frame counts on use."""

    frame_ms: int = 20
    sample_rate: int = 16_000
    # Silence that ends an utterance. Under ~400 ms, normal pauses between
    # clauses cut a sentence in half and send it as two prompts.
    silence_ms: int = 700
    # Speech shorter than this never becomes a prompt.
    min_speech_ms: int = 250
    # Consecutive speech frames needed to leave SILENCE. A single frame of
    # noise must not open an utterance, or a fan clicking becomes a prompt.
    onset_ms: int = 40
    # Speech frames tolerated inside TRAILING without resetting the silence
    # clock. A burst of noise mid-pause must not keep a finished sentence open
    # for another silence window.
    trailing_tolerance_ms: int = 40

    @property
    def frame_bytes(self) -> int:
        """Bytes in one frame: 16-bit mono at ``sample_rate``."""
        return int(self.sample_rate * self.frame_ms / 1000) * 2

    @property
    def silence_frames(self) -> int:
        return max(1, round(self.silence_ms / self.frame_ms))

    @property
    def min_speech_frames(self) -> int:
        return max(1, round(self.min_speech_ms / self.frame_ms))

    @property
    def onset_frames(self) -> int:
        return max(1, round(self.onset_ms / self.frame_ms))

    @property
    def trailing_tolerance_frames(self) -> int:
        return max(0, round(self.trailing_tolerance_ms / self.frame_ms))


class VadMachine:
    """``SILENCE -> SPEECH -> TRAILING -> COMMIT``, one frame at a time.

    Pure and synchronous: it holds no audio device, no task and no clock, taking
    time from the frames it is given. That is what lets the whole gate be tested
    on synthetic PCM with no hardware.

    A frame that resumes speech during TRAILING returns to SPEECH rather than
    committing, which is the difference between hearing one sentence and hearing
    each of its clauses as a separate prompt.

    Both transitions carry hysteresis, because a noisy room makes a single frame
    untrustworthy in either direction: SPEECH needs several consecutive frames,
    and once TRAILING has started, a few stray frames of noise no longer reopen
    the sentence -- only sustained speech does.

    A noise floor completes the picture: frames below the room's ambient level
    are never even shown to the strategy. A constant hum that one VAD reads as
    intermittent speech would otherwise keep the machine in SPEECH no matter
    what the transitions say.
    """

    def __init__(
        self,
        settings: VadSettings | None = None,
        strategy: VadStrategy | None = None,
        *,
        noise_floor: bool = True,
    ) -> None:
        self._settings = settings or VadSettings()
        self._strategy = strategy or load_strategy()
        self._floor = NoiseFloor() if noise_floor else None
        self._state = VoiceState.SILENCE
        self._speech_frames = 0
        self._silence_frames = 0
        self._onset_frames = 0
        self._resume_frames = 0

    @property
    def state(self) -> VoiceState:
        return self._state

    @property
    def settings(self) -> VadSettings:
        return self._settings

    def push(self, frame: bytes) -> Iterator[VadEvent]:
        """Feed one frame, yielding whatever it decided.

        Yields at most two events, and only ever on a transition: STARTED when
        speech begins, then COMMIT or DISCARDED when it ends.
        """
        level = rms(frame)
        if self._floor is not None:
            # Every frame feeds the floor: the machine cannot decide what to
            # learn from before it knows the room, and a room that never falls
            # silent would otherwise starve the estimator.
            self._floor.observe(level)
        if self._floor is not None and self._floor.blocks(level):
            speaking = False
        else:
            speaking = self._strategy.is_speech(frame, self._settings.sample_rate)

        if self._state is VoiceState.SILENCE:
            if speaking:
                self._onset_frames += 1
                if self._onset_frames >= self._settings.onset_frames:
                    self._state = VoiceState.SPEECH
                    self._speech_frames = self._onset_frames
                    self._onset_frames = 0
                    yield VadEvent.STARTED
            else:
                self._onset_frames = 0
            return

        if self._state is VoiceState.SPEECH:
            if speaking:
                self._speech_frames += 1
            else:
                self._state = VoiceState.TRAILING
                self._silence_frames = 1
                self._resume_frames = 0
            return

        # TRAILING
        if speaking:
            # A stray noisy frame must not reopen the sentence: tolerate up to
            # the configured run of them before treating it as real speech. The
            # silence clock keeps its place meanwhile.
            self._resume_frames += 1
            if self._resume_frames > self._settings.trailing_tolerance_frames:
                self._state = VoiceState.SPEECH
                self._speech_frames += self._resume_frames
                self._resume_frames = 0
                self._silence_frames = 0
            return

        self._resume_frames = 0
        self._silence_frames += 1
        if self._silence_frames >= self._settings.silence_frames:
            yield self._finish()

    def flush(self) -> Iterator[VadEvent]:
        """End the utterance now, as ``Ctrl+S`` or a closing stream does."""
        if self._state is not VoiceState.SILENCE:
            yield self._finish()

    def _finish(self) -> VadEvent:
        long_enough = self._speech_frames >= self._settings.min_speech_frames
        self._state = VoiceState.SILENCE
        self._speech_frames = 0
        self._silence_frames = 0
        self._onset_frames = 0
        self._resume_frames = 0
        return VadEvent.COMMIT if long_enough else VadEvent.DISCARDED
