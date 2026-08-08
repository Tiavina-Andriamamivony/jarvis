"""The VAD state machine, on synthetic PCM. No microphone, no network.

The machine takes its time from the frames it is given, so a whole conversation
can be replayed deterministically in microseconds.
"""

from __future__ import annotations

import math
import struct

import pytest

from jarvis.voice.vad import (
    EnergyVad,
    NoiseFloor,
    VadEvent,
    VadMachine,
    VadSettings,
    VoiceState,
    rms,
)

SETTINGS = VadSettings(frame_ms=20, sample_rate=16_000, silence_ms=200, min_speech_ms=100)
SAMPLES = SETTINGS.frame_bytes // 2


def tone(amplitude: float = 0.4) -> bytes:
    """One frame of a sine wave, loud enough to read as speech."""
    peak = int(amplitude * 32767)
    return struct.pack(
        f"<{SAMPLES}h",
        *(
            int(peak * math.sin(2 * math.pi * 440 * n / SETTINGS.sample_rate))
            for n in range(SAMPLES)
        ),
    )


def quiet() -> bytes:
    return b"\x00\x00" * SAMPLES


def machine() -> VadMachine:
    # The energy strategy keeps the test about the state machine rather than
    # about webrtcvad's opinion of a sine wave.
    return VadMachine(SETTINGS, EnergyVad(threshold=0.02))


def feed(vad: VadMachine, frames: list[bytes]) -> list[VadEvent]:
    return [event for frame in frames for event in vad.push(frame)]


class AlwaysSpeech:
    """A VAD that never met a frame it did not like: isolates the floor."""

    def is_speech(self, frame: bytes, sample_rate: int) -> bool:
        return True


def test_silence_alone_never_commits() -> None:
    vad = machine()
    assert feed(vad, [quiet()] * 50) == []
    assert vad.state is VoiceState.SILENCE


def test_speech_then_silence_commits_once() -> None:
    vad = machine()
    events = feed(vad, [tone()] * 10 + [quiet()] * 20)
    assert events == [VadEvent.STARTED, VadEvent.COMMIT]
    assert vad.state is VoiceState.SILENCE


def test_a_single_noise_frame_does_not_start_an_utterance() -> None:
    """One frame classified as speech must not open one: a fan click would."""
    vad = machine()
    assert feed(vad, [quiet()] * 5 + [tone()] * 1 + [quiet()] * 30) == []
    assert vad.state is VoiceState.SILENCE


def test_onset_needs_consecutive_frames_not_a_total() -> None:
    """Alternating noise must never accumulate into an utterance."""
    vad = machine()
    assert feed(vad, [tone(), quiet()] * 20) == []
    assert vad.state is VoiceState.SILENCE


def test_a_noise_burst_mid_pause_does_not_reset_the_silence_clock() -> None:
    """The whole point of trailing tolerance: a stray frame of noise must not
    keep a finished sentence open for another silence window.

    8 quiet frames then a noisy one then 3 more: the 8 already counted. Without
    the tolerance the noise would send the machine back to SPEECH and the 3
    trailing frames would not reach the threshold.
    """
    vad = machine()
    frames = [tone()] * 10 + [quiet()] * 8 + [tone()] * 1 + [quiet()] * 3
    assert feed(vad, frames) == [VadEvent.STARTED, VadEvent.COMMIT]


def test_sustained_resumption_after_a_pause_reopens_the_sentence() -> None:
    """A pause short of the threshold followed by real speech is one sentence;
    the resumed speech must not be committed by the pre-pause silence."""
    vad = machine()
    frames = [tone()] * 10 + [quiet()] * 6 + [tone()] * 10 + [quiet()] * 5
    assert feed(vad, frames) == [VadEvent.STARTED]
    assert vad.state is VoiceState.TRAILING


def test_a_pause_mid_sentence_does_not_split_it() -> None:
    """The whole point of trailing silence: one sentence, one prompt.

    Below the silence threshold the speaker is still speaking, so resuming must
    return to SPEECH rather than commit a half-sentence.
    """
    vad = machine()
    frames = [tone()] * 10 + [quiet()] * 5 + [tone()] * 10 + [quiet()] * 20
    assert feed(vad, frames) == [VadEvent.STARTED, VadEvent.COMMIT]


