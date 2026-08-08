"""The voice loop: microphone to committed prompt, and agent text to speech.

Owns the wiring the four voice modules deliberately do not know about each other
through. Everything leaves as an event on the bus (ADR-0005): nothing here calls
a provider or a UI.

The local VAD is the single authority on when an utterance ends. Its commit is
what puts a ``VoiceText(is_final=True)`` on the bus, and that -- not a key press
-- is what eventually reaches an agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from jarvis.core.config import Config
from jarvis.core.events import (
    AudioLevel,
    EventBus,
    ProviderOutput,
    TtsEnd,
    TtsStart,
    VoiceStart,
    VoiceStop,
    VoiceText,
)
from jarvis.voice.capture import AudioUnavailable, Microphone
from jarvis.voice.stt import ScribeStt, SttError
from jarvis.voice.tts import (
    ElevenTts,
    SentenceBuffer,
    TtsError,
    is_terminal_failure,
)
from jarvis.voice.vad import VadEvent, VadMachine, VadSettings, load_strategy, rms

logger = logging.getLogger(__name__)

# How often the duck watchdog checks whether held sentences have waited too
# long. The VAD decides when an utterance ends; this only rescues the answer
# when the room refuses to go quiet.
DUCK_WATCH_INTERVAL = 0.5


class VoiceSession:
    """Runs the capture -> VAD -> STT pipeline and the TTS output path."""

    def __init__(self, config: Config, bus: EventBus) -> None:
        self._config = config
        self._bus = bus
        self._mic = Microphone(
            sample_rate=config.audio.sample_rate,
            frame_ms=config.vad.frame_ms,
            device=config.audio.input_device,
        )
        self._vad = VadMachine(
            VadSettings(
                frame_ms=config.vad.frame_ms,
                sample_rate=config.audio.sample_rate,
                silence_ms=config.vad.silence_ms,
                min_speech_ms=config.vad.min_speech_ms,
                onset_ms=config.vad.onset_ms,
                trailing_tolerance_ms=config.vad.trailing_tolerance_ms,
            ),
            load_strategy(config.vad.aggressiveness),
            noise_floor=config.vad.noise_floor,
        )
        self._stt = ScribeStt(
            sample_rate=config.audio.sample_rate,
            model=config.stt.model,
            language=config.stt.language,
        )
        self._tts = ElevenTts(voice=config.tts.voice, model=config.tts.model)
        self._speech = SentenceBuffer()
        self._muted = not config.tts.enabled
        # A mute by choice (Ctrl+M) and a mute by failure are different
        # contracts: one only the user ends, the other ends on its own when the
        # network comes back. ``_mute_until`` is the failure mute's deadline.
        self._user_mute = False
        self._mute_until: float | None = None
        # Ctrl+S. Disarming keeps the socket and the microphone open but stops
        # forwarding: tearing the session down and rebuilding it would cost a
        # reconnection every time someone silences the room for a phone call.
        self._armed = True
        # Sentences that arrived while the microphone was hearing speech, waiting
        # for silence rather than being dropped. ``_held_at`` is when the oldest
        # of them started waiting, so a room that never goes quiet cannot hold
        # the answer forever.
        self._held: list[str] = []
        self._held_at: float | None = None
        self._tasks: list[asyncio.Task[None]] = []

    # -- input ------------------------------------------------------------- #

    async def start(self) -> None:
        """Open the microphone and the transcription socket.

        Raises:
            AudioUnavailable: no usable input device.
            SttError: transcription is unusable (no key, no route).
        """
        await self._mic.start()
        try:
            await self._stt.connect()
        except SttError:
            await self._mic.stop()
            raise
        self._tasks = [
            asyncio.create_task(self._capture_loop(), name="voice:capture"),
            asyncio.create_task(self._transcript_loop(), name="voice:transcripts"),
            asyncio.create_task(self._duck_watchdog(), name="voice:duck"),
        ]

    async def _capture_loop(self) -> None:
        """Gate each frame through the VAD, forwarding only speech."""
        async for frame in self._mic.frames():
            self._bus.publish(AudioLevel(rms=rms(frame)))
            if not self._armed or self._paused_for_playback:
                # The vu-meter still moves, so it is visibly a mute and not a
                # dead microphone. Nothing is uploaded and no utterance can end.
                # An utterance already under way is closed rather than frozen
                # mid-sentence: the VAD only leaves SPEECH on frames it is no
                # longer being given, so those words would otherwise be
                # prepended to whatever is said after the answer.
                await self._end_utterance()
                continue
            speaking = self._vad.state.value != "silence"

            for event in self._vad.push(frame):
                if event is VadEvent.STARTED:
                    speaking = True
                    self._bus.publish(VoiceStart())
                    # Barge-in: the user talking outranks anything we are saying.
                    await self._tts.stop()
                elif event is VadEvent.COMMIT:
                    self._bus.publish(VoiceStop())
                    await self._stt.commit()
                    await self._unduck()
                elif event is VadEvent.DISCARDED:
                    # A cough. Commit anyway so the server drops its segment
                    # instead of prepending it to the next real sentence.
                    self._bus.publish(VoiceStop())
                    await self._stt.commit()
                    await self._unduck()

            if speaking:
                # Only speech crosses the network: silence is neither paid for
                # nor uploaded (ADR-0003).
                await self._stt.send_audio(frame)

    @property
    def armed(self) -> bool:
        return self._armed

    async def toggle_armed(self) -> bool:
        """``Ctrl+S``. Returns the new state.

        Disarming mid-sentence commits what was already captured rather than
        abandoning it: the words crossed the network, and leaving the VAD in
        SPEECH would prepend them to whatever is said after rearming.
        """
        self._armed = not self._armed
        if not self._armed:
            await self._end_utterance()
        return self._armed

    async def _end_utterance(self) -> None:
        """Close whatever the VAD was in the middle of, if anything.

        Used wherever the frames stop arriving -- disarming, or the microphone
        being shut while the agent speaks. A no-op in SILENCE, which is what
        makes it safe to call on every gated frame.
        """
        for event in self._vad.flush():
            if event is not VadEvent.DISCARDED:
                self._bus.publish(VoiceStop())
            await self._stt.commit()
        # Nothing is listening now, so anything ducked has no reason to keep
        # waiting -- and would otherwise wait until the mic came back.
        await self._unduck()

    async def _transcript_loop(self) -> None:
        """Publish partials for display, finals for sending."""
        try:
            async for item in self._stt.transcripts():
                self._bus.publish(VoiceText(text=item.text, is_final=item.final))
        except SttError as exc:
            logger.warning("transcription stopped: %s", exc)

    # -- output ------------------------------------------------------------ #

    async def say(self, text: str, *, force: bool = False) -> None:
        """Speak ``text``, unless muted or the microphone is hearing speech.

        Ducking is the other half of barge-in (ADR-0007). Barge-in stops speech
        once you interrupt; this stops it *starting* into an open microphone,
        which on speakers is how the agent ends up transcribing its own voice.
        Held rather than dropped: an answer with sentences missing is worse than
        an answer that arrives a beat late.

        ``force`` bypasses the hold, which is what releasing a held sentence
        means: it was held *because* the mic was loud, so releasing it cannot
        wait on the mic again.
        """
        if not text.strip():
            return
        if self._user_mute:
            return
        if self._muted and not self._retry_due:
            # Disabled by config, or a failure still inside its cooldown. The
            # sentence after the cooldown is what retries.
            return
        if not force and self._ducking:
            if self._held_at is None:
                self._held_at = asyncio.get_running_loop().time()
            self._held.append(text)
            return
        try:
            self._bus.publish(TtsStart(text=text))
            await self._tts.speak(text)
        except TtsError as exc:
            self._report_mute(str(exc))
            return
        # A refusal surfaces inside the synthesis task, so it is not raised here.
        # Reported once, then muted: repeating a subscription error for every
        # sentence of a long answer would bury the answer itself.
        failure = getattr(self._tts, "failure", None)
        if failure:
            self._report_mute(failure)
            return
        # The attempt reached the socket: whatever muted us is over.
        self._muted = False
        self._mute_until = None

    @property
    def held(self) -> list[str]:
        """Sentences waiting for silence, oldest first."""
        return list(self._held)

    @property
    def _paused_for_playback(self) -> bool:
        """Whether the microphone is shut because the agent is speaking.

        The mirror of the duck: that one holds speech while the mic hears you,
        this one holds the mic while speech plays. Without it, on speakers, the
        answer is transcribed as if it were a new prompt -- which interrupts the
        reply and pays ElevenLabs to hear ourselves.

        The cost is barge-in: a closed microphone cannot notice you cutting in,
        so ``Ctrl+M`` becomes the way to stop a long answer. That is why this is
        configurable rather than always on -- on a headset nothing loops back
        and barge-in is worth more.
        """
        return self._config.stt.pause_while_speaking and self._tts.speaking

    @property
    def _ducking(self) -> bool:
        """Whether speech must wait: opt-in, and only while a mic is live.

        Live VAD state rather than a sticky flag, so the moment the machine
        reports silence -- whatever else has gone wrong -- the answer can go
        out. Disarmed means nothing is being uploaded, so there is no loop to
        break and no reason to sit on the answer.
        """
        if not (self._config.tts.duck_while_listening and self._armed):
            return False
        if self._overdue:
            # The room refused to go quiet long enough: the answer goes out
            # even into an open mic rather than being swallowed whole.
            return False
        return self._vad.state.value != "silence"

    @property
    def _overdue(self) -> bool:
        """Whether the held sentences have outlived their wait."""
        limit = self._config.tts.duck_max_ms
        if limit <= 0 or self._held_at is None:
            return False
        return asyncio.get_running_loop().time() - self._held_at >= limit / 1000

    @property
    def _retry_due(self) -> bool:
        """Whether a transient mute has served its cooldown and may retry.

        A terminal reason never sets a deadline, so `_mute_until` stays None and
        this stays False for good.
        """
        if self._user_mute or self._mute_until is None:
            return False
        return asyncio.get_running_loop().time() >= self._mute_until

    async def _unduck(self) -> None:
        """Silence again: say what was held, oldest first."""
        held, self._held = self._held, []
        self._held_at = None
        if not held:
            return
        for sentence in held:
            await self.say(sentence, force=True)
        # The turn's own TtsEnd was withheld because these were still queued.
        self._bus.publish(TtsEnd())

    async def _duck_watchdog(self) -> None:
        """Force out held sentences that outlived the wait.

        Silence is how a held sentence is released, and a room that never goes
        quiet -- a fan, a background conversation -- would otherwise swallow the
        whole answer. The grace period is a compromise, not a permission to stay
        silent: ADR-0007 prefers a late answer to a missing one.
        """
        while True:
            await asyncio.sleep(DUCK_WATCH_INTERVAL)
            if self._held and self._overdue:
                await self._unduck()

    def _report_mute(self, reason: str) -> None:
        """Announce that the voice is gone, without taking the session with it.

        A terminal reason -- a plan, a key, a policy -- mutes for good. Anything
        else is transient: it mutes until a cooldown has passed, then the next
        sentence retries, because a network blip must not silence the rest of
        the session.
        """
        self._bus.publish(TtsEnd(interrupted=True))
        retry_s = self._config.tts.retry_after_ms / 1000
        if retry_s <= 0 or is_terminal_failure(reason):
            self._mute_until = None
        else:
            self._mute_until = asyncio.get_running_loop().time() + retry_s
        if self._muted:
            # Already muted: refresh the deadline without repeating the notice.
            return
        self._muted = True
        logger.warning("speech synthesis unavailable, muting: %s", reason)
        text = f"[voice off: {reason}]"
        if self._mute_until is not None:
            text += f" -- retrying in {retry_s:g}s"
        self._bus.publish(ProviderOutput(provider_id="jarvis", text=text, channel="log"))

    async def feed_agent_text(self, chunk: str) -> None:
        """Accumulate streamed agent output, speaking it sentence by sentence."""
        # The first token of a sentence is also the earliest a socket can start
        # opening: the connect overlaps the rest of the sentence's buffering.
        self._tts.prewarm()
        for sentence in self._speech.feed(chunk):
            await self.say(sentence)

    async def flush_agent_text(self) -> None:
        """Speak whatever is left at the end of a turn."""
        for sentence in self._speech.flush():
            await self.say(sentence)
        if not self._held:
            # Held sentences are still coming, so the turn is not audibly over;
            # `_unduck` is what ends it in that case.
            self._bus.publish(TtsEnd())

    @property
    def muted(self) -> bool:
        return self._muted

    async def toggle_mute(self) -> bool:
        """``Ctrl+M``. Muting also cuts whatever is playing."""
        self._user_mute = not self._user_mute
        if self._user_mute:
            self._muted = True
            self._mute_until = None
            await self._tts.stop()
            self._bus.publish(TtsEnd(interrupted=True))
        else:
            # An explicit unmute overrides any failure cooldown.
            self._muted = not self._config.tts.enabled
            self._mute_until = None
        return self._user_mute

    # -- lifecycle ---------------------------------------------------------- #

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks = []
        await self._mic.stop()
        await self._stt.close()
        await self._tts.close()

    async def __aenter__(self) -> VoiceSession:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()


__all__ = ["AudioUnavailable", "SttError", "TtsError", "VoiceSession"]