def test_a_cough_is_discarded_not_sent() -> None:
    vad = machine()
    # 2 frames = 40 ms, under the 100 ms floor.
    events = feed(vad, [tone()] * 2 + [quiet()] * 20)
    assert events == [VadEvent.STARTED, VadEvent.DISCARDED]


def test_speech_still_running_has_not_committed() -> None:
    vad = machine()
    assert feed(vad, [tone()] * 30) == [VadEvent.STARTED]
    assert vad.state is VoiceState.SPEECH


def test_flush_ends_the_utterance_now() -> None:
    """Ctrl+S and a closing stream both need to end a turn without waiting."""
    vad = machine()
    feed(vad, [tone()] * 10)
    assert list(vad.flush()) == [VadEvent.COMMIT]
    assert vad.state is VoiceState.SILENCE
    # Nothing left to flush.
    assert list(vad.flush()) == []


def test_two_utterances_in_a_row() -> None:
    vad = machine()
    frames = [tone()] * 10 + [quiet()] * 20 + [tone()] * 10 + [quiet()] * 20
    assert feed(vad, frames) == [
        VadEvent.STARTED,
        VadEvent.COMMIT,
        VadEvent.STARTED,
        VadEvent.COMMIT,
    ]


def test_frame_geometry_matches_the_configured_timings() -> None:
    settings = VadSettings(frame_ms=20, sample_rate=16_000, silence_ms=700)
    assert settings.frame_bytes == 640  # 320 samples * 2 bytes
    assert settings.silence_frames == 35
    assert settings.onset_frames == 2
    assert settings.trailing_tolerance_frames == 2


def test_rms_reads_zero_on_silence_and_scales_with_volume() -> None:
    assert rms(quiet()) == 0.0
    assert rms(tone(0.8)) > rms(tone(0.2)) > 0.0
    # Short or empty buffers must not divide by zero.
    assert rms(b"") == 0.0


# -- noise floor ------------------------------------------------------------- #


def test_noise_floor_follows_the_room_and_ignores_a_loud_frame() -> None:
    floor = NoiseFloor(window_frames=10, margin=0.02)
    for _ in range(10):
        floor.observe(0.05)
    assert floor.level == pytest.approx(0.05)
    assert floor.blocks(0.04)
    assert not floor.blocks(0.09)
    # A loud frame is above the cap: never learned, never gated.
    floor.observe(0.3)
    assert floor.level == pytest.approx(0.05)


def test_noise_floor_keeps_a_steady_hum_from_triggering() -> None:
    """A room that never falls below its hum must not open an utterance."""
    vad = VadMachine(SETTINGS, AlwaysSpeech(), noise_floor=True)
    assert feed(vad, [tone(0.1)] * 60) == []  # RMS ~0.07: the hum
    assert vad.state is VoiceState.SILENCE


def test_the_same_hum_triggers_without_the_floor() -> None:
    """Isolates the floor: with it off, the 'speech' is all there is."""
    vad = VadMachine(SETTINGS, AlwaysSpeech(), noise_floor=False)
    assert feed(vad, [tone(0.1)] * 60) == [VadEvent.STARTED]


def test_a_room_louder_than_the_cap_is_still_learned() -> None:
    """Measured at 0.28--0.40 ambient, an absolute cap left the floor at 0.0."""
    floor = NoiseFloor(window_frames=10, margin=0.02, cap=0.10)
    for _ in range(10):
        floor.observe(0.30)  # the warm-up rejects all of it
    assert floor.level == 0.0

    for _ in range(10):
        floor.observe(0.30)
    assert floor.level == pytest.approx(0.30)
    assert floor.blocks(0.31)


def test_a_loud_voice_still_crosses_the_floor() -> None:
    vad = VadMachine(SETTINGS, AlwaysSpeech(), noise_floor=True)
    assert feed(vad, [tone(0.4)] * 10) == [VadEvent.STARTED]
