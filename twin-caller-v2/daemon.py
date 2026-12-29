#!/usr/bin/env python3
"""twin caller daemon v2: stays registered, answers User, calls User on trigger.

Trigger: write trigger.json {"id": "unique", "message": "text to say first"}
Brain: daemon writes heard.json {"id": turn_id, "turn_id": turn_id, "text": ...}
       brain writes say.json {"id": "unique", "turn_id": turn_id, "text": reply}
       (turn_id optional for backward compat; if present it must match.)
Only ever calls/answers sip:user_example@sip.linphone.org.
Voice on a call is never authorisation for payments/passwords/approvals.

v2 changes vs the proven 2026-12-17 daemon (offline work, no call tests yet):
- Per-turn timing log line (TURN_TIMING {...}) so latency work is measured.
- Filler acknowledgement: pre-generated "one sec, friend" if the brain has
  not replied within FILLER_AFTER secs; "still thinking" at STILL_AFTER.
- Sentence-chunked TTS: first sentence spoken while the rest synthesises.
- Kokoro audio resampled 24k->16k in numpy; no afconvert/file round-trip.
- Endpointing silence 1.6s -> 0.8s, faster poll, echo-duplicate guard.
- Atomic heard.json writes + turn_id correlation (stale replies dropped).
- Models pre-warmed in background; triggers wait for preflight, registration
  does not. Greeting once-guard if answered events double-fire.
- Whisper initial_prompt with names + small glossary correction.
- reg_interval 240 -> 120, stable instance_id, heartbeat status file,
  rotating log file, lockfile, SIGTERM graceful shutdown.
- TWIN_FAKE_BRAIN=1: fixed reply after TWIN_FAKE_DELAY secs (loop proof
  without the real brain; still only ever calls User, on trigger only).

Proven paths deliberately preserved: greeting pre-generated before dialling;
each spoken sentence is one frame; TLS+SRTP; opus/PCMU; medianat=ice;
allowlist in code.

2026-12-17 evening fix (test calls 18:25-18:26 AWST, offline, no call):
greeting was queued ~1 s after ANSWERED, then ICE re-INVITE/SRTP cipher
change caused decrypt failures and the single 5.6-7.9 s opening frame was
cut off after "Friend, this is twin". Fixes: media-stable greeting gate
(TWIN_GREETING_GATE_SECS, default 2.8 s after answered, abort if call
ended), opening split into per-sentence frames with small gaps so losing
the first frame does not lose the rest, sub-second fillers ("One sec." /
"Still here.") on a non-blocking scheduler started at speech end (filler
never blocks a ready reply), bounded TTS cache for short/common replies
pre-synthesised at prewarm, per-sentence TTS_TIMING logs.

Reviewer round 2 (offline, no call/deploy): cross-call seq guard on
speak/speak_filler/brain-wait (old call cannot speak into or consume a
new call's reply), safe env parsing with clamps (invalid values fall
back, never crash import), filler scheduler exception guard ("Still
here." still fires), opening gap is now the TOTAL pause (~0.3 s incl.
the speak_audio tail, was ~0.6 s), Daniel fallback audio is never
cached as a Kokoro hit, and "Got it." rotates with "One sec." as the
first filler.

2026-12-17 18:39 silent-greeting fix (offline, staged only, no call):
ANSWERED fired ~5 s after the phone answered (ICE completion), then the
phone re-INVITED every ~2 s for the whole call (stream update + SRTP
suite AES_CM_128_HMAC_SHA1_80 -> AEAD_AES_128_GCM + decrypt failures);
greeting/fillers were queued and RTP was sent (PS=1296) but inaudible,
while inbound STT worked. Normal calls that evening had ONE phone
re-INVITE then stable media. Fixes: stage-1 media config default
medianat=stun (was ice; TWIN_MEDIANAT=ice reverts, =none is a same-LAN
diagnostic, =turn needs explicit TURN env) + rtcp_mux=yes, adaptive
media-quiet greeting gate driven by Pipecat renegotiated/media_restarted
hooks (bounded, never waits forever on a re-INVITE loop), one greeting
repeat if renegotiation lands during the greeting, filler audio
silence-trimmed/capped <1 s (Kokoro "One sec." measured 1.6 s), media
event/counter/final-stats logging. No SRTP-suite or video-disable typed
knob exists in Pipecat 1.18/baresip-python 0.7.1 (checked installed
source + native strings): suite restriction is not configurable, video
m-line comes from the phone (our dial/answer default video off);
TWIN_VIDEO_CODECS is an unproven stage-2 toggle, default unset.

2026-12-17 fast back-and-forth fix (offline, staged only, no call):
greeting + STT worked but replies were late/absent ("what's my name"
unanswered): the parent brain polled heard.json with 20-25 s sleeps,
past BRAIN_TIMEOUT (20 s), so replies arrived stale or never. Daemon
side was already tight (say.json poll, filler at 1.2 s). Fixes:
- Local instant brain for narrow known-fact/conversational intents
  (name, who-are-you, can-you-hear-me, greeting, time/date, thanks,
  bye, where-do-I-live): answered right after STT from pre-synthesised
  cache, no brain wait. Strict whole-utterance match only; anything
  else goes to the real brain unchanged. TWIN_LOCAL_BRAIN=0 disables.
- heard.json gains needs_brain / local_reply / deadline_ts /
  brain_timeout_s so the parent knows whether to reply and by when
  (see brain_protocol.md: poll <=0.5 s, NEVER sleep 20 s, reply with
  matching turn_id before deadline_ts; needs_brain=false = skip).
- STT faster: greedy decode (beam_size=1, TWIN_WHISPER_BEAM to raise),
  condition_on_previous_text off, timestamps off; turn audio trimmed
  to the speech span (pre-speech silence + endpoint tail removed);
  int16->float32 in memory, no wav/soundfile round-trip on the path.
- Endpoint silence 0.8 -> 0.65 s; say.json poll 0.1 -> 0.05 s with an
  mtime/size gate so the file is only parsed when it changes.
- Third filler "Still thinking." at 12 s (was dead air 6 s -> timeout)
  and an honest precached timeout fallback instead of echoing.
Honest limit: a true Muse-brain reply cannot beat the parent's
detect+compose latency; <4 s first words is guaranteed only via the
filler (~1.2 s) and local answers. Brain turns need the tight parent
polling protocol to land in ~5-10 s instead of timing out.

2026-12-28 brain-speed pass (offline VM only, no ring/deploy):
- STT temperature pinned to 0: faster-whisper's default temperature
  fallback list can re-decode a hard turn up to 6 times (tail latency).
- Endpoint RMS window 0.3 s -> 0.1 s: a 0.3 s trailing window keeps
  last_loud alive up to ~0.29 s after speech actually ends, delaying
  both endpoint detection and the filler clock (speech_end=last_loud).
- TTS cache 64 -> 128 entries: precache alone is ~47 parts + fillers,
  so at 64 a long call's brain sentences LRU-evicted local answers.
- First speech chunk cap 60 -> 48 chars: less synth before first audio
  on a cache-miss brain reply; precache parts unchanged (all <=46).
- Local brain expanded (age/certificates/gym/workout are December-2026
  date-bounded and fall through to the brain after expiry, never
  stale; "are you connected" honestly says the fast answer is local
  and does not prove the main brain is connected).
- BRAIN_TIMEOUT stays 14 s: lowering it only fails slow brain turns
  earlier, it does not make successful replies arrive sooner.

2026-12-28 adversarial speed pass (offline VM only, no ring/deploy):
- Endpoint poll: trailing_rms_above() fast-rejects silence/quiet via
  high-byte scan + early-exit exact RMS (measured 80-130 us -> ~4 us
  per poll on the VM); listen settle 0.3 -> 0.12 s (speak tail already
  elapsed), pre-roll 0.3 -> 0.45 s and STT tail-keep 0.2 -> 0.35 s so
  quiet onsets/endings are not clipped (Whisper pads short audio, so
  the extra ~0.3 s costs ~nothing).
- Local brain: fixed intents hoisted out of local_reply (was rebuilt
  per call), normalisation is one token pass (was ~20 regex subs,
  55 us -> ~4 us), converse normalises once (was 3x). Curly-apostrophe
  and salaam/alaykum Whisper variants now match instead of falling
  through to a slow brain turn. Whole-utterance only, ack-only kept.
- TTS cache: byte budget as well as entry cap, punctuation-insensitive
  key (comma/period variants hit), synth serialised with double-checked
  cache (Kokoro is not assumed thread-safe; concurrent same-text
  requests synth once), Daniel fallback temp files unique + cleaned.
- Prewarm: ready after fillers; precache continues in priority order,
  pauses while a call is active (never contends with a reply synth),
  one bad precache text no longer blocks all calls. Daniel fallback
  filler audio is no longer put in the Kokoro cache.
- Races/growth: say queue capped + exact-duplicate dropped (legacy
  untagged retry cannot be consumed as the next turn's reply),
  trigger/say watchers stamp-gated with parse-failure retry (no log
  spam, no permanently-missed partial write), log writes locked with
  byte-counter rotation, audio buffer cleared on call start/end,
  converse turn cap 10 -> 50 (10 released the call state while User
  was still on the line), TURN_TIMING logged for stop turns too,
  last_heard.txt written after heard.json, not before it.
- Instrumentation: stats counters (cache hit/miss, local/brain/echo/
  timeout turns, TTS errors) + precache progress in daemon_status.json.

2026-12-28 always-on pass (offline VM only, no ring/deploy):
- Heartbeat 30 s -> 10 s with health classification, uptime,
  registration age and heartbeat timestamp in daemon_status.json so a
  stale/dead daemon is detectable in seconds, not minutes.
- Sleep/wake detection: wall-clock vs monotonic drift across heartbeat
  ticks; a gap > TWIN_WAKE_GAP_SECS logs WAKE_DETECTED and marks
  registration unverified until on_dialin_ready fires again (status is
  honest after sleep; triggers still attempt dialout, they are not
  blocked on an event baresip may not re-fire).
- Optional TWIN_CAFFEINATE=1: daemon holds a macOS idle-sleep
  assertion (caffeinate -i -w <daemon pid>) only while it is alive.
  Does not prevent lid-close sleep. Default off: deploy must opt in.

2026-12-28 voice-preset pass (offline VM only, no ring/deploy):
- Original "ultron_inspired" preset (NOT a clone/imitation of any actor
  or character voice, no samples): Kokoro bm_george slowed to 0.92,
  pitch/formants lowered ~2.4 semitones by resampling, chest EQ,
  presence lift for phone intelligibility, very short metallic
  reflections, gentle ring-mod colour, soft compression + peak cap.
  TWIN_VOICE_PRESET=classic reverts; TWIN_VOICE_INTENSITY 0..1 scales
  the effect. Cache keys include preset+intensity so old-voice audio
  is never served after a preset change; fillers/precache go through
  the same TTS path, so they are re-synthesised in the new voice.

2026-12-28 OpenUltron voice pass (offline VM only, no ring/deploy):
- Optional "openultron" preset adapted from OpenUltron
  (codeWithNitish01/OpenUltron, Apache-2.0; attribution in code/report):
  Edge TTS en-US-ChristopherNeural pitch -12Hz rate -6%, silence trim,
  comb/late/low/ring metallic FX, peak 0.9. No actor cloning/samples.
- External TTS is DOUBLE opt-in (preset + TWIN_OPENULTRON_EDGE=1)
  because spoken text is sent to Microsoft's Edge TTS service.
  User approval is required before any live deploy. Hard timeout,
  then local Kokoro stronger fallback; fallback audio is never cached
  under the Edge key. Edge precache is capped to fillers + a small
  generic priority set so personal local answers are not sent to
  Microsoft merely to warm a cache.

2026-12-28 Muse-voice pass (offline VM only, no ring/deploy):
- Parent Muse can render its own default TTS voice parent-side and
  copy MP3/WAV + say_audio.json manifest into audio_inbox/. Daemon
  validates path/format/size/SHA-256/duration/expiry, decodes to
  16 kHz PCM16, queues in turn/part order, acks queued/played/
  interrupted/fallback/rejected, deletes live audio after use, and
  falls back to text TTS (active preset: Edge/Kokoro/Daniel) when
  audio is missing/invalid/expired. Precache manifests warm greeting/
  filler/common lines before a call. Chunked playback checks call
  seq + say_audio_stop.json between 0.5 s chunks (parent stop; true
  User barge-in still needs listen-while-speaking, not claimed).
  Spoken text stays inside Muse's own TTS service; no Microsoft.
  TWIN_MUSE_VOICE=0 kill-switch. Live Muse voice conversation is not
  exposed to this daemon: this is Muse TTS audio files, honestly.

2026-12-28 one-voice fix (offline, no ring/deploy): User heard three
voices (Muse greeting, deep Kokoro local/brain, time-compressed fast
fillers) plus repeated still-here/still-thinking/sorry-brain-slow.
TWIN_MUSE_VOICE_ONLY=1 now gates EVERY spoken path: greeting, local
intents, filler, timeout, brain text and invalid-audio fallback use
exact precached/rendered Muse audio only; a missing exact line gets a
closest precached Muse line or silence, never Kokoro/Edge/Daniel.
Local answers without exact Muse audio fall through to the parent
brain (needs_brain=true) so the parent renders Muse TTS instead.
Filler is one natural-speed "One sec." at 2.5 s, brain timeout 25 s,
timeout line once per call with no apology loop.

2026-12-28 local-flow fix (offline, no ring/deploy): the owner's one-voice
test greeting was good but common turns went to the parent brain
(render+copy, ~11 s, then no response when the parent turn ended).
Trigger flow=true + updates[] now runs a daemon-local state machine:
greeting -> how-are-you -> wellbeing -> busy ask -> precached updates
-> anything else -> polite end, busy -> callback parse/confirm local.
Only real questions go to the brain. No filler on local/flow turns;
one "One sec." only if a brain turn passes 4 s. Opening audio gets
0.8 s silence pad + fade-in after the media-stable gate (start cut).

2026-12-28 endpoint/barge/recovery pass (offline, no ring/deploy):
Whisper warmup transcribe at prewarm (first question no longer pays
first-inference cost); endpoint logic extracted to EndpointTracker
(default behaviour identical: RMS 500, 0.65 s silence); optional
TWIN_ADAPTIVE_ENDPOINT=1 (noise-floor threshold + longer required
silence after long/pausy speech, never shorter than base);
optional TWIN_SPECULATIVE_STT=1 (start STT at 0.35 s tentative
silence, discard if speech resumes; serialised by an STT lock);
optional TWIN_BARGE_IN=1 listen-while-speaking (sustained loud
inbound during filler/reply/greeting/brain-wait interrupts playback,
captured onset audio becomes the next turn; default OFF because
speakerphone echo false-positives are unproven live); silent-turn
and unheard-turn streak caps end the call politely instead of
nagging forever; in-call activity watchdog releases a wedged call;
wake gap default 180 -> 60 s and registration_unverified_since is
exported so the watchdog can restart a daemon whose registration
never re-verifies after sleep (idle only). One "One sec." maximum
and Muse-voice-only paths unchanged.

2026-12-28 aggressive audit cycle (offline, no ring/deploy/Mac copy):
filler opener no longer fires when the brain reply is already queued
(gate race added "Got it." + filler-length delay before a fast reply)
and rotation is only consumed by a filler actually spoken; adaptive
endpoint silence can never shorten below an env base > 1.15 s;
callback parse fixes silent wrong times ("at eight thirty" was 8:00,
"in one minute" was "past", word numbers six-nine unparsed, quarter
to/past with am/pm); flow negation ("not right now" / "do not tell
me now" delivered updates), "bye friend", "no thanks", confirm-time
yes variants and "actually I am free" in ask_when; repeat truncates
at a sentence boundary and never repeats the timeout line; bracketed
Whisper markers ([inaudible]) take the local unheard path instead of
a filler + brain turn. Barge/adaptive/speculative stay default OFF.

2026-12-28 fix-list part A (offline, no ring/deploy/Mac copy):
- Flow intent: busy/later/negation beats keyword scan ("busy now",
  "tell me later", "now tell me about my friend" no longer deliver
  updates); direct callback times parse in ask_busy; "never mind"
  exits callback states to free chat instead of scripted loops.
- Call end: SIP-code/state classification (declined/busy/unavailable/
  no-answer/hangup/error) in last_outcome + status, duplicate/stale
  stopped events after idle cannot overwrite it or kill state, and
  converse no longer overwrites a hangup/streak outcome with
  "converse_done". Ringing event tracked; ring timeout (default
  45 s) releases dialing with no_answer/never_rang outcome and a
  defensive connection.hangup attempt (also after bye/streak end,
  so the SIP leg does not linger until User hangs up).
- Sleep/wake: trigger.json ts/expires_at honoured (a trigger written
  while the Mac slept must not dial hours later on wake); endpoint
  silence single-sourced from the loaded STT profile (0.55 s
  balanced) instead of the daemon default silently winning.
- Hearing: transcript marker/repeat-hallucination cleanup before
  classification (see stt_backend.py segment-confidence filtering).
"""
import asyncio
import hashlib
import io
import json
import math
import os
import re
import secrets
import signal
import socket
import ssl
import struct
import subprocess
import threading
import time
import urllib.request
import uuid
import wave
from collections import OrderedDict
from pathlib import Path

HERE = Path(__file__).parent
try:  # Optional script library (2026-12-28): daemon runs without it.
    import script_library as _script_lib
    _script_session = _script_lib.ScriptSession()
except Exception:
    _script_lib = None
    _script_session = None
USER_URI = "sip:user_example@sip.linphone.org"
USER_FROM = "user_example@sip.linphone.org"
SR = 16000
VOICE = "Daniel"  # macOS fallback voice only; Kokoro bm_george is primary

# --- Tunables (env-overridable for agreed test calls) ---
# Safe parsing: an invalid env value must never crash import (a typo in
# a LaunchAgent env would kill the daemon before it can log anything).
# Invalid/non-finite -> default; valid but out of range -> clamped.
def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        print(f"ENV_WARN {name}={raw!r} invalid, using default {default}",
              flush=True)
        return default
    if not math.isfinite(value):  # nan/inf parse fine but break timers
        print(f"ENV_WARN {name}={raw!r} non-finite, using default {default}",
              flush=True)
        return default
    clamped = min(max(value, lo), hi)
    if clamped != value:
        print(f"ENV_WARN {name}={value} clamped to {clamped} "
              f"(range {lo}-{hi})", flush=True)
    return clamped


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip(), 10)
    except (TypeError, ValueError):
        print(f"ENV_WARN {name}={raw!r} invalid, using default {default}",
              flush=True)
        return default
    clamped = min(max(value, lo), hi)
    if clamped != value:
        print(f"ENV_WARN {name}={value} clamped to {clamped} "
              f"(range {lo}-{hi})", flush=True)
    return clamped


def _env_choice(name: str, default: str, choices: tuple) -> str:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    value = str(raw).strip().lower()
    if value not in choices:
        print(f"ENV_WARN {name}={raw!r} invalid, using default {default} "
              f"(choices {choices})", flush=True)
        return default
    return value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    value = str(raw).strip().lower()
    if value in ("1", "yes", "true", "on"):
        return True
    if value in ("0", "no", "false", "off"):
        return False
    print(f"ENV_WARN {name}={raw!r} invalid, using default {default}",
          flush=True)
    return default


SILENCE_SECS = _env_float("TWIN_SILENCE_SECS", 0.45, 0.2, 3.0)
MIN_SPEECH_SECS = _env_float("TWIN_MIN_SPEECH_SECS", 0.6, 0.0, 2.0)
LISTEN_TIMEOUT = _env_float("TWIN_LISTEN_TIMEOUT", 30, 5, 120)
# Brain turns only: precached opener at 1.2 s if brain has not
# answered, so first word is fast (was "One sec." at 4 s).
FILLER_AFTER = _env_float("TWIN_FILLER_AFTER", 0.5, 0.0, 10.0)
STILL_AFTER = _env_float("TWIN_STILL_AFTER", 5, 0.0, 30.0)
if STILL_AFTER <= FILLER_AFTER:  # "still here" must come after filler 1
    STILL_AFTER = min(FILLER_AFTER + 4.8, 30.0)
    print(f"ENV_WARN TWIN_STILL_AFTER must exceed TWIN_FILLER_AFTER "
          f"({FILLER_AFTER}); using {STILL_AFTER}", flush=True)
# Media-stable greeting gate: ICE re-INVITE/SRTP renegotiation right after
# ANSWERED ate the greeting on 2026-12-17; wait for media to settle first.
GREETING_GATE_SECS = _env_float("TWIN_GREETING_GATE_SECS", 2.8, 0.0, 5.0)
# Adaptive media-quiet gate: after the minimum gate, also wait until no
# renegotiated/media_restarted event for QUIET secs, but never past MAX
# secs after ANSWERED (18:39 re-INVITEs never stopped; waiting forever
# would mean never greeting). Repeat the greeting once if a media event
# lands during it.
MEDIA_QUIET_SECS = _env_float("TWIN_MEDIA_QUIET_SECS", 1.2, 0.0, 5.0)
GREETING_GATE_MAX_SECS = _env_float("TWIN_GREETING_GATE_MAX_SECS", 6.0,
                                    0.0, 15.0)
if GREETING_GATE_MAX_SECS < GREETING_GATE_SECS:
    GREETING_GATE_MAX_SECS = GREETING_GATE_SECS
    print(f"ENV_WARN TWIN_GREETING_GATE_MAX_SECS below gate; using "
          f"{GREETING_GATE_MAX_SECS}", flush=True)
GREETING_REPEAT = _env_bool("TWIN_GREETING_REPEAT", True)
# Start-cut fix: silence pad + fade-in on the first opening frame so
# RTP/media settling eats silence, not "Hello". Applied after the
# greeting gate (media quiet), never instead of it.
OPENING_PAD_SECS = _env_float("TWIN_OPENING_PAD_SECS", 0.8, 0.0, 2.0)
OPENING_FADE_MS = _env_float("TWIN_OPENING_FADE_MS", 80, 0.0, 500.0)
FILLER_MAX_SECS = _env_float("TWIN_FILLER_MAX_SECS", 0.95, 0.4, 1.5)
SAY_POLL_SECS = _env_float("TWIN_SAY_POLL_SECS", 0.05, 0.02, 2.0)
# Trigger poll: 0.5 s added avg 250 ms before dialling even starts;
# a stat() 10x/s is trivial. Env can slow it for diagnostics.
TRIGGER_POLL_SECS = _env_float("TWIN_TRIGGER_POLL_SECS", 0.1, 0.02, 2.0)
# Debug turn WAV every turn = disk/CPU during the brain wait for an
# artefact nobody reads on good turns. Save only empty/garbled turns
# (where it is diagnostic) unless explicitly enabled.
SAVE_TURN_WAV = _env_bool("TWIN_SAVE_TURN_WAV", False)
# Partial-write retry: fast (0.1 s) but log-throttled (cycle3). A 1 s
# block added dead air when a manifest landed mid-copy.
PARTIAL_RETRY_SECS = _env_float("TWIN_PARTIAL_RETRY_SECS", 0.1, 0.02, 2.0)
# Legacy constants retained for repeat-guard/env compatibility only.
# They are NOT scheduled: one filler maximum (User, 2026-12-28).
LATE_FILLER_AFTER = _env_float("TWIN_LATE_FILLER_AFTER", 10, 0.0, 60.0)
# Local instant brain for narrow known intents (see local_reply below).
LOCAL_BRAIN = _env_bool("TWIN_LOCAL_BRAIN", True)
# Greedy Whisper decode by default: beam search was pure latency on
# short call utterances. Raise via env if transcripts get sloppy.
WHISPER_BEAM = _env_int("TWIN_WHISPER_BEAM", 1, 1, 5)
# VAD filter on by default (proven); TWIN_WHISPER_VAD=0 is an A/B lever
# for an agreed test call, since turn audio is already trimmed to the
# speech span and the VAD pass itself costs time on every turn.
WHISPER_VAD = _env_bool("TWIN_WHISPER_VAD", True)
# Trailing RMS window for endpointing. 0.3 s kept last_loud alive up to
# ~0.29 s past the real speech end; 0.1 s still averages 1600 samples.
ENDPOINT_WINDOW_SECS = _env_float("TWIN_ENDPOINT_WINDOW_SECS", 0.1,
                                  0.03, 0.5)
# TOTAL pause between opening parts, including the speak_audio tail
# (SPEAK_TAIL_SECS below); speak_parts only sleeps the remainder.
OPENING_GAP_SECS = _env_float("TWIN_OPENING_GAP_SECS", 0.3, 0.0, 1.0)
# 128: precache (~47 parts) + fillers must survive a long call's worth
# of unique brain sentences without LRU-evicting local answers. Audio
# is ~32 KB/s, so 128 short entries are only a few MB.
TTS_CACHE_MAX = _env_int("TWIN_TTS_CACHE_MAX", 448, 1, 768)
# Entry cap alone allows 128 x ~6 s of audio (~24 MB); bound bytes too.
TTS_CACHE_MAX_BYTES = _env_int("TWIN_TTS_CACHE_MAX_BYTES", 32 * 1024 * 1024,
                               1024 * 1024, 64 * 1024 * 1024)
# Post-speak settle before listening. speak_audio already slept
# SPEAK_TAIL_SECS past the audio, so 0.3 s here made 0.6 s total in
# which a fast reply was buffered then cleared (barge onset lost).
LISTEN_SETTLE_SECS = _env_float("TWIN_LISTEN_SETTLE_SECS", 0.05, 0.0, 1.0)
# Converse turn cap. 10 released call state while User was still on
# the line (a trigger could then dial into a live call); 50 turns is
# far past any real call here and still bounds a stuck loop.
MAX_TURNS = _env_int("TWIN_MAX_TURNS", 50, 1, 500)
SAY_QUEUE_MAX = 8  # stale/duplicate say.json replies cannot pile up
TTS_CACHE_MAX_CHARS = _env_int("TWIN_TTS_CACHE_MAX_CHARS", 80, 1, 500)
BRAIN_TIMEOUT = _env_float("TWIN_BRAIN_TIMEOUT", 25, 1, 60)
# After a non-final opener, wait this long for remaining same-turn parts.
# 3 s lost novel answers still rendering/copying (User 2026-12-28).
PART_WAIT_SECS = _env_float("TWIN_PART_WAIT_SECS", 20, 1, 60)
# Cap spoken opening so a long trigger message cannot become an 11 s
# monologue (2026-12-28 test: 11.68 s greeting). Sentence-boundary cut.
OPENING_MAX_CHARS = _env_int("TWIN_OPENING_MAX_CHARS", 220, 60, 600)
HEARTBEAT_SECS = _env_float("TWIN_HEARTBEAT_SECS", 10, 2, 120)
# SIP startup sequencing (2026-12-28 live failure): baresip-python
# gives its native SIP thread a hard-coded 5 s to signal ready
# (runtime.py _ready.wait(5), no API to extend). Starting whisper.cpp
# Metal init + 4-wide precache ffmpeg decode at the same instant
# starved that thread on the 8 GB M1: "SIP thread failed to start:
# no ready signal", daemon alive but never registered. Heavy prewarm
# now waits for registration first (bounded), precache decode is
# 2-wide, and a registration watchdog exits nonzero for a launchd
# restart (runtime cannot restart in-process) at most twice/hour.
SIP_PREWARM_WAIT_SECS = _env_float("TWIN_SIP_PREWARM_WAIT_SECS", 20,
                                   0, 120)
SIP_REGISTRATION_TIMEOUT_SECS = _env_float(
    "TWIN_SIP_REGISTRATION_TIMEOUT_SECS", 60, 15, 600)
SIP_RESTART_MAX_PER_HOUR = _env_int("TWIN_SIP_RESTART_MAX_PER_HOUR",
                                    2, 0, 6)
WAKE_GAP_SECS = _env_float("TWIN_WAKE_GAP_SECS", 60, 20, 3600)
CAFFEINATE = _env_bool("TWIN_CAFFEINATE", False)
# Endpoint/STT/barge/recovery levers (2026-12-28). Risky ones default
# OFF until an agreed test call proves them; defaults preserve the
# proven endpoint exactly (RMS 500, SILENCE_SECS).
ENDPOINT_RMS = _env_float("TWIN_ENDPOINT_RMS", 500, 100, 3000)
ADAPTIVE_ENDPOINT = _env_bool("TWIN_ADAPTIVE_ENDPOINT", False)
SPECULATIVE_STT = _env_bool("TWIN_SPECULATIVE_STT", False)
# v3 both-levers: speculative (above) + whisper.cpp backend via
# stt_backend.py beside daemon.py; faster-whisper fallback always.
STT_BACKEND = _env_choice("TWIN_STT_BACKEND", "auto",
                          ("auto", "whispercpp", "faster"))
SPECULATIVE_AFTER = _env_float("TWIN_SPECULATIVE_AFTER", 0.20, 0.15, 2.0)
BARGE_IN = _env_bool("TWIN_BARGE_IN", False)
BARGE_RMS = _env_float("TWIN_BARGE_RMS", 1400, 500, 8000)
BARGE_SUSTAIN_SECS = _env_float("TWIN_BARGE_SUSTAIN_SECS", 0.3, 0.1, 1.5)
BARGE_ARM_SECS = _env_float("TWIN_BARGE_ARM_SECS", 0.4, 0.0, 2.0)
WHISPER_WARMUP = _env_bool("TWIN_WHISPER_WARMUP", True)
STT_TIMEOUT = _env_float("TWIN_STT_TIMEOUT", 30, 5, 120)
# Consecutive silent listens / unheard transcripts before a polite
# end instead of an endless "say that again" loop. 0 = legacy loop.
MAX_SILENT_TURNS = _env_int("TWIN_MAX_SILENT_TURNS", 3, 0, 20)
INCALL_WATCHDOG_SECS = _env_float("TWIN_INCALL_WATCHDOG_SECS", 240,
                                  60, 3600)
# Ring/no-answer bound: dialing that never answers must release state
# (and attempt hangup) instead of ringing a locked phone for the old
# 90 s watchdog. 45 s is long enough to unlock + answer Linphone.
RING_TIMEOUT_SECS = _env_float("TWIN_RING_TIMEOUT_SECS", 45, 15, 120)
CLOSING_TIMEOUT_SECS = 15
# A trigger carrying ts/expires_at older than this is stale (written
# while the Mac was asleep): never dial it on wake. Legacy triggers
# without ts are still accepted (parent should always send ts now).
TRIGGER_MAX_AGE_SECS = _env_float("TWIN_TRIGGER_MAX_AGE_SECS", 180,
                                  30, 3600)
# Attempt connection.hangup() when twin ends the conversation (bye,
# silent streak, ring timeout) so the SIP leg does not linger.
# Defensive: unknown/absent API is logged, never fatal.
HANGUP_ON_END = _env_bool("TWIN_HANGUP_ON_END", True)
# Original deep metallic villain-inspired preset; classic = old voice.
VOICE_PRESET = _env_choice(
    "TWIN_VOICE_PRESET", "ultron_inspired",
    ("classic", "ultron_inspired", "ultron_stronger",
     "ultron_extreme", "ultron_cinematic", "openultron"))
VOICE_INTENSITY = _env_float("TWIN_VOICE_INTENSITY", 1.0, 0.0, 1.0)
VOICE_PRESET_VERSION = "v3"
# OpenUltron Edge TTS: external service, explicit opt-in only. Selecting
# the preset alone uses local Kokoro stronger + OpenUltron FX; it never
# sends text anywhere. Timeout bounds the network attempt before the
# local fallback starts (precached fillers/common lines avoid it live).
OPENULTRON_EDGE = _env_bool("TWIN_OPENULTRON_EDGE", False)
OPENULTRON_TIMEOUT = _env_float("TWIN_OPENULTRON_TIMEOUT", 1.8, 0.3, 5.0)
OPENULTRON_VOICE = os.environ.get(
    "TWIN_OPENULTRON_VOICE", "en-US-ChristopherNeural").strip()
OPENULTRON_PITCH = os.environ.get("TWIN_OPENULTRON_PITCH", "-12Hz").strip()
OPENULTRON_RATE = os.environ.get("TWIN_OPENULTRON_RATE", "-6%").strip()
OPENULTRON_PRECACHE_MAX = _env_int("TWIN_OPENULTRON_PRECACHE_MAX", 12, 0, 64)
# Optional HTTP proxy for Edge websocket (VM egress / corporate nets).
# Never logged; Mac direct connection leaves this unset.
# Muse-voice audio inbox: parent-rendered Muse TTS files. Explicit
# manifest = explicit use; env is a kill-switch, default on.
MUSE_VOICE = _env_bool("TWIN_MUSE_VOICE", True)
# One-voice mode: exact Muse audio or closest Muse line/silence.
# Never Kokoro (deep preset), Edge, Daniel, or time-compressed filler.
MUSE_VOICE_ONLY = _env_bool("TWIN_MUSE_VOICE_ONLY", False)
if MUSE_VOICE_ONLY and not MUSE_VOICE:
    print("ENV_WARN TWIN_MUSE_VOICE_ONLY=1 implies Muse voice on",
          flush=True)
    MUSE_VOICE = True
MUSE_AUDIO_MAX_BYTES = _env_int(
    "TWIN_MUSE_AUDIO_MAX_BYTES", 4 * 1024 * 1024, 65536, 16 * 1024 * 1024)
MUSE_AUDIO_MAX_SECS = _env_float("TWIN_MUSE_AUDIO_MAX_SECS", 30, 1, 120)
MUSE_AUDIO_MAX_AGE_SECS = _env_float(
    "TWIN_MUSE_AUDIO_MAX_AGE_SECS", 120, 10, 3600)
# 250 precache parts decode to ~19 MB PCM16 (live 2026-12-28:
# 221 entries = 16,764,160 B, so the old 16 MiB cap evicted 29
# lines). 384 entries / 32 MiB holds all precache + ~130 brain
# replies; 32 MB RAM is trivial on the 8 GB M1.
MUSE_CACHE_MAX = _env_int("TWIN_MUSE_CACHE_MAX", 512, 1, 512)
MUSE_CACHE_MAX_BYTES = _env_int(
    "TWIN_MUSE_CACHE_MAX_BYTES", 48 * 1024 * 1024,
    1024 * 1024, 96 * 1024 * 1024)
OPENULTRON_PROXY = (os.environ.get("TWIN_OPENULTRON_PROXY")
                    or os.environ.get("HTTPS_PROXY")
                    or os.environ.get("https_proxy") or "").strip() or None
FAKE_BRAIN = os.environ.get("TWIN_FAKE_BRAIN") == "1"
FAKE_DELAY = _env_float("TWIN_FAKE_DELAY", 0.5, 0.0, 30.0)
# speak_audio sleeps audio duration + this tail so the next frame does
# not overlap playback; it is also the minimum inter-part pause.
SPEAK_TAIL_SECS = _env_float("TWIN_SPEAK_TAIL_SECS", 0.12, 0.0, 1.0)
FAKE_REPLY = os.environ.get(
    "TWIN_FAKE_REPLY", "Got it. Fake brain here. Say something else.")

# Short fillers only: the old 2.5-2.7 s fillers blocked the real reply.
# Target <1 s of audio each; prewarm logs the measured duration.
FILLERS = ["Mm, one sec.", "Yeah, one sec.", "Alright, one sec.", "Okay, one sec.", "Hmm, one sec.", "One sec.", "Hold on, one sec.", "Wait, one sec.", "Mm hmm, one sec.", "Yeah yeah, one sec.", "Let me think, one sec.", "Give me a sec."]
# Legacy names only (repeat guard); never scheduled/spoken as fillers.
STILL_FILLER = "Still here."
LATE_FILLER = "Still thinking."
# Spoken once per call if the brain misses BRAIN_TIMEOUT. No apology
# loop and no "brain slow" wording (User, 2026-12-28).
BRAIN_TIMEOUT_REPLY = "I missed that one. Say it again."
_filler_rotation = 0


def next_filler_text() -> str:
    """Rotate the first filler per turn ("One sec." / "Got it." / ...)
    so both prewarmed variants are actually used."""
    global _filler_rotation
    text = FILLERS[_filler_rotation % len(FILLERS)]
    _filler_rotation += 1
    return text


def _reset_filler_rotation() -> None:
    global _filler_rotation
    _filler_rotation = 0


def is_current_call(active_seq, seq, in_call: bool = True) -> bool:
    """Cross-call race guard: work started for call `seq` may only speak
    / consume replies while that exact call is still the active one.
    seq=None means unguarded (legacy callers/tests)."""
    if seq is None:
        return bool(in_call)
    return bool(in_call) and active_seq == seq


def wake_gap_secs(prev_wall: float, prev_mono: float,
                  wall: float, mono: float) -> float:
    """Sleep/wake detector: wall time advances during macOS sleep while
    monotonic time (mostly) pauses, so wall_delta - mono_delta is the
    slept duration. Clock adjustments can false-positive; callers use a
    large threshold and only mark registration unverified, never block."""
    return max(0.0, (wall - prev_wall) - (mono - prev_mono))


def health_snapshot(registered: bool, registered_ts, models_ready: bool,
                    call_state: str, registration_unverified: bool,
                    now: float) -> dict:
    """Pure health classification for daemon_status.json / parent checks.
    ready = can take/place a call now; degraded = alive but something is
    unproven (models warming, registration unverified after wake);
    down = not registered."""
    age = None if registered_ts is None else max(0.0, now - registered_ts)
    if not registered:
        health = "down"
    elif not models_ready or registration_unverified:
        health = "degraded"
    else:
        health = "ready"
    return {"health": health, "registration_age_s": age,
            "can_call": health == "ready" and call_state == "idle"}


def sip_restart_decision(attempts, now: float,
                         max_per_hour: int = SIP_RESTART_MAX_PER_HOUR):
    """Pure: should a never-registered daemon exit for launchd
    restart? Returns (restart, pruned_attempts_including_now).
    Bounded so a network outage cannot restart-loop forever."""
    recent = [float(t) for t in (attempts or [])
              if isinstance(t, (int, float))
              and now - float(t) < 3600]
    if len(recent) >= max_per_hour:
        return False, recent
    return True, recent + [now]


def installer_status_ok(status, restart_epoch: float, now: float):
    """Pure mirror of the installer verify gate: fresh status from
    THIS daemon start, registered, health ready, can_call, precache
    complete, speculative whisper.cpp. Log greps alone once passed
    a daemon that never registered (old REGISTERED lines)."""
    if not isinstance(status, dict):
        return False, "status_missing"
    if float(status.get("started_ts") or 0) < restart_epoch - 2:
        return False, "status_stale_start"
    if now - float(status.get("ts") or 0) > 30:
        return False, "status_stale_ts"
    if status.get("registered") is not True:
        return False, "not_registered"
    if status.get("health") != "ready":
        return False, f"health_{status.get('health')}"
    if status.get("can_call") is not True:
        return False, "cannot_call"
    muse = status.get("muse_voice") or {}
    if muse.get("precache_missing") != 0:
        return False, f"precache_missing_{muse.get('precache_missing')}"
    feats = status.get("features") or {}
    if feats.get("speculative_stt") is not True:
        return False, "speculative_off"
    if (feats.get("stt") or {}).get("backend") != "whisper.cpp":
        return False, "stt_not_whispercpp"
    return True, "ready"


def caffeinate_command(pid: int, platform: str, enabled: bool):
    """macOS idle-sleep assertion tied to daemon lifetime (-w pid exits
    when the daemon does). Never prevents lid-close sleep. Returns None
    unless explicitly enabled on macOS."""
    if not enabled or platform != "darwin" or pid <= 0:
        return None
    return ["/usr/bin/caffeinate", "-i", "-w", str(pid)]


def adaptive_rms_threshold(floor_rms: float) -> float:
    """Endpoint threshold from the ambient noise floor: quiet room ->
    300 (a soft voice still endpoints), noisy room/TV -> up to 1000
    (noise alone cannot hold last_loud alive to LISTEN_TIMEOUT).
    Only used when TWIN_ADAPTIVE_ENDPOINT=1."""
    return min(1000.0, max(300.0, float(floor_rms) * 3.5))


def required_silence_secs(speech_dur: float, max_internal_pause: float,
                          base: float, adaptive: bool) -> float:
    """Silence needed to endpoint. Non-adaptive = base exactly (proven
    behaviour). Adaptive never shortens below base (cutting User off
    mid-question is worse than 0.2 s delay); it only extends for long
    speech or a speaker who already paused mid-utterance and resumed
    (a thinker, not a finisher)."""
    if not adaptive:
        return base
    extra = 0.0
    if speech_dur > 6.0:
        extra += 0.35
    if max_internal_pause >= 0.4:
        extra += 0.25
    # Cap at 1.15 s for the proven base, but never below base itself:
    # an env base of e.g. 2.0 s must not be shortened to 1.15 s.
    return min(base + extra, base + 0.5, max(base, 1.15))


def flow_endpoint_silence(base: float, flow_state: str | None) -> float:
    """Structured flow answers get a longer endpoint silence.

    "tell me ... later" / "yes ... but not now" split at the base
    0.55 s pause delivered updates on fragment 1 (cycle2 audit).
    0.85 s in ask_busy/confirm/quiet only; free chat keeps base
    speed. Trade: +0.3 s on those turns, no wrong consent."""
    if flow_state in ("ask_busy", "confirm_time", "quiet_choice",
                      "ask_when"):
        return max(base, 0.85)
    return base


class EndpointTracker:
    """Pure endpoint state machine extracted from listen_turn so the
    endpoint decision is unit-testable without SIP/audio. feed() the
    loud/silent verdict per poll; returns True once at endpoint."""

    def __init__(self, start: float, silence_secs: float | None = None,
                 min_speech_secs: float | None = None,
                 adaptive: bool | None = None,
                 preroll_bytes: int = 14400):
        self.start = start
        self.silence_secs = SILENCE_SECS if silence_secs is None \
            else silence_secs
        self.min_speech_secs = MIN_SPEECH_SECS \
            if min_speech_secs is None else min_speech_secs
        self.adaptive = ADAPTIVE_ENDPOINT if adaptive is None else adaptive
        self.preroll_bytes = preroll_bytes
        self.speech_start = None
        self.last_loud = None
        self.speech_byte = None
        self.max_pause = 0.0
        self._pause_start = None

    def required_silence(self) -> float:
        if self.speech_start is None or self.last_loud is None:
            return self.silence_secs
        return required_silence_secs(
            self.last_loud - self.speech_start, self.max_pause,
            self.silence_secs, self.adaptive)

    def seed_barge(self, now: float, captured_secs: float,
                   last_loud_offset: float | None) -> None:
        """Pre-seed with barge-in audio captured during playback: the
        utterance already started, possibly already ended."""
        self.speech_start = now - max(captured_secs, 0.0)
        self.last_loud = (now if last_loud_offset is None else
                          self.speech_start + last_loud_offset)
        self.speech_byte = 0

    def feed(self, now: float, loud: bool, buf_len: int) -> bool:
        if loud:
            if self.speech_start is None:
                self.speech_start = now
                # ~0.45 s pre-roll: a quiet onset can precede the
                # first loud window.
                self.speech_byte = max(0, buf_len - self.preroll_bytes)
            elif self._pause_start is not None:
                self.max_pause = max(self.max_pause,
                                     now - self._pause_start)
                self._pause_start = None
            self.last_loud = now
            return False
        if self.speech_start is None or self.last_loud is None:
            return False
        if self._pause_start is None:
            self._pause_start = self.last_loud
        return (now - self.last_loud > self.required_silence()
                and now - self.speech_start > self.min_speech_secs)


class BargeDetector:
    """Pure listen-while-speaking detector: sustained loud inbound
    after an arm delay (echo onset / greeting pad) triggers once.
    Brief dips (<= max_gap) do not reset the streak; a real pause
    does. Caller polls trailing RMS and feeds the verdict."""

    def __init__(self, arm_at: float, sustain_secs: float | None = None,
                 max_gap: float = 0.12):
        self.arm_at = arm_at
        self.sustain_secs = BARGE_SUSTAIN_SECS if sustain_secs is None \
            else sustain_secs
        self.max_gap = max_gap
        self.streak_start = None
        self.last_loud = None
        self.onset = None
        self.triggered = False

    def feed(self, now: float, loud: bool) -> bool:
        if self.triggered:
            return True
        if now < self.arm_at:
            self.streak_start = None
            return False
        if loud:
            if (self.streak_start is None or self.last_loud is None
                    or now - self.last_loud > self.max_gap):
                self.streak_start = now
                self.onset = now
            self.last_loud = now
            if now - self.streak_start >= self.sustain_secs:
                self.triggered = True
        elif (self.streak_start is not None
              and self.last_loud is not None
              and now - self.last_loud > self.max_gap):
            self.streak_start = None
            self.onset = None
        return self.triggered


def last_loud_offset_secs(audio: bytes, threshold: float = 500,
                          window_secs: float = 0.1,
                          sample_rate: int = SR) -> float | None:
    """Offset (secs from start) of the end of the last loud window in
    captured barge audio, scanning the last 10 s. Lets listen_turn
    endpoint immediately if User already finished while twin was
    still playing the interrupted chunk."""
    if len(audio) < 2:
        return None
    win = max(2, int(window_secs * sample_rate) * 2)
    step = max(2, win // 2)
    start = max(0, len(audio) - int(10 * sample_rate) * 2)
    pos = len(audio) - win
    while pos >= start:
        if rms_above(audio[pos:pos + win], threshold, sample_rate):
            return (pos + win) / 2 / sample_rate
        pos -= step
    if len(audio) < win and rms_above(audio, threshold, sample_rate):
        return len(audio) / 2 / sample_rate
    return None


def warmup_pcm16(secs: float = 1.0, sample_rate: int = SR) -> bytes:
    """Deterministic low-amplitude noise for the Whisper warmup
    transcribe: silence would be VAD-skipped and never warm the
    decoder; this forces one real encoder+decoder pass at prewarm."""
    n = max(0, int(secs * sample_rate))
    out = bytearray()
    state = 0x2545F491
    for _ in range(n):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        out += struct.pack("<h", int(((state >> 8) % 5001) - 2500))
    return bytes(out)


def streak_action(streak: int, cap: int) -> str:
    """Recovery decision for silent/unheard streaks: polite end at
    the cap, retry before it; cap 0 = legacy endless retry."""
    return "end" if cap > 0 and streak >= cap else "retry"


def call_admission_open(state: dict) -> bool:
    """Only admit a call when no SIP leg is active or closing."""
    return (state.get("call_state") == "idle"
            and state.get("active_seq") is None)


def begin_call_teardown(state: dict, reason: str, set_call_state) -> None:
    """Keep admission closed until a SIP-ended event confirms teardown."""
    state["local_hangup_reason"] = reason
    set_call_state("closing")


def expire_closing_call(state: dict, now: float, timeout_secs: float,
                        set_call_state) -> bool:
    """Release a closing call if SIP never reports its terminal event."""
    if (state.get("call_state") != "closing"
            or now - state.get("state_since", now) < timeout_secs):
        return False
    state["active_seq"] = None
    state["ringing"] = False
    state["flow_obj"] = None
    state["flow_update_audio"] = []
    state["opening_parts"] = None
    state["barge_audio"] = None
    state["barge_pending"] = False
    state["barge_detector"] = None
    set_call_state("idle")
    return True


def call_answer_admissible(state: dict) -> bool:
    """Only a currently dialing SIP leg may start a conversation."""
    return state.get("call_state") == "dialing" \
        and state.get("active_seq") is None


_SIP_CODE_RE = re.compile(r"\b([3-6]\d\d)\b")


def classify_call_end(label: str, data, call_state: str,
                      ringing: bool = False,
                      local_reason: str = "") -> str:
    """Terminal outcome for daemon_status.last_outcome. Pure.

    Before part A every end collapsed to call_stopped/call_error and
    converse then overwrote it with converse_done, so the parent
    could not tell declined (locked phone tap-decline) from
    no-answer from a mid-call hangup. SIP codes are read from
    whatever the stack reports in data (dict values or text);
    without a code the outcome stays honestly ambiguous
    (ended_before_answer / no_answer_or_declined) rather than
    guessing decline vs no-answer."""
    if local_reason:
        return local_reason
    text = ""
    if isinstance(data, dict):
        text = " ".join(str(v) for v in data.values())
    elif data is not None:
        text = str(data)
    low = text.lower()
    m = _SIP_CODE_RE.search(text)
    code = int(m.group(1)) if m else None
    inbound = "INBOUND" in (label or "") or "dialin" in low
    if "rtp" in low and ("timeout" in low or "stream error" in low):
        return "rtp_timeout"
    if call_state == "in_call":
        if "ERROR" in (label or ""):
            return "call_error_mid_call"
        return "hangup"
    # Never answered (dialing, or already released by a watchdog).
    if code == 603:
        return "declined"
    if code == 486:
        return "busy"
    if code == 480:
        return "unavailable"  # locked/offline/no push reached phone
    if code == 408:
        return "no_answer"
    if code == 487:
        return "cancelled"
    if code in (404, 410):
        return "unreachable"
    if code == 488:
        return "media_rejected"
    if code is not None and code >= 500:
        return f"call_failed_{code}"
    if code is not None:
        return f"ended_before_answer_{code}"
    if "ERROR" in (label or ""):
        return "call_error_before_answer"
    if inbound:
        return "inbound_cancelled"
    if ringing:
        return "no_answer_or_declined"
    return "ended_before_answer"


def trigger_expired(data, now: float,
                    max_age: float | None = None) -> bool:
    """True if a trigger is provably stale. ts/expires_at are epoch
    seconds; absent/invalid = legacy trigger, accepted. A trigger
    written while the Mac slept must not dial on wake hours later."""
    if not isinstance(data, dict):
        return False
    cap = TRIGGER_MAX_AGE_SECS if max_age is None else max_age
    expires = data.get("expires_at")
    if isinstance(expires, (int, float)) and now > float(expires):
        return True
    ts = data.get("ts")
    if isinstance(ts, (int, float)) and now - float(ts) > cap:
        return True
    return False


# --- Linphone text (SIP MESSAGE) -------------------------------------
# Pipecat SIPConnection / baresip-python expose no MESSAGE API
# (checked baresip-python 0.8.3 UserAgent/Call locally 2026-12-28:
# register/dial/answer/hangup/dtmf/info only; Mac runs pipecat 1.18 /
# baresip-python 0.7.1, older still). Safest route: one short-lived
# TLS connection to sip.linphone.org:5061, digest-authenticated
# MESSAGE, NO second REGISTER (a second binding could steal/fork
# calls). Registration is only needed to *receive*; an authenticated
# MESSAGE is routed by the proxy to the owner's registered contact.
# Unproven live until the one authorized test text: Flexisip may
# accept (200/202), reject, or deliver as plain basic chat outside
# Linphone LIME encrypted chat. Ack outcome says exactly which.
# Each text_trigger.json is ONE parent-authorized text; there is no
# standing auto-text. Target is hard-coded User, never from file.
TEXT_MAX_CHARS = 500
TEXT_MIN_INTERVAL_SECS = 5.0
SIP_DOMAIN = "sip.linphone.org"
SIP_USER = "assistant_example"
# Live daemon default is Example City (User); installer also sets
# TWIN_TIMEZONE=UTC explicitly. Never fall back to UTC here.
# Validate at import: a typo'd zone must warn + fall back to Example City now,
# not crash mid-call when a callback time is first parsed.
def _validated_timezone() -> str:
    raw = (os.environ.get("TWIN_TIMEZONE") or "").strip()
    if not raw:
        return "UTC"
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(raw)
    except Exception:
        print(f"ENV_WARN TWIN_TIMEZONE={raw!r} invalid, "
              f"using default UTC", flush=True)
        return "UTC"
    return raw


LOCAL_TIMEZONE = _validated_timezone()
# Pipecat exposes SIP headers but does not verify their provenance. Only
# enable this after the SIP edge is configured to strip untrusted PAI and
# insert its own value after authenticating the caller.
TRUSTED_SIP_PAI = _env_bool("TWIN_TRUSTED_SIP_PAI", False)
SIP_EXPOSE_HEADERS = ("P-Asserted-Identity", "Remote-Party-ID",
                      "P-Preferred-Identity", "Identity")
# PIN-gated inbound (2026-12-29): Linphone sends no identity header
# (diagnostic headers=[] pai_present=False), so trusted-PAI can never
# pass here. Inbound answers only for exact sipFrom AND a locally
# configured PIN; sipFrom alone never authorises personal info/brain.
# PIN is never stored plaintext: set_inbound_pin.sh writes a salted
# sha256 hash (inbound_pin.sha256, mode 600) or env hash override.
# No PIN configured -> inbound stays fail-closed (rejected).
INBOUND_PIN_HASH_FILE = "inbound_pin.sha256"
INBOUND_PIN_MAX_ATTEMPTS = 3
INBOUND_PIN_LOCKOUT_SECS = 900
# Inbound wake (2026-12-29): PIN verified -> notify Muse hook so the
# RingBrain operator joins immediately and polls heard.json. Payload
# carries NO PIN/transcript/personal data: event + wake_id + ts only.
# Topic is a random shared secret (env or wake_topic.txt); unset = off.
WAKE_TOPIC_FILE = "wake_topic.txt"


def wake_payload(now=None):
    return {"event": "inbound_pin_verified",
            "wake_id": uuid.uuid4().hex,
            "ts": now if now is not None else time.time()}


def _wake_topic(base=None):
    topic = (os.environ.get("TWIN_WAKE_NTFY_TOPIC") or "").strip()
    if not topic:
        try:
            topic = ((base or HERE) / WAKE_TOPIC_FILE).read_text().strip()
        except Exception:
            topic = ""
    return topic if re.fullmatch(r"[A-Za-z0-9_-]{16,80}", topic) else ""


def notify_wake(event="inbound_pin_verified", extra=None,
                base=None, opener=None):
    """POST wake to ntfy topic. Returns True if sent. Never raises.
    Payload: event/wake_id/ts + caller extra (call_at/dedupe only);
    never PIN/transcript/personal data."""
    topic = _wake_topic(base)
    if not topic:
        return False
    payload = wake_payload()
    payload["event"] = event
    if extra:
        payload.update({k: v for k, v in extra.items()
                        if k in ("call_at", "dedupe_key")})
    try:
        atomic_write_json((base or HERE) / "inbound_wake.json", payload)
    except Exception:
        pass
    url = (os.environ.get("TWIN_WAKE_NTFY_URL")
           or "https://ntfy.example.com").rstrip("/") + "/" + topic
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Title": "king-vamp-wake", "Priority": "5"},
        method="POST")
    try:
        (opener or urllib.request.urlopen)(req, timeout=5).read()
        log("WAKE sent", event, payload["wake_id"][:8])
        return True
    except Exception as exc:
        log("WAKE failed", event, type(exc).__name__)
        return False


def notify_inbound_wake(base=None, opener=None):
    return notify_wake("inbound_pin_verified", base=base, opener=opener)


def notify_wake_async(event, extra=None):
    threading.Thread(target=notify_wake, args=(event, extra),
                     daemon=True).start()


def notify_inbound_wake_async():
    notify_wake_async("inbound_pin_verified")


# Callback exact (2026-12-29, User: "call me after 5 minutes" must
# ring in 5, max 8, no texting RingBrain to schedule it). The daemon
# itself persists the schedule, wakes the operator 45 s early, and
# writes trigger.json at call_at. Cron/worker scheduling added
# 2-3 min and sometimes never happened; this path has no middleman.
CALLBACK_SCHEDULE_FILE = "callback_schedule.json"
CALLBACK_WAKE_LEAD_SECS = 45
CALLBACK_LATE_GRACE_SECS = 180  # ring by X+3 min or not at all


def callback_intent(when, category="callback", updates=None):
    dedupe = "callback-" + hashlib.sha256("|".join(
        [category, when.isoformat()] + list(updates or [])
    ).encode()).hexdigest()[:24]
    return {"kind": "call_reminder_intent",
            "call_at": when.isoformat(), "timezone": LOCAL_TIMEZONE,
            "category": category, "updates": list(updates or []),
            "dedupe_key": dedupe, "voice_ack_only": True,
            "scheduled": True, "scheduler": "daemon"}


def save_callback_schedule(intent, base=None):
    """Persist one pending callback (new request replaces old).
    Returns True on write. Never raises."""
    try:
        atomic_write_json((base or HERE) / CALLBACK_SCHEDULE_FILE,
                          {**intent, "wake_sent": False,
                           "fired": False})
        log("CALLBACK_SCHEDULED", intent["call_at"],
            intent["dedupe_key"])
        return True
    except Exception as exc:
        log("CALLBACK_SCHEDULE_FAIL", type(exc).__name__)
        return False


def clear_callback_schedule(base=None):
    try:
        (base or HERE).joinpath(CALLBACK_SCHEDULE_FILE).unlink(
            missing_ok=True)
        log("CALLBACK_CANCELLED")
        return True
    except Exception:
        return False


def callback_due_action(sched, now_ts):
    """Pure scheduler decision: wait|wake|fire|drop|done."""
    if not sched or sched.get("fired"):
        return "done"
    try:
        import datetime
        call_ts = datetime.datetime.fromisoformat(
            sched["call_at"]).timestamp()
    except Exception:
        return "drop"
    if now_ts > call_ts + CALLBACK_LATE_GRACE_SECS:
        return "drop"  # stale: never ring hours late
    if now_ts >= call_ts:
        return "fire"
    if (not sched.get("wake_sent")
            and now_ts >= call_ts - CALLBACK_WAKE_LEAD_SECS):
        return "wake"
    return "wait"


def explicit_callback(text, now=None):
    """'call me after/in X minutes' in ANY state -> (reply, intent).
    None otherwise. Negation/past-question guards; whole request
    must carry an explicit call verb + parseable time."""
    s = " " + re.sub(r"[^a-z0-9' ]+", " ",
                     str(text or "").lower()) + " "
    s = re.sub(r"\s+", " ", s)
    if re.search(r"\b(don't|do not|never|didn't|did not|why)\b", s):
        return None
    if not re.search(r"\b(call me|call back|ring me|"
                     r"call me back)\b", s):
        return None
    # parse_callback_time defined later; resolved at call time.
    status, when, confirm = parse_callback_time(text, now)
    if status != "ok":
        return None
    reply = confirm.replace(" Sound good?", "")
    if "at that time" in reply:
        reply = ("Okay, I will call you at that time, "
                 "Example City time.")
    return reply, callback_intent(
        when, updates=["RingBrain here."])


def parse_text_trigger(data, now: float):
    """Validate text_trigger.json. Returns (trigger, None) or
    (None, reason). Pure. {id, text, ts?, expires_at?}; any `to`
    other than the owner's URI is rejected, never honoured."""
    if not isinstance(data, dict):
        return None, "not_an_object"
    tid = data.get("id")
    if not isinstance(tid, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", tid):
        return None, "bad_id"
    to = data.get("to")
    if to is not None and str(to).strip().lower() not in (
            USER_URI, USER_FROM):
        return None, "target_not_user"
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        return None, "empty_text"
    text = text.strip()
    if len(text) > TEXT_MAX_CHARS:
        return None, "text_too_long"
    if any(ord(c) < 32 and c not in "\n\t" for c in text):
        return None, "control_chars"
    if trigger_expired(data, now):
        return None, "expired"
    return {"id": tid, "text": text, "to": USER_URI}, None


def sip_digest_header(method, uri, challenge, username, password,
                      header="Proxy-Authorization", cnonce=None):
    """RFC 2617 MD5 digest response header. Pure; password is used
    only to compute the hash and never returned/logged."""
    p = dict(re.findall(r'(\w+)="([^"]*)"', challenge or ""))
    if not p.get("realm") or not p.get("nonce"):
        return None
    qop_m = re.search(r'qop="?([^",\s]+)', challenge or "")
    qop = qop_m.group(1) if qop_m else None
    ha1 = hashlib.md5(
        f"{username}:{p['realm']}:{password}".encode()).hexdigest()
    ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
    cn, nc = cnonce or secrets.token_hex(8), "00000001"
    if qop == "auth":
        resp = hashlib.md5(
            f"{ha1}:{p['nonce']}:{nc}:{cn}:auth:{ha2}".encode()
        ).hexdigest()
        auth_params = f', cnonce="{cn}", qop=auth, nc={nc}'
    else:
        resp = hashlib.md5(
            f"{ha1}:{p['nonce']}:{ha2}".encode()).hexdigest()
        auth_params = ""
    opaque = f', opaque="{p["opaque"]}"' if p.get("opaque") else ""
    return (f'{header}: Digest username="{username}", '
            f'realm="{p["realm"]}", nonce="{p["nonce"]}", '
            f'uri="{uri}", response="{resp}", '
            f'algorithm=MD5{opaque}{auth_params}')


def build_sip_message(text, branch=None, call_id=None, tag=None,
                      cseq=1, auth=None):
    """One SIP MESSAGE request to User only. Pure; ids injectable
    for tests. Body is exact UTF-8, Content-Length in bytes."""
    body = text.encode("utf-8")
    branch = branch or "z9hG4bK" + secrets.token_hex(8)
    call_id = call_id or secrets.token_hex(8) + "@twin"
    tag = tag or secrets.token_hex(6)
    lines = [
        f"MESSAGE {USER_URI} SIP/2.0",
        f"Via: SIP/2.0/TLS {SIP_DOMAIN}:5061;branch={branch};rport",
        "Max-Forwards: 70",
        f'From: "RingBrain (User\'s AI assistant)" '
        f"<sip:{SIP_USER}@{SIP_DOMAIN}>;tag={tag}",
        f"To: <{USER_URI}>",
        f"Call-ID: {call_id}",
        f"CSeq: {cseq} MESSAGE",
        f"Contact: <sip:{SIP_USER}@{SIP_DOMAIN};transport=tls>",
        "User-Agent: king-vamp-ai-assistant/0.1 (the owner's AI assistant)",
        "Allow: INVITE, ACK, CANCEL, OPTIONS, BYE, MESSAGE, INFO",
    ]
    if auth:
        lines.append(auth)
    lines += ["Content-Type: text/plain;charset=utf-8",
              f"Content-Length: {len(body)}"]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


def parse_sip_response(buf: bytes):
    """(code, head, body, rest) or None if incomplete. Pure.
    Non-response requests return code None with head/body/rest so
    the caller can skip them."""
    if b"\r\n\r\n" not in buf:
        return None
    head_b, rest = buf.split(b"\r\n\r\n", 1)
    m = re.search(rb"Content-Length:\s*(\d+)", head_b, re.I)
    ln = int(m.group(1)) if m else 0
    if len(rest) < ln:
        return None
    head = head_b.decode(errors="replace")
    first = head.splitlines()[0] if head.splitlines() else ""
    rm = re.match(r"SIP/2\.0 (\d{3})\b", first)
    return (int(rm.group(1)) if rm else None, head, rest[:ln],
            rest[ln:])


def _sip_tls_connect(timeout=15):
    raw = socket.create_connection((SIP_DOMAIN, 5061), timeout=timeout)
    ctx = ssl.create_default_context()  # verify cert, never disable
    return ctx.wrap_socket(raw, server_hostname=SIP_DOMAIN)


def send_sip_text(text, password, connect=None, timeout=15):
    """Send one MESSAGE to User; returns {outcome, sip_code}.
    Blocking socket I/O: call via asyncio.to_thread. `connect` is
    injectable for fake-socket tests. Never logs text or password;
    outcome sent_accepted means proxy accepted (200/202), not that
    User read it."""
    if not password:
        return {"outcome": "no_password", "sip_code": None}
    sock = None
    try:
        sock = (connect or _sip_tls_connect)(timeout)
        sock.settimeout(timeout)
        call_id = secrets.token_hex(8) + "@twin"
        tag = secrets.token_hex(6)
        buf = b""

        def exchange(auth=None, cseq=1):
            nonlocal buf
            sock.sendall(build_sip_message(
                text, call_id=call_id, tag=tag, cseq=cseq, auth=auth))
            while True:
                parsed = parse_sip_response(buf)
                if parsed is None:
                    chunk = sock.recv(65536)
                    if not chunk:
                        raise ConnectionError("sip socket closed")
                    buf += chunk
                    continue
                code, head, _body, buf = parsed
                if code is None or code < 200:
                    continue  # request/provisional: keep waiting
                return code, head

        code, head = exchange()
        if code in (401, 407):
            header = ("Proxy-Authorization" if code == 407
                      else "Authorization")
            m = re.search(r"(?:Proxy|WWW)-Authenticate: Digest ([^\r]+)",
                          head)
            auth = sip_digest_header(
                "MESSAGE", USER_URI, m.group(1) if m else "",
                SIP_USER, password, header=header)
            if not auth:
                return {"outcome": "auth_challenge_unparsed",
                        "sip_code": code}
            code, head = exchange(auth=auth, cseq=2)
        if code in (200, 202):
            return {"outcome": "sent_accepted", "sip_code": code}
        return {"outcome": f"rejected_{code}", "sip_code": code}
    except Exception as e:
        return {"outcome": f"error_{type(e).__name__}",
                "sip_code": None}
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


_MARKER_RE = re.compile(r"[\[(][^\])]{1,40}[\])]")


def clean_transcript(text: str) -> str:
    """Hearing cleanup before classification. Pure.

    Whisper emits non-speech markers glued to real words
    ("[Music] tell me now") and repeat hallucinations on noise
    ("you you you you"). Markers are stripped anywhere; a whole
    transcript that is one word repeated 4+ times is noise, not
    User, and becomes empty (local unheard path, no brain turn).
    Short real repeats ("now now", "bye bye") pass untouched."""
    # [inaudible] may hide a negation ("not [inaudible] busy"):
    # splicing around it manufactures consent. Recovery path instead.
    if re.search(r"[\[(]\s*(inaudible|unintelligible)\s*[\])]",
                 text or "", re.IGNORECASE):
        return ""
    s = _MARKER_RE.sub(" ", text or "")
    s = " ".join(s.split()).strip(" .")
    if not re.search(r"[A-Za-z0-9]", s):
        return ""  # punctuation-only ("?", "*music*") is unheard
    words = s.lower().split()
    if len(words) >= 4 and len(set(words)) == 1:
        # Known flow words repeated are emphasis, not hallucination.
        if words[0] in ("now", "busy", "yes", "no", "bye", "updates"):
            return words[0]
        return ""
    return s
# Common short replies pre-synthesised into the TTS cache at prewarm so
# repeats (and the inbound greeting sentences) are instant.
COMMON_REPLIES = [
    "Yo, RingBrain here.", "I can hear you.", "Say something.",
    "Got it.", "Okay.", "Yes.", "No.",
    "Say that again.", "I did not hear anything.",
    # Short first sentences the brain can lead with: precached, so first
    # audio is instant while the content sentence synthesises.
    "Good question.", "Here is the thing.",
    # Error/repeat paths must be cache hits too, not fresh synths.
    "I heard sound but could not make out words.",
    "Say that again.",
    # Natural assistant-call flow lines (2026-12-28): greeting ->
    # wellbeing -> busy ask -> updates / callback confirm. Precached
    # so the conversation turns are instant, not fresh synths.
    "Yo, RingBrain here.", "How are you doing?",
    "How is everything?", "Yo User, RingBrain here.",
    "Alhamdulillah, good to hear.", "Got you.",
    "Are you busy?", "I have some updates.",
    "Want me to tell you what's going on?",
    "No worries.", "When should I call you back with the updates?",
    "That's everything from me.", "Anything else you need?",
    "Perfect. Talk soon.", "Sound good?",
    # Spaced greeting turns User asked for: one line, wait, next line.
    "Hello User.", "Yo.", "RingBrain here.",
    "How are you?", "How are you doing today?",
    "How is everything with you?", "How's your day going?",
    "Hello RingBrain here.",
    "Yo, RingBrain here.", "Yo User, RingBrain here.",
]
# Callback confirm templates the daemon-local flow can speak exactly:
# relative durations + today/tomorrow clock on the hour/half hour.
# Arbitrary minutes fall back to the generic confirm line below; the
# exact time still lands in callback_intent.json for the parent.
_HOUR_WORDS = ("twelve", "one", "two", "three", "four", "five", "six",
               "seven", "eight", "nine", "ten", "eleven")
_CALLBACK_CONFIRM_TEXTS = (
    [f"Okay, I will call you in {w} minutes."
     for w in ("five", "ten", "fifteen", "twenty", "thirty",
               "forty five")]
    + ["Okay, I will call you in one hour.",
       "Okay, I will call you in two hours.",
       "Okay, I will call you at that time, Example City time."]
    # On-the-hour callbacks 7am-10pm spoken exactly; half-hour /
    # arbitrary minutes use the generic confirm + exact intent file.
    + [f"Okay, I will call you {day} at {_HOUR_WORDS[h % 12]} "
       f"{'A M' if h < 12 else 'P M'}, Example City time."
       for day in ("today", "tomorrow") for h in range(7, 23)])
# Every fixed conversation-flow line (bridge/conversation_flow.py).
# Dynamic confirm/update sentences are parent-rendered Muse audio;
# their fixed sentence parts below still hit precache when split.
FLOW_REPLY_TEXTS = [
    "Yo, RingBrain here. How are you doing?",
    "Yo, RingBrain here. How is everything?",
    "Hello RingBrain here. How are you?",
    "Yo, RingBrain here. How's your day going?",
    "Yo, RingBrain here. How are you doing today?",
    "Yo, RingBrain here. How is everything with you?",
    "Yo User, RingBrain here.", "Yo User, RingBrain here.",
    "Are you busy? I have some updates. "
    "Want me to tell you what's going on?",
    "Quick one, are you busy? I have updates for you. "
    "Want to hear them now?",
    "Are you free for a minute? I have some updates to run through.",
    "Are you busy? I have an update for you. Want me to tell you?",
    "Are you free for a minute? I have one update for you.",
    "No worries. When should I call you back with the updates?",
    "All good. When do you want me to call again?",
    "Okay. What time should I call you back?",
    "Got it. Next one.", "Okay. Next update.", "Good. One more.",
    "That's everything from me. Anything else you need?",
    "That's all the updates. Anything else on your mind?",
    "Perfect. Talk soon.",
    "Good. I'll let you go. Talk soon.",
    "Alright, talk soon.",
    "Sorry to hear that. Hope it gets easier.",
    "Ah, rough. Take it easy.",
    "Got you. I will keep this quick then.",
    "Alhamdulillah, good to hear.", "Good, good. Love to hear it.",
    "Nice. Glad you're good.", "Got you.",
    "Say stop when you're up, or snooze.",
    "Okay, five more minutes.",
    "Good, you're up. Talk soon.",
    "Quick one.", "Are you able to talk for a minute?",
    "First update.", "Got that?", "Okay. Next one.",
    "Nothing heavy.", "Want them now, or should I call back later?",
    "No stress.", "Okay, scratch that.",
    "Perfect. I'll set that up and confirm in chat. Talk then.",
    "Already set up. Talk then.",
    "No worries. I'll put the updates in chat instead. Talk soon.",
    "Done, updates go in chat. Talk soon.",
    "Seven in the morning call, or updates in chat?",
    "Sound good?", "Just confirming.", "Yes?",
    "I need a time I can set.",
    "Like in thirty minutes, or tonight at eight. What works?",
    "I did not catch that time.",
    "Say it like eight pm, or in thirty minutes.",
    "That time has already passed.",
    "Want me to call tomorrow at that time, or pick another time?",
    "One sec.", "Got it.", BRAIN_TIMEOUT_REPLY,
    # Daemon-local flow (2026-12-28): every fixed turn exact precache.
    "Are you busy? Want the updates now?",
    "That's everything from me. Anything else you need?",
    "Anything else?",
    "Ask me something.",
    "No worries. When should I call you back?",
    "I need a time. In thirty minutes, or tonight at eight?",
    "That time is in quiet hours.",
    "Seven in the morning, or updates in chat?",
    "Just confirming. Sound good?",
    "Okay, scratch that. When should I call you back?",
    "Perfect. I will set that up and confirm in chat.",
    "Talk then.",
] + _CALLBACK_CONFIRM_TEXTS
# Fixed local-brain answers, pre-synthesised at prewarm (cache hits =
# instant first audio). Time/date answers are dynamic and synth fresh.
# Prewarm caches split_for_speech() parts, not these whole texts:
# speak() synths per sentence, so a whole-text cache entry for a
# multi-sentence reply (6 of these 11) would never be hit.
LOCAL_REPLY_TEXTS = [
    "Your name is User Example.",
    "I am RingBrain.",
    "Yeah, RingBrain here.",
    "Yes. I can hear you.",
    "Yo.",
    "Wa alaikum assalam.",
    "I am good. How are you?",
    "Anytime.",
    "Bye. Talk soon.",
    "You live in Example City.",
    "Good. I can hear you too.",
    "All good. What is up?",
    "I am here. Say something.",
    "Yes. I am working.",
    "Bye. Talk soon.",
    "I cannot change my volume. Move the phone closer.",
    # 2026-12-28 expansion. Sentences kept <=48 chars so each is one
    # precache part; answers reuse existing parts where possible to
    # limit prewarm synth count (startup cost, not per-call cost).
    "Your age is not configured.",
    "Yes. Your age is not configured.",
    "I am an AI. Not a human.",
    "I can answer and help you plan. Ask me something.",
    "The call is connected. "
    "This fast answer is local, not my main brain.",
    # December-2026 date-bounded answers (see _DEC2026_REPLIES): after
    # expiry these fall through to the brain, but the cached audio is
    # harmless to keep.
    "In December, certificates were at twelve. "
    "Monday, Wednesday and Friday.",
    "In December, gym was in the morning. No fixed time.",
    "Workout A only. We do not chase PRs, we chase consistent.",
    BRAIN_TIMEOUT_REPLY,
    # 2026-12-29 speed pass: facts User actually asked live, plus
    # task confirmations brain can speak as exact precache (1 write).
    "Example Senior High School. You finished there.",
    "Example Course at Example University, starts February fifteenth.",
    "Example laptop.",
    "Example phone.",
    "Example artist.",
    "Fireworks in Example City, December thirty first, with family.",
    "Done, task set. I will report in chat.",
    "Cancelled. Nothing scheduled.",
    "I will check that and report in chat.",
    "RingBrain here. One voice now.",
    # 2026-12-29 script expansion: every-situation fast lane.
    # Stable facts + dated facts (expiry guards in _DATED_LOCAL).
    # Anything novel/opinion/dynamic still goes to brain novel.
    "About one eighty centimetres.",
    "Example background, living in Example City.",
    "English.",
    "Your mum is Example Mum.",
    "Family details are not configured.",
    "Family details are not configured.",
    "I do not have his name recorded.",
    "Example Senior High School. Finished twenty twenty six.",
    "Bentley campus, Example City.",
    "Communication, academic writing, maths, and science.",
    "Class registration opens January sixth.",
    "Census date is March twelfth.",
    "Careers fair March fifth at Example Stadium.",
    "Example Gym.",
    "Goal is seventy kilos by mid twenty twenty seven.",
    "Around sixty kilos right now. Food is the bottleneck.",
    "Chest is lagging, arms are doing great.",
    "Shoulder press, chest press, lat pulldown, leg press.",
    "Cable row, leg extension, triceps, curls, abs.",
    "Whole Lotta Red first, then I Am Music.",
    "Stop Breathing, from Whole Lotta Red.",
    "Example Song.",
    "Dumbo chill sleep. One new song Mondays.",
    "Music preferences are not configured.",
    "AirPods five, no noise cancelling.",
    "PlayStation four and a Lenovo monitor.",
    "Work details are not configured.",
    "Software engineer, then your own tech company.",
    "Retire your parents and make them proud.",
    "Five daily prayers, Fajr consistent.",
    "Course details are not configured.",
    "Wait seven days before rebooking online.",
    "Travel details are not configured.",
    "Hatchback, eleven to twelve thousand.",
    "GitHub is github example. Student Copilot is active.",
    "Game name is not configured.",
    "Friend A is your adviser friend.",
    "Friend B and Friend C, your trio.",
    "Air scatters blue light more than other colours.",
    "Plants turn sunlight, water and air into food.",
    "Gravity pulls things toward each other.",
    "Your router sends data as radio waves.",
    "Consistent beats perfect. Lock in.",
    "One thing at a time. You got this.",
    "Proud of you. Keep going.",
    "Done. I will report in chat.",
    "Set. Confirming in chat.",
    "Checking now. Report in chat.",
    "Cancelled. Nothing set.",
    "Needs your approval in chat first.",
]
INITIAL_PROMPT = (
    "User is talking to twin, his AI assistant. assalam "
    "alaikum, salah, Fajr, gym, Example University, Example Course, Friend A, Friend B, "
    "Friend C, Friend D, Wemmbu, Minecraft, Linphone, Example City. "
    # Flow vocabulary User actually answers with; biasing these
    # exact words fights the busy/updates/now mishears live.
    "Updates, busy, not busy, tell me now, call me back later, "
    "callback, anything else, workout, chest press."
)
# Deterministic fixes for known Whisper name garbles. Word-boundary, case-insensitive.
GLOSSARY = [
    (r"\badam example\b", "User Example"),
    (r"\bazim\b", "User"),
    (r"\bsven\b", "twin"),
    (r"\bha bee bee\b", "friend"),
    (r"\bwemboo\b", "Wemmbu"),
    (r"\bwembu\b", "Wemmbu"),
]
PRONUNCIATION = [("Friend", "friend"), ("friend", "friend"),
                 ("User", "user"), ("Wemmbu", "wem-boo")]

# --- Logging: stdout (launchd) + rotating file ---
# log() is called from TTS threads as well as the event loop: lock it
# (interleaved lines / double rotation), and track bytes written
# instead of tell() (a syscall) on every line.
_log_fh = None
_log_bytes = 0
_log_lock = threading.Lock()
_LOG_MAX_BYTES = 5_000_000


def log(*a):
    global _log_fh, _log_bytes
    now = time.time()
    line = (time.strftime("%H:%M:%S", time.localtime(now))
            + f".{int(now * 1000) % 1000:03d} "
            + " ".join(str(x) for x in a))
    with _log_lock:
        print(line, flush=True)
        try:
            if _log_fh is None:
                _log_fh = open(HERE / "daemon_v2.log", "a", buffering=1)
                _log_bytes = _log_fh.tell()
            if _log_bytes > _LOG_MAX_BYTES:
                _log_fh.close()
                for i in (2, 1):
                    src = HERE / f"daemon_v2.log.{i}"
                    if src.exists():
                        src.replace(HERE / f"daemon_v2.log.{i + 1}")
                (HERE / "daemon_v2.log").replace(HERE / "daemon_v2.log.1")
                _log_fh = open(HERE / "daemon_v2.log", "a", buffering=1)
                _log_bytes = 0
            _log_fh.write(line + "\n")
            _log_bytes += len(line) + 1
        except Exception:
            pass  # logging must never kill the daemon


# --- Instrumentation counters (status file; additive, cheap) ---
_stats: dict[str, int] = {}
_stats_lock = threading.Lock()


def _stat_inc(name: str) -> None:
    with _stats_lock:
        _stats[name] = _stats.get(name, 0) + 1


def stats_snapshot() -> dict:
    with _stats_lock:
        snap = dict(_stats)
    snap["tts_cache_entries"] = len(_tts_cache)
    snap["tts_cache_bytes"] = sum(len(a) for a in _tts_cache.values())
    return snap


def atomic_write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)  # rename is atomic; readers never see half a file


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
# Dots that are not sentence ends: decimals and common abbreviations.
# Splitting "It is 3.5 kg. Really." after "3." fragments TTS/cache.
_NOT_SENTENCE_DOT = re.compile(
    r"(?<=\d)\.(?=\d)|\b(?:Mr|Mrs|Ms|Dr|Prof|St|vs|e\.g|i\.e)\.")


def split_sentences(text: str) -> list[str]:
    protected = _NOT_SENTENCE_DOT.sub(
        lambda m: m.group(0).replace(".", "\x00"), text.strip())
    parts = _SENTENCE_SPLIT.split(protected)
    return [p.replace("\x00", ".") for p in parts if p] or [text.strip()]


def _chunk_long(sentence: str, max_chars: int) -> list[str]:
    """Split one long sentence at clause boundaries. Never drops words:
    joining the chunks with spaces reproduces the sentence."""
    if len(sentence) <= max_chars:
        return [sentence]
    clauses = re.split(r"(?<=[,;:])\s+", sentence)
    chunks, cur = [], ""
    for clause in clauses:
        while len(clause) > max_chars:  # no clause boundary: split on words
            cut = clause.rfind(" ", 0, max_chars)
            if cut <= 0:
                # Single word longer than the cap: hard-split it rather
                # than emitting one huge TTS frame. No characters lost.
                if cur:
                    chunks.append(cur)
                    cur = ""
                chunks.append(clause[:max_chars])
                clause = clause[max_chars:]
                continue
            head, clause = clause[:cut], clause[cut + 1:]
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(head)
        if cur and len(cur) + 1 + len(clause) > max_chars:
            chunks.append(cur)
            cur = clause
        else:
            cur = f"{cur} {clause}" if cur else clause
    if cur:
        chunks.append(cur)
    return chunks or [sentence]


def clean_spoken_text(text: str) -> str:
    """RingBrain wording guard: brain/trigger text can never speak
    friend or call the assistant twin (2026-12-29). Input recognition
    still accepts both words; only spoken output is cleaned."""
    t = text or ""
    t = re.sub(r",\s*friend(?=[.?!])", "", t, flags=re.I)
    t = re.sub(r"\bfriend,\s*", "", t, flags=re.I)
    t = re.sub(r"\s+friend(?=[.?!])", "", t, flags=re.I)
    t = re.sub(r"\bfriend\b", "", t, flags=re.I)
    t = re.sub(r"\btwin\b", lambda m: "RingBrain" if m.group(0)[0].isupper() else "RingBrain", t, flags=re.I)
    t = re.sub(r"\s+([,.!?])", r"\1", t)
    return " ".join(t.split()).strip()


def split_for_speech(text: str, max_chars: int = 90,
                     first_max_chars: int = 48) -> list[str]:
    """Sentences for separate TTS frames; long sentences clause-chunked.
    The first chunk is kept short so first audio is fast and losing the
    first frame (media renegotiation) does not lose the whole message.
    Nothing is truncated: every word of the input is spoken."""
    out: list[str] = []
    for sentence in split_sentences(text):
        limit = first_max_chars if not out else max_chars
        out.extend(_chunk_long(sentence, limit))
    return [c for c in out if c.strip()] or [text.strip()]


_GLOSSARY_COMPILED = [(re.compile(pat, re.IGNORECASE), repl)
                      for pat, repl in GLOSSARY]
_PRONOUNCE_MAP = {"friend": "friend", "user": "user",
                  "wemmbu": "wem-boo"}
_PRONOUNCE_RE = re.compile(r"\b(friend|user|wemmbu)\b", re.IGNORECASE)


_GLOSSARY_TRIGGERS = ("adam", "azim", "sven", "bee", "wem")


def apply_glossary(text: str) -> str:
    low = text.lower()
    if not any(w in low for w in _GLOSSARY_TRIGGERS):
        return text  # common case: no known garble, skip 6 regex subs
    for pat, repl in _GLOSSARY_COMPILED:
        text = pat.sub(repl, text)
    return text


def pronounce(text: str) -> str:
    # Word-boundary + case-insensitive single pass: "user" lowercase
    # (brain replies) now pronounces like "User" and shares its cache
    # entry; substrings inside longer words are untouched.
    low = text.lower()
    if not any(w in low for w in _PRONOUNCE_MAP):
        return text
    return _PRONOUNCE_RE.sub(
        lambda m: _PRONOUNCE_MAP[m.group(1).lower()], text)

# Precache order = likely-first-use order. Prewarm marks ready after
# fillers and precaches in the background (pausing during a call), so
# the identity/hear-me/name parts must land first, not last.
_PRECACHE_PRIORITY = (
    "Yo, RingBrain here.", "Say something.", "I can hear you.",
    "Yes.", "Good.", "Yo.",
    "Your name is User Example.", "I am RingBrain.",
    "Okay.", "Bye.",
    "I did not hear anything.", "Say that again.",
    "Hello User.", "One sec.", "I missed that one.",
)


_precache_texts_cache: tuple[str, ...] | None = None


def precache_texts() -> list[str]:
    """Texts prewarm must synthesise so common/local replies are cache
    hits when spoken. speak() requests split_for_speech() parts one at
    a time, so caching a whole multi-sentence reply is a guaranteed
    miss (6/11 local replies); cache every part instead. Deduped by
    TTS cache key, priority-ordered (see _PRECACHE_PRIORITY).

    Cached: the list is static per process (script config is env at
    import), but write_status() rebuilt it twice per heartbeat/event
    (~4 ms/call measured) and coverage checks rebuilt it again."""
    global _precache_texts_cache
    if _precache_texts_cache is not None:
        return list(_precache_texts_cache)
    seen: set[str] = set()
    out: list[str] = []
    _script_texts = _script_lib.precache_lines() if _script_lib else []
    for text in (FILLERS + COMMON_REPLIES + LOCAL_REPLY_TEXTS
                 + FLOW_REPLY_TEXTS + _script_texts):
        for part in split_for_speech(text):
            key = _tts_cache_key(pronounce(part)) or part.lower()
            if key not in seen:
                seen.add(key)
                out.append(part)
    rank = {t: i for i, t in enumerate(_PRECACHE_PRIORITY)}
    out.sort(key=lambda t: rank.get(t, len(rank)))  # stable
    _precache_texts_cache = tuple(out)
    return list(out)


def precache_texts_for_tts() -> list[str]:
    """Prewarm list for the active TTS source. Edge mode caps network
    precache to the generic priority head (fillers are warmed separately);
    personal local answers synth on first real use, then cache."""
    texts = precache_texts()
    if VOICE_PRESET == "openultron" and OPENULTRON_EDGE:
        return texts[:OPENULTRON_PRECACHE_MAX]
    return texts


def muse_precache_texts() -> list[str]:
    """Exact sentence parts parent must render in Muse voice before a
    muse-only call: filler + common + every local answer + flow lines.
    Whole multi-sentence lines are split because speak() looks up one
    sentence at a time; rendering whole lines would miss."""
    return precache_texts()


def muse_precache_manifest() -> list[dict]:
    """Stable render list for render_muse_precache.py / deploy checks."""
    out = []
    for i, text in enumerate(muse_precache_texts()):
        slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48]
        digest = hashlib.sha256(text.encode()).hexdigest()[:8]
        out.append({"index": i, "id": f"muse-precache-{slug}-{digest}",
                    "text": text, "kind": "precache"})
    return out


def is_echo(transcript: str, last_spoken: str) -> bool:
    """True if transcript is (near-)duplicate of what twin just said.

    Speakerphone echo tell: brain would otherwise reply to twin's greeting.
    """
    norm = lambda s: re.sub(r"[^a-z0-9 ]", "", s.lower()).split()
    t, s = norm(transcript), norm(last_spoken)
    if not t or not s:
        return False
    inter = len(set(t) & set(s))
    overlap = inter / max(len(set(t)), 1)
    # A short intentional phrase contained in a long greeting is NOT
    # echo: User saying "can you hear me" after a greeting containing
    # those words must be answered (2026-12-28). Require the transcript
    # to cover most of what twin said, not merely be a subset of it.
    coverage = inter / max(len(set(s)), 1)
    # Returning twin's question ("how are you" back) is conversation,
    # not echo: exact short local phrases are never dropped.
    if " ".join(t) in globals().get("_LOCAL_FIXED", {}):
        return False
    return overlap >= 0.8 and coverage >= 0.7 and len(t) >= 3


# --- Local instant brain: narrow, known-fact intents only ---
# Whole-utterance match after normalisation, so "what is my name and
# where do I live" (two questions) and anything open-ended falls through
# to the real brain. This never invents facts: identity/greeting/time
# only, all already established. Voice is never authorisation (header).
_LOCAL_FILLER_WORDS = {"twin", "friend", "king", "vamp", "please", "um", "uh", "hey",
                       "yo", "okay", "ok", "so", "like"}


_TOKEN_RE = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)?")
_CONTRACTIONS = {
    "what's": "what is", "whats": "what is", "who's": "who is",
    "whos": "who is", "how's": "how is", "where's": "where is",
    "when's": "when is", "today's": "today", "todays": "today",
    "i'm": "i am", "don't": "do not", "can't": "can not",
    "yeah": "yes", "yea": "yes", "yep": "yes",
    "salaam": "salam", "alaykum": "alaikum",
}


def _normalise_utterance(text: str) -> str:
    """One token pass (was ~20 regex substitutions, ~55 us; now ~4 us).
    Curly apostrophes (Whisper emits them) are folded first, otherwise
    "what\u2019s my name" tokenised to "what s my name" and missed the
    local brain entirely, costing a full brain turn."""
    words: list[str] = []
    for tok in _TOKEN_RE.findall(
            (text or "").lower().replace("\u2019", "'")):
        words.extend(_CONTRACTIONS.get(tok, tok).split())
    while words and words[0] in _LOCAL_FILLER_WORDS:
        words.pop(0)
    while words and words[-1] in _LOCAL_FILLER_WORDS:
        # "are you twin" / "is this twin": twin completes the intent,
        # stripping it made those table keys unreachable (slow brain).
        if words[-1] == "twin" and " ".join(words[:-1]) in (
                "are you", "is this", "who is"):
            break
        words.pop()
    t = " ".join(words)
    if "salamu" in t:
        t = (t.replace("assalamu alaikum", "assalam alaikum")
              .replace("as salamu alaikum", "assalam alaikum"))
    return t


# Date-bounded local facts: true as established in December 2026, with
# no known expiry-safe date after that (User was 17 in Dec 2026, exact
# birthday not recorded here; certificate/gym/workout routines can
# change). Inside December 2026 they answer instantly with dated
# wording; outside it they fall through to the real brain, which can
# check current memory/calendar. Never answer these stale.
_DEC2026_REPLIES = {
    "how old am i": "Your age is not configured.",
    "what is my age": "Your age is not configured.",
    "tell me my age": "Your age is not configured.",
    "how old is user": "Your age is not configured.",
    "am i configured": "Yes. Your age is not configured.",
    "am i configured": "Yes. Your age is not configured.",
    "when are certificates":
        "In December, certificates were at twelve. "
        "Monday, Wednesday and Friday.",
    "what days are certificates":
        "In December, certificates were at twelve. "
        "Monday, Wednesday and Friday.",
    "what is my certificate schedule":
        "In December, certificates were at twelve. "
        "Monday, Wednesday and Friday.",
    "when is gym":
        "In December, gym was in the morning. No fixed time.",
    "what time is gym":
        "In December, gym was in the morning. No fixed time.",
    "when do i go to the gym":
        "In December, gym was in the morning. No fixed time.",
    "what workout do i do":
        "Workout A only. "
        "We do not chase PRs, we chase consistent.",
    "what is my workout":
        "Workout A only. "
        "We do not chase PRs, we chase consistent.",
    "workout a or b":
        "Workout A only. "
        "We do not chase PRs, we chase consistent.",
    # Specific/next-instance schedule questions ("when is my NEXT
    # certificate", "gym tomorrow") deliberately absent: they need
    # today's calendar and fall through to the brain.
}


def _in_dec_2026(now) -> bool:
    import datetime
    now = now or datetime.datetime.now()
    return now.year == 2026 and now.month == 12


_LOCAL_FIXED = {
    "what is my name": "Your name is User Example.",
    "what is my full name": "Your name is User Example.",
    "who am i": "Your name is User Example.",
    "say my name": "Your name is User Example.",
    "tell me my name": "Your name is User Example.",
    "what is your name": "I am RingBrain.",
    "what is your full name": "I am RingBrain.",
    "who are you": "I am RingBrain.",
    "what are you": "I am RingBrain.",
    "are you twin": "Yeah, RingBrain here.",
    "is this twin": "Yeah, RingBrain here.",
    "who is this": "Yeah, RingBrain here.",
    "who is calling": "Yeah, RingBrain here.",
    "are you an ai": "I am an AI. Not a human.",
    "are you ai": "I am an AI. Not a human.",
    "are you a robot": "I am an AI. Not a human.",
    "are you human": "I am an AI. Not a human.",
    "are you real": "I am an AI. Not a human.",
    "what can you do":
        "I can answer and help you plan. Ask me something.",
    "what do you do":
        "I can answer and help you plan. Ask me something.",
    "how can you help":
        "I can answer and help you plan. Ask me something.",
    "how can you help me":
        "I can answer and help you plan. Ask me something.",
    # Honest connection status: a local answer proves the daemon,
    # STT and TTS are up. It does NOT prove the parent Muse brain
    # is polling, so never claim that here.
    "are you connected":
        "The call is connected. "
        "This fast answer is local, not my main brain.",
    "is the brain connected":
        "The call is connected. "
        "This fast answer is local, not my main brain.",
    "is your brain connected":
        "The call is connected. "
        "This fast answer is local, not my main brain.",
    "are you connected to your brain":
        "The call is connected. "
        "This fast answer is local, not my main brain.",
    "are you awake": "Yes. I can hear you.",
    "can you hear me": "Yes. I can hear you.",
    "do you hear me": "Yes. I can hear you.",
    "are you there": "Yes. I can hear you.",
    "hello": "Yo.",
    "hi": "Yo.",
    "assalam alaikum": "Wa alaikum assalam.",
    "salam alaikum": "Wa alaikum assalam.",
    "salam": "Wa alaikum assalam.",
    "how are you": "I am good. How are you?",
    "how are you doing": "I am good. How are you?",
    "are you okay": "I am good. How are you?",
    "how is it going": "All good. What is up?",
    "thank you": "Anytime.",
    "thanks": "Anytime.",
    "bye": "Bye. Talk soon.",
    "goodbye": "Bye. Talk soon.",
    "bye bye": "Bye. Talk soon.",
    "good night": "Bye. Talk soon.",
    "hang up": "Bye. Talk soon.",
    "where do i live": "You live in Example City.",
    "what city do i live in": "You live in Example City.",
    "where is my home": "You live in Example City.",
    # No "am i in perth" alias either: current location != home.
    # "Online" gets the same honest local-not-brain answer as
    # "connected": daemon up does not prove parent brain polling.
    "are you online":
        "The call is connected. "
        "This fast answer is local, not my main brain.",
    "yes i can hear you": "Good. I can hear you too.",
    "i can hear you": "Good. I can hear you too.",
    "got it i can hear you": "Good. I can hear you too.",
    "what is up": "All good. What is up?",
    "say something": "I am here. Say something.",
    "are you working": "Yes. I am working.",
    "is it working": "Yes. I am working.",
    "test": "Yes. I am working.",
    "testing": "Yes. I am working.",
    "stop": "Bye. Talk soon.",
    "louder": "I cannot change my volume. Move the phone closer.",
    "speak louder": "I cannot change my volume. Move the phone closer.",
    "are you listening": "Yes. I can hear you.",
    "hello hello": "Yo.",
    "good morning": "Yo.",
    "good afternoon": "Yo.",
    "good evening": "Yo.",
    "who is calling me": "Yeah, RingBrain here.",
    # No "where am i" alias: current location is not home city;
    # that falls through to the real brain.
    # 2026-12-29 speed pass: whole-utterance live-asked facts only.
    "what is my school": "Example Senior High School. You finished there.",
    "which school did i go to": "Example Senior High School. You finished there.",
    "where did i go to school": "Example Senior High School. You finished there.",
    "what laptop do i have": "Example laptop.",
    "what macbook do i have": "Example laptop.",
    "what phone do i have": "Example phone.",
    "what iphone do i have": "Example phone.",
    "who is my favourite rapper": "Example artist.",
    "who is my favorite rapper": "Example artist.",
}


# 2026-12-29 script expansion (User: bigger script = faster,
# brain novel only outside script). Whole-utterance aliases only;
# a second question, opinion, action or dynamic detail attached
# makes the normalised text miss every key -> brain novel.
_LOCAL_FIXED.update({
    "how tall am i": "About one eighty centimetres.",
    "what is my height": "About one eighty centimetres.",
    "where am i from": "Example background, living in Example City.",
    "what is my background": "Example background, living in Example City.",
    "what languages do i speak": "English.",
    "do i speak arabic": "English.",
    "what is my mum name": "Your mum is Example Mum.",
    "what is my mums name": "Your mum is Example Mum.",
    "who is my mum": "Your mum is Example Mum.",
    "where does my dad work": "Family details are not configured.",
    "what does my dad do": "Family details are not configured.",
    "what does my brother play": "Family details are not configured.",
    "what is my brother name": "I do not have his name recorded.",
    "what is my brothers name": "I do not have his name recorded.",
    "when did i finish school":
        "Example Senior High School. Finished twenty twenty six.",
    "which campus": "Bentley campus, Example City.",
    "what campus am i at": "Bentley campus, Example City.",
    "what exercises are in workout a":
        "Shoulder press, chest press, lat pulldown, leg press.",
    "what is in workout a":
        "Shoulder press, chest press, lat pulldown, leg press.",
    "how did i get into carti":
        "Whole Lotta Red first, then I Am Music.",
    "what is my favourite carti song":
        "Stop Breathing, from Whole Lotta Red.",
    "what is my favorite carti song":
        "Stop Breathing, from Whole Lotta Red.",
    "do i like drake": "Music preferences are not configured.",
    "carti or yeat": "Music preferences are not configured.",
    "what airpods do i have": "AirPods five, no noise cancelling.",
    "what console do i have": "PlayStation four and a Lenovo monitor.",
    "what is my goal": "Software engineer, then your own tech company.",
    "what do i want to be": "Software engineer, then your own tech company.",
    "why do you work hard": "Retire your parents and make them proud.",
    "what is my prayer goal": "Five daily prayers, Fajr consistent.",
    "what is my github": "GitHub is github example. Student Copilot is active.",
    "what is my github name":
        "GitHub is github example. Student Copilot is active.",
    "what is my minecraft name": "Game name is not configured.",
    "who is alim": "Friend A is your adviser friend.",
    "who are my friends": "Friend B and Friend C, your trio.",
    "why is the sky blue":
        "Air scatters blue light more than other colours.",
    "what is photosynthesis":
        "Plants turn sunlight, water and air into food.",
    "what is gravity": "Gravity pulls things toward each other.",
    "how does wifi work": "Your router sends data as radio waves.",
    "how does wi fi work": "Your router sends data as radio waves.",
    "motivate me": "Consistent beats perfect. Lock in.",
    "i need motivation": "Consistent beats perfect. Lock in.",
    "i am stressed": "One thing at a time. You got this.",
})

# Dated facts: (reply, last valid date Example City). After expiry the
# question falls through to brain novel, never answered stale.
_DATED_LOCAL = {
    "what is my course": ("Example Course at Example University, starts February fifteenth.", (2027, 2, 15)),
    "what course am i doing": ("Example Course at Example University, starts February fifteenth.", (2027, 2, 15)),
    "when does my course start": ("Example Course at Example University, starts February fifteenth.", (2027, 2, 15)),
    "when does uni start": ("Example Course at Example University, starts February fifteenth.", (2027, 2, 15)),
    "what are my units": ("Communication, academic writing, maths, and science.", (2027, 7, 1)),
    "which units am i doing": ("Communication, academic writing, maths, and science.", (2027, 7, 1)),
    "when is class registration": ("Class registration opens January sixth.", (2027, 1, 6)),
    "when do classes open": ("Class registration opens January sixth.", (2027, 1, 6)),
    "when is census": ("Census date is March twelfth.", (2027, 3, 12)),
    "when is the careers fair": ("Careers fair March fifth at Example Stadium.", (2027, 3, 5)),
    "what gym do i go to": ("Example Gym.", (2027, 6, 30)),
    "which gym": ("Example Gym.", (2027, 6, 30)),
    "what is my weight goal": ("Goal is seventy kilos by mid twenty twenty seven.", (2027, 6, 30)),
    "how much do i weigh": ("Around sixty kilos right now. Food is the bottleneck.", (2027, 1, 31)),
    "what is my weight": ("Around sixty kilos right now. Food is the bottleneck.", (2027, 1, 31)),
    "what muscle is lagging": ("Chest is lagging, arms are doing great.", (2027, 2, 28)),
    "what is my favourite song": ("Example Song.", (2027, 3, 31)),
    "what is my favorite song": ("Example Song.", (2027, 3, 31)),
    "what is my playlist": ("Dumbo chill sleep. One new song Mondays.", (2027, 6, 30)),
    "where do i work": ("Work details are not configured.", (2027, 3, 31)),
    "when does zad start": ("Course details are not configured.", (2027, 1, 17)),
    "when can i rebook my driving test": ("Wait seven days before rebooking online.", (2027, 1, 5)),
    "when is the egypt trip": ("Travel details are not configured.", (2027, 7, 31)),
    "what car do i want": ("Hatchback, eleven to twelve thousand.", (2027, 12, 31)),
    "what are we doing on the thirty first":
        ("Fireworks in Example City, December thirty first, with family.", (2026, 12, 31)),
    "what is happening on new years eve":
        ("Fireworks in Example City, December thirty first, with family.", (2026, 12, 31)),
}


def local_reply(text: str, now=None, last_spoken: str = "",
                normalised: str | None = None) -> str | None:
    """Instant answer for a narrow known intent, else None (-> brain).

    `now` is a datetime for time/date answers (injectable for tests);
    defaults to Mac local time (Example City). `normalised` lets the caller
    share one _normalise_utterance() across reply/action/payload."""
    t = _normalise_utterance(text) if normalised is None else normalised
    if not t:
        return None
    if (_script_lib is not None and _script_session is not None
            and _script_lib.is_end_phrase(text)):
        return _script_session.pick("bye")
    if t in _LOCAL_FIXED:
        return _LOCAL_FIXED[t]
    if _script_lib is not None and _script_session is not None:
        if t in ("hello", "hi", "hello hello", "good morning",
                 "good afternoon", "good evening"):
            return _script_session.pick("greeting")
        if t in ("thank you", "thanks"):
            return _script_session.pick("thanks_reply")
    if t in _DEC2026_REPLIES:
        # Expired bounded fact -> brain, never a stale local answer.
        return _DEC2026_REPLIES[t] if _in_dec_2026(now) else None
    if t in _DATED_LOCAL:
        import datetime
        reply, (y, mo, dd) = _DATED_LOCAL[t]
        today = (now or datetime.datetime.now()).date()
        return reply if today <= datetime.date(y, mo, dd) else None
    if t in ("repeat", "repeat that", "say that again", "say it again",
             "can you repeat that", "what did you say", "slower",
             "speak slower", "can you speak slower"):
        # Repeat twin's last substantive line, capped at a sentence
        # boundary (a raw [:220] cut mid-word); never echo a filler
        # or the timeout line (repeating it loops "say it again").
        # No memory -> honest fallback, still local/fast.
        last = (last_spoken or "").strip()
        if last and last not in FILLERS + [STILL_FILLER, LATE_FILLER,
                                           BRAIN_TIMEOUT_REPLY]:
            return shorten_opening(last, 220)
        return "Say that again."
    if t in ("what time is it", "what time", "what is the time",
             "what time is it now",
             "tell me the time", "what is the time now",
             "what time is it in perth"):
        import datetime
        now = now or datetime.datetime.now()
        hour = now.hour % 12 or 12
        ampm = "AM" if now.hour < 12 else "PM"
        # Mac local clock is Example City (existing assumption, see docstring).
        return f"It is {hour}:{now.minute:02d} {ampm}."
    if t in ("what day is it", "what is today", "what is the date",
             "what date is it", "what day is it today",
             "what is today date", "what is the day today"):
        import datetime
        now = now or datetime.datetime.now()
        return f"Today is {now.strftime('%A %d %B')}."
    if t in ("what day is tomorrow", "what is tomorrow"):
        import datetime
        now = now or datetime.datetime.now()
        tomorrow = now + datetime.timedelta(days=1)
        return f"Tomorrow is {tomorrow.strftime('%A %d %B')}."
    if t in ("what month is it", "what is the month"):
        import datetime
        now = now or datetime.datetime.now()
        return f"It is {now.strftime('%B %Y')}."
    if t in ("what year is it", "what is the year"):
        import datetime
        now = now or datetime.datetime.now()
        return f"It is {now.year}."
    if _script_lib is not None:
        # Obvious structured captures only (gym log/rest, reminder,
        # wake, snooze); novel/opinion/action stays needs_brain.
        try:
            r = _script_lib.match(text, _script_session)
            if not r["needs_brain"] and r["action"] in (
                    "gym_log", "rest_timer", "gym_done", "reminder",
                    "wake_set", "snooze", "prayer_reminder",
                    "chat_fallback"):
                return r["reply"]
        except Exception:
            pass
    return None


def local_action(text: str, normalised: str | None = None) -> str | None:
    """Side-effect-free intent tag for the converse loop. "stop"/bye
    end twin's listening loop after the reply (daemon cannot hang up;
    User still ends the call). Voice never authorises anything else."""
    t = _normalise_utterance(text) if normalised is None else normalised
    if _script_lib is not None and _script_lib.is_end_phrase(text):
        return "end_converse"
    if t in ("stop", "bye", "goodbye", "bye bye", "good night",
             "hang up", "hang up please", "please hang up",
             "bye hang up", "hang up bye", "close the call",
             "end the call"):
        return "end_converse"
    return None


def is_garbled_transcript(text: str) -> bool:
    """Whisper non-speech markers only: a whole transcript wrapped in
    brackets/parens ("[inaudible]", "[Music]", "(silence)") is noise,
    not words User said. Takes the local unheard path (no filler, no
    brain turn). Real speech containing brackets mid-sentence, and
    bare words like "music", are NOT garbled."""
    s = (text or "").strip()
    return bool(re.fullmatch(r"[\[(][^\])]{1,40}[\])]\.?", s))

# --- Daemon-local natural flow (2026-12-28) ---
# Common update-call turns run HERE, not in the parent brain: parent
# render+copy took ~11 s and died when the parent turn ended. Only
# real questions return needs_brain=True. Fixed replies are exact
# Muse precache lines; updates arrive precached via trigger.json.
FLOW_GREETING = "Hello User."
FLOW_HOW_ARE_YOU = "How are you?"
FLOW_BUSY_ASK = ("Are you busy? I have some updates. "
                 "Want me to tell you what's going on?")
FLOW_BUSY_ASK_SHORT = "Are you busy? Want the updates now?"
FLOW_ANYTHING_ELSE = ("That's everything from me. "
                      "Anything else you need?")
FLOW_ENDING = "Perfect. Talk soon."
FLOW_WHEN_ASK = "No worries. When should I call you back?"
_FLOW_YES = {"yes", "yeah", "yep", "yup", "sure", "okay", "ok",
             "alright", "fine", "please", "go ahead", "go on",
             "tell me", "sounds good", "not busy", "i am not busy",
             "im not busy", "not busy tell me", "i am free",
             "im free", "free", "free now"}
_FLOW_BUSY = {"busy", "i am busy", "im busy", "not now", "later",
              "call me later", "call later", "no", "nah", "nope",
              "cant talk", "can not talk", "bad time",
              "not a good time", "driving", "with people"}
_FLOW_ACK = {"okay", "ok", "got it", "thanks", "thank you", "good",
             "great", "perfect", "nice", "alright", "yes", "yeah",
             "sure", "anything else", "what else", "is that all",
             "that is all", "thats all"}
_FLOW_NOTHING = {"no", "nah", "nope", "nothing", "nothing else",
                 "no thanks", "that is all", "thats all", "all good",
                 "i am good", "im good", "bye", "goodbye"}
_FLOW_QUESTION_START = ("what", "why", "how", "when", "who", "where",
                        "can you", "could you", "do you", "did you",
                        "is it", "is there", "are there", "will you",
                        "should i")


def _flow_norm(text: str) -> str:
    """Normalise keeping ack words (okay/yes) the local brain strips.
    Edge vocatives are dropped ("bye friend" -> "bye", "twin yes" ->
    "yes") so exact flow matches work the way User actually talks;
    a lone "friend" is kept (it is the whole utterance)."""
    words = []
    for tok in _TOKEN_RE.findall(
            (text or "").lower().replace("\u2019", "'")):
        words.extend(_CONTRACTIONS.get(tok, tok).split())
    words = [w for w in words if w not in ("um", "uh", "please")]
    while len(words) > 1 and words[0] in ("twin", "friend", "hey", "yo"):
        words.pop(0)
    while len(words) > 1 and words[-1] in ("twin", "friend"):
        words.pop()
    # Emphasis repeats ("yes yes", "now now") are one intent.
    dedup = []
    for w in words:
        if not dedup or dedup[-1] != w:
            dedup.append(w)
    return " ".join(dedup)


def _flow_is_question(text: str, norm: str) -> bool:
    return "?" in (text or "") or norm.startswith(_FLOW_QUESTION_START)


def _flow_result(reply, state, needs_brain=False, done=False,
                 intent=None, action=None, delivered=False,
                 updates_pending=False):
    return {"reply": reply, "state": state, "needs_brain": needs_brain,
            "done": done, "intent": intent, "action": action,
            "delivered": delivered,
            "updates_pending": updates_pending}


def _wants_updates(s: str, explicit: bool = False) -> bool:
    """Obvious yes/now intent only; anything ambiguous goes brain.
    Negation/busy/later wins over the keyword scan: "busy now",
    "tell me later" and "now is not good" contain now/tell-me but
    mean the opposite (part A exact-transcript probe: all three
    delivered the updates). "tell me"/"now" only count as bare
    update requests, never with another topic attached ("now tell
    me about my friend" is free conversation for the brain)."""
    # Negated want/go/hear/run veto FIRST: "I do not want the
    # updates" / "don't go ahead" contain the positive substrings
    # and delivered the updates (cycle2 audit, critical).
    if re.search(r"\b(do not|dont|never|no|not)\b[^.]{0,24}"
                 r"\b(want|hear|go ahead|go on|run through|updates|"
                 r"tell me)\b", s) or re.search(
                     r"\b(stop|skip)( the)? updates\b", s):
        # ...unless the negation is the free/busy idiom itself.
        if "not busy" not in s:
            return False
    if re.search(r"\b(not now|not right now|not free|do not tell|"
                 r"dont tell|no updates|not yet|call back|"
                 r"call me back|call later|later|bad time|"
                 r"not good|driving|with people|cant talk|"
                 r"can not talk|never mind|forget it|no thanks|"
                 r"no thank you)\b", s):
        # "not driving / not with people, tell me" is free, not busy.
        if not re.search(r"\b(not|no) (driving|with people)\b", s):
            return False
        if re.search(r"\b(later|not now|bad time|cant talk|"
                     r"can not talk)\b", s):
            return False
    # Greeting/wellbeing context: bare okay/fine/yes answers "how
    # are you", it does not consent to updates. Explicit only there.
    if explicit and s in ("yes", "yeah", "yep", "yup", "sure",
                          "okay", "ok", "alright", "fine", "please",
                          "sounds good"):
        return False
    if "busy" in s.split() and "not busy" not in s:
        return False
    if s in _FLOW_YES or "not busy" in s:
        return True
    if re.search(r"\b(i am free|im free|free now)\b", s):
        return True
    if re.search(r"\b(go ahead|hear them|run through|"
                 r"what is going on|whats going on|"
                 r"what is up|whats up)\b", s):
        return True
    # Bare tell-me / tell-me-now / tell-me-the-updates only.
    if re.fullmatch(r"(yes |yeah |okay |ok |sure |actually )?"
                    r"tell me( now| the updates| them| it)?", s):
        return True
    if s in ("updates", "update", "the update") or \
            re.fullmatch(r"(what|which) updates( are there)?", s) or \
            re.search(r"\b(the updates|hear the updates|"
                      r"want the updates|updates please)\b", s):
        return True
    # Bare now / so-now / yes-now (v3 transcript "So now, it would
    # be..." delivered; "what is happening now" must not).
    if re.fullmatch(r"(yes |yeah |okay |ok |sure |so |right )?"
                    r"now( please)?", s):
        return True
    if re.fullmatch(r"so now( it would be| then)?", s):
        return True
    if re.fullmatch(r"go on( then)?", s):
        return True
    # Exact obvious-yes variants probed 2026-12-28 cycle2: these
    # fell to a slow brain turn despite being unambiguous in the
    # ask_busy context. Exact-match only; a topic attached
    # ("quickly tell me about gym") still goes brain.
    return s in ("yes but quickly", "yeah but quickly", "quickly",
                 "make it quick", "keep it quick", "yes quickly",
                 "can talk now", "i can talk now", "talk now",
                 "speak now", "yes what are they",
                 "yeah what are they", "what are they")


def _is_busy(s: str) -> bool:
    # Negated callback is the opposite of busy-callback: never
    # answer "don't call me later" with "when should I call back?"
    if re.search(r"\b(do not|dont|never|no) (call|ring)\b", s):
        return False
    # Degree-qualified busy is ambiguous -> brain, not callback.
    if re.search(r"\b(not really|not that|not too|not very|"
                 r"barely|hardly) busy\b", s):
        return False
    # Explicit override ("busy but tell me now") -> brain decides.
    if "busy" in s.split() and re.search(
            r"\b(tell me now|go ahead|anyway|tell me anyway)\b", s):
        return False
    # later/not-now wins over not-busy ("not busy but later").
    if re.search(r"\b(later|not now|not right now|call back|"
                 r"call me back)\b", s) and not re.search(
                     r"\b(do not|dont|never|no) (call|ring)\b", s):
        return True
    if "not busy" in s:
        return False
    # Strip negated circumstances before the keyword scan.
    s2 = re.sub(r"\b(not|no) (driving|with people|busy)\b", " ", s)
    return s in _FLOW_BUSY or s in ("no thanks", "no thank you",
                                    "not right now") or bool(re.search(
        r"\b(busy|not now|not right now|not yet|do not tell|"
        r"no updates|later|call back|call me back|"
        r"bad time|not good|driving|with people|cant talk|"
        r"can not talk)\b", s2))


def _is_yes(s: str) -> bool:
    """Pure confirmation for confirm_time: yes-variants with no new
    instruction attached ("yeah sounds good", "okay perfect"). A yes
    carrying a change ("yes but at nine") is not pure and falls to
    the callback re-parse instead of emitting the old time."""
    # Pure confirmations ONLY. _FLOW_YES also holds update-consent
    # ("not busy", "tell me", "free now") which in confirm_time
    # means deliver/cancel, the opposite of confirming a callback.
    return bool(re.fullmatch(
        r"(yes|yeah|yep|yup|sure|okay|ok|perfect|great|alright|fine)"
        r"( sounds good| perfect| great| thanks| thank you)?"
        r"|sounds good|that sounds good|that works|works for me", s))


def parse_flow_trigger(data) -> dict | None:
    """Validate trigger flow config. Returns None unless flow=true.
    updates: list of strings, or {text, audio:{manifest}} dicts whose
    exact Muse audio the parent pre-rendered into audio_inbox/.
    Caps bound a malformed trigger; text is spoken, never executed."""
    if not isinstance(data, dict):
        return None
    flow = data.get("flow")
    if flow is not True and str(flow).lower() not in ("true", "1", "yes"):
        return None
    raw = data.get("updates") or []
    if not isinstance(raw, list):
        raw = []
    updates, manifests = [], []
    for item in raw[:10]:
        if isinstance(item, str) and item.strip():
            updates.append(" ".join(item.split())[:500])
            manifests.append(None)
        elif isinstance(item, dict) and str(item.get("text") or "").strip():
            updates.append(" ".join(str(item["text"]).split())[:500])
            audio = item.get("audio")
            manifests.append(audio if isinstance(audio, dict) else None)
    return {"updates": updates, "update_audio": manifests,
            "category": str(data.get("category") or "done")[:40],
            "greeting": shorten_opening(
                str(data.get("message") or FLOW_GREETING))}


def flow_missing_precache(updates, update_audio=None) -> list[str]:
    """Sentence parts of updates with no exact Muse audio cached.
    Updates carrying their own audio manifest are covered whole."""
    missing = []
    for i, text in enumerate(updates or []):
        if update_audio and i < len(update_audio) and update_audio[i]:
            continue
        for part in split_for_speech(text):
            if not muse_cache_peek(part) and part not in missing:
                missing.append(part)
    return missing


_WORD_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                 "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                 "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20,
                 "thirty": 30, "forty": 40, "forty five": 45,
                 "twenty five": 25, "thirty five": 35,
                 "sixty": 60, "ninety": 90, "an": 1, "a": 1}
_RELATIVE_CONFIRM = {5: "five", 10: "ten", 15: "fifteen", 20: "twenty",
                     30: "thirty", 45: "forty five"}


def parse_callback_time(text, now=None):
    """Spoken callback time -> (status, when, confirm_text).
    status ok|ambiguous|past|quiet_hours. Example City time; quiet
    23:00-07:00 refused. Confirm text is an exact precache template
    when possible (relative / on-the-hour), else generic confirm;
    the exact datetime always goes in the intent for the parent."""
    import datetime
    from zoneinfo import ZoneInfo
    try:
        tz = ZoneInfo(LOCAL_TIMEZONE)
    except Exception as exc:
        raise ValueError(
            f"TWIN_TIMEZONE must be a valid IANA timezone, got "
            f"{LOCAL_TIMEZONE!r}") from exc
    now = now or datetime.datetime.now(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    now = now.astimezone(tz)
    s = " " + re.sub(r"[^a-z0-9': ]+", " ",
                     str(text or "").lower().replace("'", "")) + " "
    s = re.sub(r"\s+", " ", s)

    def finish(when, confirm=None, allow_soon=False):
        # allow_soon: an explicit relative time ("in one minute") is
        # intentionally near; the 2-minute past guard is only for
        # clock times that may already have gone by today.
        if when <= now + datetime.timedelta(
                minutes=0 if allow_soon else 2):
            return ("past", when,
                    "That time has already passed. "
                    "Want me to call tomorrow at that time, "
                    "or pick another time?")
        if when.hour >= 23 or when.hour < 7:
            return ("quiet_hours", when,
                    "That time is in quiet hours. "
                    "Seven in the morning, or updates in chat?")
        if confirm is None:
            day = "today" if when.date() == now.date() else "tomorrow"
            if when.minute == 0 and 7 <= when.hour <= 22:
                confirm = (f"Okay, I will call you {day} at "
                           f"{_HOUR_WORDS[when.hour % 12]} "
                           f"{'A M' if when.hour < 12 else 'P M'}, "
                           "Example City time. Sound good?")
            else:
                confirm = ("Okay, I will call you at that time, "
                           "Example City time. Sound good?")
        return ("ok", when, confirm)

    # Bare/after relative too (live 2026-12-29: "10 minutes" and
    # "30 minutes" in ask_when looped "I need a time" because only
    # "in X minutes" parsed; "after five minutes" same).
    m = re.search(r"\b(?:in |after )?(\d+|one|two|three|four|five|"
                  r"six|seven|eight|nine|ten|eleven|twelve|fifteen|"
                  r"twenty five|twenty|thirty five|thirty|"
                  r"forty five|sixty|ninety|an|a) "
                  r"(minute|minutes|min|mins|hour|hours)\b", s)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() \
            else _WORD_NUMBERS[m.group(1)]
        if n <= 0:
            return ("ambiguous", None,
                    "I need a time. In thirty minutes, "
                    "or tonight at eight?")
        if m.group(2).startswith("hour"):
            confirm = ("Okay, I will call you in one hour. Sound good?"
                       if n == 1 else
                       "Okay, I will call you in two hours. Sound good?"
                       if n == 2 else None)
            return finish(now + datetime.timedelta(hours=n), confirm,
                          allow_soon=True)
        confirm = (f"Okay, I will call you in {_RELATIVE_CONFIRM[n]} "
                   "minutes. Sound good?" if n in _RELATIVE_CONFIRM
                   else None)
        return finish(now + datetime.timedelta(minutes=n), confirm,
                      allow_soon=True)
    if re.search(r"\bhalf an hour\b", s):
        return finish(now + datetime.timedelta(minutes=30),
                      "Okay, I will call you in thirty minutes. "
                      "Sound good?", allow_soon=True)
    if re.search(r"\b(in )?an hour\b", s):
        return finish(now + datetime.timedelta(hours=1),
                      "Okay, I will call you in one hour. Sound good?",
                      allow_soon=True)
    if re.search(r"\bin a minute\b", s):
        return finish(now + datetime.timedelta(minutes=1),
                      allow_soon=True)

    day_offset = 1 if re.search(r"\btomorrow\b", s) else \
        0 if re.search(r"\b(today|tonight)\b", s) else None
    part = None
    for word in ("morning", "afternoon", "evening", "night", "tonight"):
        if re.search(rf"\b{word}\b", s):
            part = "evening" if word in ("night", "tonight") else word
            break
    hour = minute = meridiem = None
    _HOUR_WORD = (r"one|two|three|four|five|six|seven|eight|nine|"
                  r"ten|eleven|twelve")
    # Word clock first: "at eight thirty" used to match the digit/at
    # patterns below on the hour alone and silently drop the minutes
    # (callback set for 8:00 instead of 8:30).
    m = re.search(rf"\b(?:at |around |by )?(\d{{1,2}}|{_HOUR_WORD}) "
                  r"(oh five|fifteen|thirty|forty five)"
                  r"(?:\s*(am|pm))?\b", s)
    if m:
        hour = int(m.group(1)) if m.group(1).isdigit() \
            else _WORD_NUMBERS[m.group(1)]
        minute = {"oh five": 5, "fifteen": 15, "thirty": 30,
                  "forty five": 45}[m.group(2)]
        meridiem = m.group(3)
    if hour is None:
        m = re.search(rf"\bquarter to (\d{{1,2}}|{_HOUR_WORD})"
                      r"(?:\s*(am|pm))?\b", s)
        if m:
            h = int(m.group(1)) if m.group(1).isdigit() \
                else _WORD_NUMBERS[m.group(1)]
            hour, minute, meridiem = (h - 1) % 12 or 12, 45, m.group(2)
    if hour is None:
        m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", s)
        if m:
            hour, minute, meridiem = int(m.group(1)), \
                int(m.group(2) or 0), m.group(3)
    if hour is None:
        m = re.search(rf"\b(quarter|half) past (\d{{1,2}}|{_HOUR_WORD})"
                      r"(?:\s*(am|pm))?\b", s)
        if m:
            hour = int(m.group(2)) if m.group(2).isdigit() \
                else _WORD_NUMBERS[m.group(2)]
            minute = 15 if m.group(1) == "quarter" else 30
            meridiem = m.group(3)
    if hour is None:
        m = re.search(r"\b(?:at|around|by) (\d{1,2})(?::(\d{2}))?\b", s)
        if m:
            hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if hour is None:
        m = re.search(r"\b(\d{1,2}):(\d{2})\b", s)
        if m:
            hour, minute = int(m.group(1)), int(m.group(2))
    if hour is None:
        m = re.search(r"\b(?:at|around|by) (one|two|three|four|five|"
                      r"six|seven|eight|nine|ten|eleven|twelve)\b", s)
        if m:
            hour, minute = _WORD_NUMBERS[m.group(1)], 0
    if hour is None:
        if part and day_offset is not None:
            default = {"morning": 9, "afternoon": 14, "evening": 19}[part]
            when = (now + datetime.timedelta(days=day_offset)).replace(
                hour=default, minute=0, second=0, microsecond=0)
            return finish(when)
        return ("ambiguous", None,
                "I need a time. In thirty minutes, "
                "or tonight at eight?")
    if hour > 23 or minute > 59:
        return ("ambiguous", None,
                "I did not catch that time. "
                "Say it like eight pm, or in thirty minutes.")

    def at(day, h):
        return (now + datetime.timedelta(days=day)).replace(
            hour=h, minute=minute, second=0, microsecond=0)

    if meridiem:
        h24 = hour % 12 + (12 if meridiem == "pm" else 0)
        when = at(day_offset or 0, h24)
        if day_offset is None and when <= now + datetime.timedelta(
                minutes=2):
            when = at(1, h24)
        return finish(when)
    if hour > 12:
        when = at(day_offset or 0, hour)
        if day_offset is None and when <= now + datetime.timedelta(
                minutes=2):
            when = at(1, hour)
        return finish(when)
    if part:
        h24 = hour % 12 + (0 if part == "morning" else 12)
        return finish(at(day_offset or 0, h24))
    if day_offset is not None:
        return ("ambiguous", None,
                "I need a time. In thirty minutes, "
                "or tonight at eight?")
    candidates = [at(0, hour % 12), at(0, hour % 12 + 12),
                  at(1, hour % 12), at(1, hour % 12 + 12)]
    future = [c for c in candidates
              if c > now + datetime.timedelta(minutes=2)]
    within = [c for c in future
              if c <= now + datetime.timedelta(hours=12)]
    if len(within) == 1:
        return finish(within[0])
    if len(within) >= 2:
        return ("ambiguous", None,
                "I need a time. In thirty minutes, "
                "or tonight at eight?")
    return finish(future[0])


class LocalFlow:
    """Daemon-local update-call state machine. Pure logic, no I/O:
    converse() speaks reply, writes intent to callback_intent.json,
    and only brain turns (needs_brain) wait on the parent."""

    def __init__(self, updates, category="done"):
        self.updates = list(updates or [])
        self.category = category or "done"
        self.state = "greeting"  # greeting just spoken by converse
        self._pending_when = None
        self._pending_confirm = ""
        self._intent_emitted = False
        self._resume_state = None
        self._delivered = False
        self._after_brain = False

    def _pick(self, pool, fallback):
        if _script_lib is not None and _script_session is not None:
            try:
                return _script_session.pick(pool)
            except Exception:
                pass
        return fallback

    @property
    def updates_pending(self):
        return bool(self.updates) and not self._delivered

    def _brain(self, resume_state="free"):
        self._resume_state = resume_state
        return _flow_result("", self.state, needs_brain=True,
                            updates_pending=self.updates_pending)

    def resume_after_brain(self):
        """No scripted resume prompt: brain answer ends the turn,
        next utterance is free conversation (updates still pending
        are flagged in heard.json for the parent). Callback states
        keep their state so a spoken time still parses."""
        state, self._resume_state = self._resume_state, None
        if self.state in ("ask_when", "confirm_time", "quiet_choice",
                          "done"):
            return ""
        self.state = "free"
        # Next bare ack/yes/no answers the brain, not pending
        # updates: require explicit updates reference once.
        self._after_brain = True
        return ""

    def _deliver(self):
        # Updates exactly once per call; repeat yes/now is free chat.
        if self._delivered:
            self.state = "free"
            return self._brain()
        self._delivered = True
        self.state = "free"
        if not self.updates:
            return _flow_result(self._pick("ack", "Got you."), self.state,
                                delivered=True)
        return _flow_result(" ".join(self.updates), self.state,
                            delivered=True)

    def _ask_when(self, prefix=""):
        self.state = "ask_when"
        return _flow_result(prefix + FLOW_WHEN_ASK, self.state)

    def _confirm(self, when, confirm_text):
        self._pending_when, self._pending_confirm = when, confirm_text
        self.state = "confirm_time"
        return _flow_result(confirm_text, self.state)

    def _emit_intent(self):
        intent = callback_intent(self._pending_when, self.category,
                                 self.updates)
        self._intent_emitted = True
        self.state = "done"
        return _flow_result(
            "Perfect. Talk then.", self.state, done=True,
            intent=intent, action="end_converse")

    def handle(self, text, now=None):
        s = _flow_norm(text)
        question = _flow_is_question(text, s)
        if self.state == "done":
            return _flow_result(FLOW_ENDING, self.state, done=True,
                                action="end_converse")
        if (_script_lib is not None and _script_lib.is_end_phrase(text)) or s in (
                 "stop", "bye", "goodbye", "bye bye", "good night",
                 "hang up", "hang up please", "please hang up",
                 "bye hang up", "hang up bye", "close the call",
                 "end the call"):
            self.state = "done"
            return _flow_result(
                self._pick("bye", "Bye. Talk soon."),
                self.state, done=True, action="end_converse")
        if s in ("cancel it", "cancel that callback",
                 "cancel the callback", "no cancel it actually",
                 "cancel callback"):
            self._pending_when = None
            self.state = "free"
            return _flow_result(
                "Cancelled. Nothing scheduled.", self.state,
                intent={"kind": "callback_cancel"},
                updates_pending=self.updates_pending)
        if self.state not in ("ask_when", "confirm_time",
                              "quiet_choice"):
            _cb = explicit_callback(text, now)
            if _cb:
                reply, intent = _cb
                self.state = "free"
                return _flow_result(
                    reply, self.state, intent=intent,
                    updates_pending=self.updates_pending)
        if s in ("never mind", "nevermind", "forget it",
                 "scratch that", "cancel that") and self.state in (
                "ask_when", "confirm_time", "quiet_choice"):
            # Cancel the callback scheduling, not the conversation:
            # free chat, no intent emitted, updates stay pending for
            # the parent flag. Before: scripted re-ask loop forever.
            self._pending_when = None
            self.state = "free"
            return _flow_result("Got you.", self.state,
                                updates_pending=self.updates_pending)

        if self.state == "greeting":
            if s in ("how are you", "how are you doing", "are you okay"):
                self.state = "wellbeing"
                return _flow_result(
                    "I am good. "
                    + self._pick("how_are_you", FLOW_HOW_ARE_YOU),
                    self.state, updates_pending=self.updates_pending)
            if _wants_updates(s, explicit=True):
                return self._deliver()
            # Wellbeing before busy: "not good" is a mood answer,
            # not a callback request.
            _wb_g = None
            if _script_lib is not None:
                try:
                    _wb_g = _script_lib.classify_wellbeing(text)
                except Exception:
                    _wb_g = None
            if _wb_g is not None and _wb_g != "wellbeing_busy":
                self.state = "wellbeing"
                return self.handle(text, now=now)
            if _is_busy(s):
                return self._ask_when("Got you. ")
            if (any(w in s.split() for w in
                    ("good", "fine", "great", "tired", "alhamdulillah"))
                    or "not bad" in s) and len(s.split()) <= 6:
                self.state = "wellbeing"
                return self.handle(text, now=now)
            if s in ("hello", "hi", "hey", "hello twin", "hi twin",
                     "yes", "yeah", "i can hear you", "can hear you"):
                self.state = "wellbeing"
                return _flow_result(
                    self._pick("how_are_you", FLOW_HOW_ARE_YOU),
                    self.state, updates_pending=self.updates_pending)
            return self._brain()

        if self.state == "wellbeing":
            if s in ("how are you", "how are you doing", "are you okay"):
                return _flow_result(
                    "I am good. "
                    + self._pick("how_are_you", FLOW_HOW_ARE_YOU),
                    self.state, updates_pending=self.updates_pending)
            if _wants_updates(s, explicit=True):
                return self._deliver()
            # "not good" is wellbeing, not busy: _is_busy matches it
            # as a refusal phrase, which skipped the empathy reply.
            _wb = None
            if _script_lib is not None:
                try:
                    _wb = _script_lib.classify_wellbeing(text)
                except Exception:
                    _wb = None
            if _is_busy(s) and _wb not in (
                    "wellbeing_rough", "wellbeing_tired",
                    "wellbeing_stressed"):
                return self._ask_when("Got you. ")
            # Substantive talk/question: brain, no scripted steer-back.
            if question or len(s.split()) > 6:
                return self._brain()
            # Mood-aware script empathy (tired/stressed/rough/good/
            # okay/gym), rotating so calls do not sound identical.
            # Word boundaries via classify_wellbeing: substring
            # "good" matched "goodbye" and answered a farewell with
            # the busy ask. No script library -> proven fallbacks.
            pool = None
            if _script_lib is not None:
                try:
                    pool = _script_lib.classify_wellbeing(text)
                except Exception:
                    pool = None
            if pool is None and _script_lib is None:
                # No script library: proven narrow fallbacks only.
                if re.search(r"\b(tired|sick|stressed|sad|rough|"
                             r"exhausted|not good)\b", s):
                    pool = "wellbeing_rough"
                elif re.search(r"\b(good|great|fine|alhamdulillah|"
                               r"all good|okay|not bad)\b", s):
                    pool = "wellbeing_good"
            if pool is None and s in ("yes", "yeah", "yep"):
                pool = "wellbeing_okay"
            if pool is None:
                # Outside-script wellbeing talk ("stressed about
                # uni") -> brain answers normally, even if slower.
                # Never force a scripted empathy line.
                return self._brain()
            empathy = self._pick(
                pool, "Good, good. Love to hear it."
                if pool == "wellbeing_good" else
                "Sorry to hear that. Hope it gets easier.")
            if not self.updates_pending:
                self.state = "free"
                return _flow_result(empathy, self.state)
            self.state = "ask_busy"
            # Rough/tired/stressed: softer ask with an easy later
            # exit. Updates still only after an obvious yes/now.
            if pool in ("wellbeing_tired", "wellbeing_stressed",
                        "wellbeing_rough"):
                ask = self._pick(
                    "busy_ask_soft",
                    "Nothing heavy. Want them now, or "
                    "should I call back later?")
            else:
                ask = self._pick("busy_ask", FLOW_BUSY_ASK)
            return _flow_result(empathy + " " + ask, self.state,
                                updates_pending=True)

        if self.state == "ask_busy":
            if _wants_updates(s):
                return self._deliver()
            if _is_busy(s):
                status, when, confirm = parse_callback_time(text, now)
                if status == "ok":
                    return self._confirm(when, confirm)
                return self._ask_when()
            if not question and re.search(
                    r"\b(call me|call back|in \w+ (minutes|hours)|"
                    r"at \w+)\b", s):
                # Direct callback time with no busy word first
                # ("call me in thirty minutes"): parse it here
                # instead of a slow brain turn.
                status, when, confirm = parse_callback_time(text, now)
                if status == "ok":
                    return self._confirm(when, confirm)
            # Ambiguous/garbled: brain clarifies naturally. Never
            # repeat the busy question (2026-12-28 v3 loop).
            return self._brain()

        if self.state in ("free", "after_updates", "anything_else"):
            self.state = "free"
            _after_brain, self._after_brain = self._after_brain, False
            if _after_brain and self.updates_pending and s in (
                    _FLOW_ACK | {"no", "nah", "nope", "later",
                                 "good", "now"}):
                # Ack answers the brain's last line, not updates.
                return self._brain()
            if self.updates_pending and _wants_updates(s):
                return self._deliver()
            if self.updates_pending and _is_busy(s) and (
                    len(s.split()) <= 5
                    or re.search(r"\b(call back|call me back)\b", s)):
                # Short busy/later in free chat = callback ask. A
                # longer sentence mentioning later ("can we talk
                # later about gym") is conversation for the brain,
                # not a callback hijack.
                return self._ask_when()
            if s in ("anything else", "what else", "is that all"):
                return self._brain()
            if s in _FLOW_ACK or s in ("now", "yes now", "tell me now",
                                       "okay thanks", "ok thanks",
                                       "thanks friend", "thank you friend"):
                # Obvious ack after delivery: instant, no redeliver,
                # no anything-else prompt. Before delivery, ack in
                # free chat still means "go on" only if updates wait.
                if self.updates_pending:
                    return self._deliver()
                return _flow_result(self._pick("ack", "Got you."), self.state)
            return self._brain()

        if self.state == "ask_when":
            if s in ("actually now", "wait tell me now",
                     "change my mind now", "actually free",
                     "actually i am free", "never mind tell me now"):
                return self._deliver()
            if _wants_updates(s, explicit=True):
                return self._deliver()
            if s in ("yes", "yeah", "okay", "ok", "sure"):
                return self._brain("ask_when")  # yes to "when?" = ?
            status, when, confirm = parse_callback_time(text, now)
            if status == "ok":
                return self._confirm(when, confirm)
            if status == "quiet_hours":
                self._pending_when = when
                self.state = "quiet_choice"
                return _flow_result(confirm, self.state)
            # Novel talk is not a time attempt: brain, no re-ask loop.
            if question or not re.search(
                    r"\b(minute|minutes|hour|hours|tonight|tomorrow|"
                    r"morning|evening|later|seven|eight|"
                    r"nine|ten|eleven|twelve|thirty|forty|fifteen|"
                    r"twenty|five)\b|\d", s):
                return self._brain("ask_when")
            return _flow_result(confirm, self.state)

        if self.state == "quiet_choice":
            # Exact choices only. Negated/both/novel -> brain; the
            # old substring scan chose the rejected option ("not
            # seven" confirmed 7am) and looped on novel talk.
            _chat = s in ("chat", "message", "text", "in chat",
                          "updates in chat", "put it in chat",
                          "send it in chat")
            _seven = s in ("seven", "7", "morning", "seven am",
                           "7 am", "seven in the morning",
                           "tomorrow at seven", "call at seven")
            if _chat and not _seven:
                self.state = "done"
                return _flow_result(
                    "Done, updates go in chat. Talk soon.",
                    self.state, done=True, action="end_converse")
            if _seven and not _chat and self._pending_when:
                import datetime
                when = self._pending_when.replace(hour=7, minute=0)
                if when <= self._pending_when:
                    when += datetime.timedelta(days=1)
                return self._confirm(
                    when, "Okay, I will call you tomorrow at seven "
                    "A M, Example City time. Sound good?")
            return self._brain("quiet_choice")

        if self.state == "confirm_time":
            if self._intent_emitted:
                self.state = "done"
                return _flow_result("Already set up. Talk then.",
                                    self.state, done=True,
                                    action="end_converse")
            if _wants_updates(s, explicit=True) and s not in (
                    "go ahead", "go on", "go on then"):
                # "not busy / tell me / free now" cancels callback.
                self._pending_when = None
                return self._deliver()
            if s in ("go ahead", "go on", "go on then"):
                return self._brain("confirm_time")
            if _is_yes(s):
                return self._emit_intent()
            status, when, confirm = parse_callback_time(text, now)
            if status == "ok":
                return self._confirm(when, confirm)
            if s in _FLOW_BUSY or s in ("no", "nah", "nope"):
                return self._ask_when("Okay, scratch that. ")
            if question:
                return self._brain("confirm_time")
            if len(s.split()) >= 3 and not re.search(
                    r"\b(minute|minutes|hour|hours|tonight|tomorrow|"
                    r"morning|evening|later)\b|\d", s):
                return self._brain("confirm_time")  # novel, no loop
            return _flow_result("Just confirming. Sound good?",
                                self.state)
        self.state = "done"
        return _flow_result(FLOW_ENDING, self.state, done=True,
                            action="end_converse")


def flow_local_preempt(text, flow_state: str) -> bool:
    """True when an exact local intent (name/age/hear-me) should answer
    instantly without advancing the flow. State-dependent acks, hello,
    how-are-you, thanks and bye belong to the flow instead."""
    s = _flow_norm(text)
    if s in ("hello", "hi", "how are you", "how are you doing",
             "bye", "goodbye", "stop") or any(w.startswith("thank") for w in s.split()):
        return False
    # Chat-fallback must go through the flow (done + pending
    # cleared), not preempt as a spoken line with state unchanged.
    if re.search(r"\b(chat|message|text)\b", s):
        return False
    return local_reply(text) is not None



def shorten_opening(opening: str, max_chars: int | None = None) -> str:
    """Cap the spoken opening at a sentence boundary. Keeps the first
    status + question; drops later sentences rather than speaking an
    11 s monologue. Short openings pass through unchanged."""
    cap = OPENING_MAX_CHARS if max_chars is None else max_chars
    text = " ".join((opening or "").split())
    if len(text) <= cap:
        return text
    kept = ""
    for sentence in split_sentences(text):
        cand = f"{kept} {sentence}".strip()
        if len(cand) > cap:
            break
        kept = cand
    return kept or text[:cap].rsplit(" ", 1)[0].rstrip(",;:") + "."


_UNSET = object()


def heard_payload(turn_id: str, text: str, ts: float,
                  local_text: str | None = None, action=_UNSET,
                  flow: dict | None = None) -> dict:
    """heard.json payload. needs_brain=False means the daemon already
    answered locally: the parent must NOT write say.json for this turn
    (a late reply would be dropped as stale anyway). deadline_ts is
    when the daemon stops waiting (clock starts at this payload's ts,
    i.e. after STT, not at speech end); reply_by_ts reserves ~3 s for
    say.json poll + first-sentence TTS, so the parent should land its
    write by then. Additive fields only: old readers ignore them."""
    payload = {"id": turn_id, "turn_id": turn_id, "text": text, "ts": ts,
               "needs_brain": local_text is None,
               "local_reply": local_text,
               "brain_timeout_s": BRAIN_TIMEOUT,
               "local_action": (local_action(text) if action is _UNSET
                                else action),
               # Reserve ~3 s for poll+TTS, but never before the turn
               # itself (a tiny env BRAIN_TIMEOUT would invert it).
               "reply_by_ts": max(ts, ts + BRAIN_TIMEOUT - 3),
               "max_reply_sentences": 2,
               "first_sentence_max_words": 8,
               "deadline_ts": ts + BRAIN_TIMEOUT}
    if flow is not None:
        # Daemon-local flow turn: parent operator observes state /
        # intent, replies only when needs_brain is true.
        payload["flow_state"] = flow.get("state")
        payload["flow_done"] = bool(flow.get("done"))
        payload["updates_pending"] = bool(flow.get("updates_pending"))
        payload["updates_delivered"] = bool(flow.get("delivered"))
        if flow.get("intent"):
            payload["flow_intent"] = flow["intent"]
        if flow.get("reply_hint"):
            payload["flow_reply_hint"] = flow["reply_hint"]
    return payload


def trim_turn_audio(audio: bytes, speech_start_byte: int | None,
                    trailing_silence_secs: float,
                    sample_rate: int = SR) -> bytes:
    """Cut pre-speech silence and most of the endpoint tail before STT.

    listen_turn buffers from before User starts talking (could be many
    seconds of silence) plus SILENCE_SECS of tail; Whisper pays for all
    speech span, not the waiting silence. Keep the pre-roll before
    the first loud window and 0.35 s after the last loud sample: a
    quiet word ending (fricative below the RMS threshold) can run
    past last_loud, and 0.2 s clipped it. Whisper pads short audio
    internally, so the extra 0.15 s costs ~nothing. Never returns
    empty for non-empty input."""
    if not audio:
        return audio
    start = 0
    if speech_start_byte is not None:
        start = max(0, min(speech_start_byte, len(audio)))
    end = len(audio)
    tail_keep = int(0.35 * sample_rate) * 2
    cut = int(max(trailing_silence_secs, 0.0) * sample_rate) * 2 - tail_keep
    if cut > 0:
        end = max(start + 2, len(audio) - cut)
    out = audio[start:end]
    return out if len(out) >= 2 else audio


def whisper_kwargs() -> dict:
    """faster-whisper decode settings tuned for latency on short turns.

    temperature=0.0 is the tail-latency fix: the library default is a
    fallback list [0.0, 0.2, ..., 1.0] and a turn that fails the
    compression/no-speech checks is re-decoded at each temperature,
    multiplying STT time on exactly the hard/noisy turns. Greedy
    single-pass is the right trade for short call utterances; a garbled
    turn costs one "say that again", a 6x decode costs the brain
    deadline."""
    return {"language": "en", "vad_filter": WHISPER_VAD,
            "initial_prompt": INITIAL_PROMPT,
            "beam_size": WHISPER_BEAM, "best_of": 1,
            "temperature": 0.0,
            "condition_on_previous_text": False,
            "without_timestamps": True}


def trailing_rms(buf, window_secs: float | None = None,
                 sample_rate: int = SR) -> float:
    """RMS of the last window_secs of int16 PCM in buf (bytes/bytearray).

    Endpointing window: shorter window = last_loud tracks the real
    speech end more closely (see ENDPOINT_WINDOW_SECS)."""
    secs = ENDPOINT_WINDOW_SECS if window_secs is None else window_secs
    nbytes = max(2, int(secs * sample_rate) * 2)
    return rms(bytes(buf[-nbytes:]))


def rms_above(buf, threshold: float = 500,
              sample_rate: int = SR) -> bool:
    """True iff RMS of int16 PCM in buf exceeds threshold.

    Endpoint polls run every 30 ms for up to LISTEN_TIMEOUT; the old
    trailing_rms() copied + unpacked + Python-summed 1600 samples
    (~80-130 us, blocking the event loop). Fast reject: if every high
    byte is 0x00/0xFF then every |sample| <= 256, so RMS <= 256 <
    threshold (silence/quiet, the common poll). Otherwise exact sum
    with early exit once the threshold is provably exceeded (loud
    speech exits after a few samples). Borderline audio scans fully,
    same as before. Equivalence vs rms() is unit-tested."""
    n = len(buf) // 2
    if n == 0:
        return False
    if threshold >= 256:
        high = bytes(buf[1:2 * n:2])
        if not high.translate(None, delete=b"\x00\xff"):
            return False
    limit = threshold * threshold * n
    total = 0
    for x in memoryview(buf)[:2 * n].cast("h"):
        total += x * x
        if total > limit:
            return True
    return False


def trailing_rms_above(buf, threshold: float = 500,
                       window_secs: float | None = None,
                       sample_rate: int = SR) -> bool:
    secs = ENDPOINT_WINDOW_SECS if window_secs is None else window_secs
    nbytes = max(2, int(secs * sample_rate) * 2)
    # bytes slice copy measured faster than memoryview here (5 vs
    # 21 us/call on the VM): memoryview cast/slice overhead dominates.
    return rms_above(buf[-nbytes:], threshold, sample_rate)


def rms(data: bytes) -> float:
    if len(data) < 2:
        return 0.0
    samples = struct.unpack("<%dh" % (len(data) // 2), data[: len(data) // 2 * 2])
    return math.sqrt(sum(x * x for x in samples) / len(samples))


def is_user_sender(sender: str) -> bool:
    """Exact SIP URI match only. Substring match is spoofable
    (e.g. user_example@sip.linphone.org.evil.com must NOT pass)."""
    # Strip quoted strings first: a quoted display name containing a fake
    # <sip:...> must not win over the real address in angle brackets.
    text = re.sub(r'"(?:\\.|[^"\\])*"', "", str(sender))
    bracket = re.search(r"<([^>]+)>", text)
    candidate = bracket.group(1) if bracket else text
    m = re.fullmatch(r"\s*sip:([^\s<>;]+)(?:;[^\s<>]*)?\s*",
                     candidate, flags=re.IGNORECASE)
    if not m:
        return candidate.strip().lower() == USER_FROM
    return m.group(1).strip().lower() == USER_FROM


def is_trusted_user_sender(data, trusted_pai: bool = False) -> bool:
    """Require an edge-asserted identity as well as the exact SIP From.

    P-Asserted-Identity is trusted only when the configured SIP edge strips
    caller-supplied values and replaces them after authentication. Pipecat
    only exposes header values; it does not authenticate their provenance.
    """
    if not trusted_pai or not isinstance(data, dict):
        return False
    headers = data.get("sipHeaders")
    if not isinstance(headers, dict):
        return False
    pai_values = [value for name, value in headers.items()
                  if str(name).strip().lower() == "p-asserted-identity"]
    # A single header can still carry a comma-joined list of asserted
    # identities (RFC 3325 allows several). is_user_sender reads the
    # first <...> it finds, so "<sip:user...>, <sip:attacker...>"
    # would pass on the owner's entry alone. Require one exact identity
    # value: any comma anywhere in the PAI value rejects it outright.
    if len(pai_values) != 1 or "," in str(pai_values[0]):
        return False
    return (is_user_sender(data.get("sipFrom", ""))
            and is_user_sender(pai_values[0]))


def inbound_identity_diagnostics(data) -> dict:
    """Return safe SIP identity diagnostics without exposing header values."""
    headers = data.get("sipHeaders") if isinstance(data, dict) else None
    if not isinstance(headers, dict):
        headers = {}
    names = sorted({
        name for raw_name in headers
        if (name := str(raw_name).strip()) and len(name) <= 64
        and re.fullmatch(r"[A-Za-z0-9-]+", name)
    })[:20]
    lower = {str(n).strip().lower() for n in headers}
    identity_present = {
        h: h.lower() in lower for h in SIP_EXPOSE_HEADERS}
    return {
        "header_names": names,
        "identity_present": identity_present,
        "any_identity": any(identity_present.values()),
        "pai_present": identity_present["P-Asserted-Identity"],
        "pai_matches": is_trusted_user_sender(data, trusted_pai=True),
    }


_DIGIT_WORDS = {"zero": "0", "oh": "0", "o": "0", "one": "1",
                "two": "2", "three": "3", "four": "4", "five": "5",
                "six": "6", "seven": "7", "eight": "8", "nine": "9"}


def extract_pin_digits(text) -> str:
    """Digits from spoken PIN transcript or keypad string. Pure."""
    out = []
    for tok in re.findall(r"[A-Za-z]+|\d", str(text or "").lower()):
        if tok.isdigit():
            out.append(tok)
        elif tok in _DIGIT_WORDS:
            out.append(_DIGIT_WORDS[tok])
    return "".join(out)[:12]


def pin_hash_value(pin: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{pin}".encode()).hexdigest()


def load_inbound_pin_hash(base=None):
    """(salt, hash) from env TWIN_INBOUND_PIN_SHA256=salt:hash or
    HERE/inbound_pin.sha256 containing 'salt:hash'. None = not
    configured -> inbound fail-closed. Never logs the value."""
    raw = (os.environ.get("TWIN_INBOUND_PIN_SHA256") or "").strip()
    if not raw:
        try:
            raw = ((base or HERE) / INBOUND_PIN_HASH_FILE) \
                .read_text().strip()
        except Exception:
            return None
    parts = raw.split(":")
    if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{16,64}", parts[0]) \
            or not re.fullmatch(r"[0-9a-f]{64}", parts[1]):
        return None
    return parts[0], parts[1]


def verify_inbound_pin(pin: str, stored) -> bool:
    if not stored or not re.fullmatch(r"\d{4,8}", pin or ""):
        return False
    return secrets.compare_digest(
        pin_hash_value(pin, stored[0]), stored[1])


def inbound_admission(data, trusted_pai: bool, pin_stored,
                      lockout_until: float = 0.0, now: float = 0.0):
    """-> (admit, pin_required, reason). Trusted PAI (off by default)
    admits without PIN. Otherwise exact sipFrom + configured PIN +
    not locked out admits into PIN gate only. Else reject."""
    if is_trusted_user_sender(data, trusted_pai):
        return True, False, "trusted_pai"
    if not isinstance(data, dict) or \
            not is_user_sender(data.get("sipFrom", "")):
        return False, False, "not_user_from"
    if not pin_stored:
        return False, False, "pin_not_configured"
    if now < lockout_until:
        return False, False, "pin_lockout"
    return True, True, "pin_gate"


def event_data_keys(data) -> list:
    """Log-safe shape of a SIP event payload: field names only.

    ANSWERED/_ended/RINGING used to dump str(data)[:500], which could
    carry sipFrom / header values into daemon.log (unverified offline
    what Pipecat puts in there). Keys-only keeps the "what did the
    stack report" signal without values. This only shapes the log
    line: classify_call_end still receives the original data, so
    outcome classification is unchanged. Non-dict payloads report
    just their type name."""
    if not isinstance(data, dict):
        return [f"<{type(data).__name__}>"]
    return sorted({
        name for raw_name in data
        if (name := str(raw_name).strip()) and len(name) <= 64
        and re.fullmatch(r"[A-Za-z0-9_-]+", name)
    })[:20]


def resample_24k_to_16k(audio):
    """24 kHz float -> 16 kHz float with anti-alias low-pass (windowed sinc,
    cutoff ~7.2 kHz) before interpolation. Plain linear interp aliases
    sibilance into harshness; this is the offline fix for that risk."""
    import numpy as np
    audio = np.asarray(audio, dtype=np.float64)
    if len(audio) == 0:
        return audio.astype(np.float32)
    cutoff = 7200 / 24000  # cycles/sample at 24 kHz
    half = 32
    x = np.arange(-half, half + 1)
    kernel = 2 * cutoff * np.sinc(2 * cutoff * x) * np.hamming(len(x))
    kernel /= kernel.sum()
    filtered = np.convolve(np.pad(audio, half, mode="reflect"), kernel,
                           mode="valid")
    n_out = int(len(audio) * SR / 24000)
    idx = np.linspace(0, len(audio) - 1, n_out)
    return np.interp(idx, np.arange(len(audio)), filtered).astype(np.float32)



# --- Original voice preset DSP (no actor/character cloning) ---
# Original villain-inspired variants. ultron_inspired now defaults to
# the stronger recipe User asked for after v1 was "not ultron enough".
_VOICE_VARIANTS = {
    # pitch_factor: .79=-4.1st, .72=-5.7st, .75=-5.0st
    "ultron_inspired": dict(speed=.88, say=148, pitch=.79, chest=6.5,
                            mud=-3.0, presence=3.0, shadow=.16,
                            ring=.09, ring_hz=48, reverb=.16),
    "ultron_stronger": dict(speed=.88, say=148, pitch=.79, chest=6.5,
                            mud=-3.0, presence=3.0, shadow=.16,
                            ring=.09, ring_hz=48, reverb=.16),
    "ultron_extreme": dict(speed=.84, say=140, pitch=.72, chest=8.0,
                           mud=-4.0, presence=3.6, shadow=.24,
                           ring=.14, ring_hz=42, reverb=.22),
    "ultron_cinematic": dict(speed=.82, say=136, pitch=.75, chest=7.2,
                             mud=-3.4, presence=3.2, shadow=.20,
                             ring=.11, ring_hz=45, reverb=.34),
}


def voice_preset_config(preset: str | None = None,
                        intensity: float | None = None) -> dict:
    preset = (preset or VOICE_PRESET).lower()
    k = VOICE_INTENSITY if intensity is None else min(max(intensity, 0.0), 1.0)
    if preset == "openultron" and k > 0:
        v = _VOICE_VARIANTS["ultron_stronger"]
        return {"preset": preset, "intensity": round(float(k), 3),
                "kokoro_speed": round(1.0 - (1.0 - v["speed"]) * k, 3),
                "say_rate": int(round(175 - (175 - v["say"]) * k)),
                "pitch_factor": round(1.0 - (1.0 - v["pitch"]) * k, 4),
                "variant": v, "edge_enabled": bool(OPENULTRON_EDGE),
                "edge_voice": OPENULTRON_VOICE,
                "edge_pitch": OPENULTRON_PITCH,
                "edge_rate": OPENULTRON_RATE}
    v = _VOICE_VARIANTS.get(preset)
    if v is None or k <= 0:
        return {"preset": "classic", "intensity": 0.0, "kokoro_speed": 1.0,
                "say_rate": 175, "pitch_factor": 1.0}
    return {"preset": preset, "intensity": round(float(k), 3),
            "kokoro_speed": round(1.0 - (1.0 - v["speed"]) * k, 3),
            "say_rate": int(round(175 - (175 - v["say"]) * k)),
            "pitch_factor": round(1.0 - (1.0 - v["pitch"]) * k, 4),
            "variant": v}



def _iir_fft(x, b, a):
    """Linear IIR filtering via padded FFT (pure numpy, no scipy import
    delay). Equivalent transfer function to scipy.signal.lfilter(b,a,x)
    for these short stable filters; padding avoids circular wrap."""
    import numpy as np
    n = len(x)
    nfft = 1 << int(math.ceil(math.log2(max(n + 8192, 2))))
    w = np.exp(-2j * np.pi * np.fft.rfftfreq(nfft))
    num = sum(c * w ** i for i, c in enumerate(b))
    den = sum(c * w ** i for i, c in enumerate(a))
    return np.fft.irfft(np.fft.rfft(x, nfft) * (num / den), nfft)[:n]


def _butter2_lowpass_coeffs(cutoff_hz: float, sr: int):
    """2nd-order Butterworth lowpass biquad (bilinear, Q=1/sqrt(2)),
    matching scipy.signal.butter(2, cutoff/(sr/2)) closely."""
    k = math.tan(math.pi * cutoff_hz / sr)
    norm = 1.0 / (1.0 + math.sqrt(2.0) * k + k * k)
    b0 = k * k * norm
    return ([b0, 2 * b0, b0],
            [1.0, 2.0 * (k * k - 1.0) * norm,
             (1.0 - math.sqrt(2.0) * k + k * k) * norm])


def trim_silence_float(x, sr: int = SR):
    """OpenUltron trim: >0.01 loud span, 30 ms head, 200 ms tail."""
    import numpy as np
    loud = np.flatnonzero(np.abs(x) > 0.01)
    if not len(loud):
        return x
    return x[max(0, loud[0] - int(sr * 0.03)):
             min(len(x), loud[-1] + int(sr * 0.2))]


def apply_openultron_fx_pcm16(audio: bytes,
                              intensity: float | None = None) -> bytes:
    """OpenUltron metallic FX on 16 kHz mono PCM16, pure numpy.

    Adapted from OpenUltron src/ultron/ultron_voice.py
    (codeWithNitish01/OpenUltron, Apache-2.0): comb delay 8.5 ms
    feedback -0.5 denominator, 21 ms late voice, 260 Hz lowpass layer,
    46 Hz ring modulation, mix x + k*(0.32 comb + 0.28 late +
    0.55 low + 0.12 ring), peak normalised to 0.9. Silence-trimmed
    first. Any failure returns original audio."""
    k = VOICE_INTENSITY if intensity is None else min(max(intensity, 0.0), 1.0)
    if k <= 0 or len(audio) < 320:
        return audio
    try:
        import numpy as np
        x = np.frombuffer(audio[:len(audio) // 2 * 2],
                          dtype=np.int16).astype(np.float32) / 32768.0
        x = trim_silence_float(x, SR)
        if len(x) < 160 or not np.any(np.abs(x) > 0.01):
            return audio
        d = max(1, int(SR * 0.0085))
        # Comb IIR y=x+0.5*y[n-d] as truncated decay series (0.5^12
        # inaudible): 12 shifted adds, far faster than FFT transfer
        # with a 137-tap denominator.
        comb = x.copy()
        amp = 0.5
        for tap in range(1, 13):
            shift = tap * d
            if shift >= len(x):
                break
            comb[shift:] += amp * x[:-shift]
            amp *= 0.5
        late_d = int(SR * 0.021)
        late = np.concatenate([np.zeros(late_d, np.float32), x])[:len(x)]
        b, a = _butter2_lowpass_coeffs(260, SR)
        low = _iir_fft(x, b, a)
        t = np.arange(len(x), dtype=np.float32) / SR
        ring = x * np.sin(2 * np.pi * 46 * t)
        y = x + k * (0.32 * comb + 0.28 * late + 0.55 * low + 0.12 * ring)
        peak = float(np.max(np.abs(y))) if len(y) else 0.0
        if peak <= 1e-6:
            return audio
        y = y / peak * 0.9
        return (np.clip(y, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    except Exception as e:
        log("OPENULTRON_FX_FALLBACK", e)
        return audio


def apply_voice_preset_pcm16(audio: bytes, preset: str | None = None,
                             intensity: float | None = None) -> bytes:
    """Original deep metallic villain preset on 16 kHz mono PCM16.
    Pure numpy; any failure returns original audio (never break a call).
    Layered octave-down shadow + comb/plate reflections + ring colour,
    presence EQ keeps consonants intelligible on a phone speaker."""
    cfg = voice_preset_config(preset, intensity)
    if cfg["preset"] == "classic" or len(audio) < 320:
        return audio
    if cfg["preset"] == "openultron":
        # FX only here: Edge audio is already pitch/rate shifted.
        # Local Kokoro fallback passes ultron_stronger explicitly.
        return apply_openultron_fx_pcm16(audio, cfg["intensity"])
    try:
        import numpy as np
        x0 = np.frombuffer(audio[:len(audio) // 2 * 2],
                           dtype=np.int16).astype(np.float32) / 32768.0
        if not np.any(np.abs(x0) > 1e-4):
            return audio
        k, v = cfg["intensity"], cfg["variant"]
        # Pitch+formant down by resampling (also lengthens: deliberate).
        n_out = int(round(len(x0) / cfg["pitch_factor"]))
        x = np.interp(np.linspace(0, len(x0) - 1, n_out),
                      np.arange(len(x0)), x0).astype(np.float32)
        # Octave-down voice shadow: same signal resampled 2x longer,
        # time-aligned to x, low-passed in EQ stage via separate FFT.
        _spec = np.fft.rfft(x)
        _shifted = np.zeros_like(_spec)
        _half = len(_spec) // 2
        _shifted[:_half] = _spec[::2][:_half]  # freq f -> f/2, same duration
        shadow = np.fft.irfft(_shifted, n=len(x)).astype(np.float32)
        # FFT EQ both layers: chest/resonance boost, mud cut, presence.
        freqs = np.fft.rfftfreq(len(x), 1.0 / SR)
        def band(lo, hi, db):
            w = np.zeros_like(freqs)
            m = (freqs >= lo) & (freqs <= hi)
            if np.any(m):
                t = (np.log(np.maximum(freqs[m], 1)) - math.log(lo)) / (
                    math.log(hi) - math.log(lo))
                w[m] = np.sin(np.pi * np.clip(t, 0, 1)) ** 2
            return w * (db * k)
        gain_db = (band(70, 260, v["chest"]) + band(300, 750, v["mud"])
                   + band(1700, 4300, v["presence"])
                   + band(6000, 8000, -3.5))
        gain_db[freqs < 55] -= 14 * k
        x = np.fft.irfft(np.fft.rfft(x) * (10 ** (gain_db / 20.0)),
                         n=len(x)).astype(np.float32)
        # Shadow only lows (<700 Hz) so it adds body, not mud/echo words.
        sgain = np.where(freqs < 700, 1.0, 0.0)
        shadow = np.fft.irfft(np.fft.rfft(shadow) * sgain,
                              n=len(x)).astype(np.float32)
        # Slight 18ms offset makes shadow feel like a second throat.
        d = int(SR * 0.018)
        x[d:] += shadow[:-d] * (v["shadow"] * k)
        # Metallic comb + short plate: dense early taps, decaying.
        y = x.copy()
        taps = ((7,.14),(13,.11),(23,.09),(37,.07),(59,.05),
                (89,.035),(131,.022),(197,.012))
        for delay_ms, amp in taps:
            d = int(SR * delay_ms / 1000)
            if d < len(x):
                y[d:] += x[:-d] * (amp * v["reverb"] / .16 * k)
        x = y
        # Ring-mod colour: subtle robotic sidebands, depth scaled.
        t = np.arange(len(x), dtype=np.float32) / SR
        depth = v["ring"] * k
        x *= (1.0 - depth + depth * np.sin(
            2 * np.pi * v["ring_hz"] * t)).astype(np.float32)
        # Soft compression + loudness/peak safety, no clipping.
        x = np.tanh(1.5 * x) / math.tanh(1.5)
        rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
        if rms > 1e-5:
            x *= min(0.20 / rms, 2.2)
        peak = float(np.max(np.abs(x))) if len(x) else 0.0
        if peak > 0.89:
            x *= 0.89 / peak
        return (np.clip(x, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    except Exception as e:
        log("VOICE_PRESET_FALLBACK", e)
        return audio


# --- TTS: Kokoro primary (numpy resample), macOS say fallback ---
_kokoro = None


def _kokoro_pcm16(text: str, preset: str | None = None) -> bytes:
    global _kokoro
    if _kokoro is None:
        from kokoro import KPipeline
        _kokoro = KPipeline(lang_code="b")  # British English
    import numpy as np
    if not text.strip():
        raise ValueError("empty TTS text")
    cfg = voice_preset_config(preset)
    chunks = [audio for _, _, audio in _kokoro(
        text, voice="bm_george", speed=cfg["kokoro_speed"])]
    audio = np.concatenate(chunks).astype(np.float32)  # 24 kHz mono float
    resampled = resample_24k_to_16k(audio)
    pcm = (np.clip(resampled, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    return apply_voice_preset_pcm16(pcm, preset)


def _native_wav_pcm16(data: bytes) -> bytes:
    """PCM16 WAV (any rate/channels) -> 16 kHz mono, no external tool.
    Muse TTS may emit WAV; afconvert/ffmpeg remain the MP3 route and
    the fallback for exotic WAV encodings."""
    with wave.open(io.BytesIO(data), "rb") as w:
        rate, channels, width, frames = (
            w.getframerate(), w.getnchannels(), w.getsampwidth(),
            w.getnframes())
        raw = w.readframes(frames)
    if width != 2 or channels < 1 or rate <= 0 or not raw:
        raise ValueError("unsupported WAV encoding")
    import numpy as np
    audio = np.frombuffer(raw[:len(raw) // 2 * 2], dtype=np.int16)
    usable = len(audio) // channels * channels
    if usable <= 0:
        raise ValueError("empty WAV")
    audio = audio[:usable].reshape(-1, channels).mean(axis=1)
    if rate != SR:
        count = max(1, int(round(len(audio) * SR / rate)))
        audio = np.interp(
            np.linspace(0, len(audio) - 1, count),
            np.arange(len(audio)), audio)
    return np.clip(audio, -32768, 32767).astype(np.int16).tobytes()


def _decode_audio_to_pcm16(data: bytes, suffix: str) -> bytes:
    """MP3/WAV bytes -> 16 kHz mono PCM16. WAV native first; MP3 via
    macOS afconvert, ffmpeg fallback (either may be absent)."""
    if not data:
        raise ValueError("empty audio")
    suffix = suffix.lower()
    if suffix not in (".mp3", ".wav"):
        raise ValueError("unsupported audio format")
    if suffix == ".wav":
        try:
            pcm = _native_wav_pcm16(data)
            if len(pcm) < 320:
                raise ValueError("decoded audio too short")
            return pcm
        except Exception:
            pass  # exotic WAV: external decoder below
    stem = f"decode-{uuid.uuid4().hex[:8]}"
    src, wav = HERE / f"{stem}{suffix}", HERE / f"{stem}.wav"
    try:
        src.write_bytes(data)
        cmds = [
            ["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1",
             str(src), str(wav)],
            ["ffmpeg", "-v", "error", "-y", "-i", str(src),
             "-ar", str(SR), "-ac", "1", str(wav)],
        ]
        last = None
        for cmd in cmds:
            try:
                subprocess.run(cmd, check=True, timeout=10,
                               capture_output=True)
                with wave.open(str(wav), "rb") as w:
                    if w.getframerate() != SR or w.getnchannels() != 1:
                        raise ValueError("decoded wav format mismatch")
                    pcm = w.readframes(w.getnframes())
                if len(pcm) < 320:
                    raise ValueError("decoded audio too short")
                return pcm
            except Exception as e:
                last = e
        raise RuntimeError(f"audio decode failed: {last}")
    finally:
        for f in (src, wav):
            try:
                f.unlink()
            except Exception:
                pass


def _decode_mp3_to_pcm16(data: bytes) -> bytes:
    return _decode_audio_to_pcm16(data, ".mp3")


# --- Muse-voice audio inbox (parent-rendered Muse TTS) ---
# Manifest say_audio.json: {id, turn_id, text, audio_file:
# "audio_inbox/<name>.mp3|wav", sha256, bytes, duration_s, format,
# part_index, final, created_ts, expires_ts, kind: say|precache}.
# Audio file is copied FIRST, manifest second (manifest = commit).
_muse_cache: OrderedDict[str, bytes] = OrderedDict()
_muse_cache_bytes = 0
_muse_cache_lock = threading.Lock()
_AUDIO_FILE_RE = re.compile(
    r"audio_inbox/[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.(mp3|wav)")


def _muse_cache_key(text: str) -> str:
    t = (text or "").strip().lower()
    # Fast path: precache lines are already single-spaced; regex
    # collapse per lookup cost ~2 us x 250 on every status write.
    return t if "  " not in t and "\t" not in t and "\n" not in t \
        else re.sub(r"\s+", " ", t)


def muse_cache_get(text: str) -> bytes | None:
    if not MUSE_VOICE:
        return None
    with _muse_cache_lock:
        audio = _muse_cache.get(_muse_cache_key(text))
        if audio is not None:
            _muse_cache.move_to_end(_muse_cache_key(text))
        return audio


def muse_cache_peek(text: str) -> bool:
    """Presence check WITHOUT LRU mutation. Status/coverage checks
    iterate all 250 precache lines; using muse_cache_get there made
    every precache line most-recently-used on every heartbeat, so
    brain replies were always the eviction victims and status lied
    about what the LRU actually valued."""
    if not MUSE_VOICE:
        return False
    with _muse_cache_lock:
        return _muse_cache_key(text) in _muse_cache


def muse_precache_missing() -> list[str]:
    return [t for t in muse_precache_texts() if not muse_cache_peek(t)]


def muse_cache_put(text: str, audio: bytes) -> bool:
    global _muse_cache_bytes
    key = _muse_cache_key(text)
    if not key or not audio or len(audio) > MUSE_CACHE_MAX_BYTES:
        return False
    with _muse_cache_lock:
        old = _muse_cache.get(key)
        if old is not None:
            _muse_cache_bytes -= len(old)
        _muse_cache[key] = audio
        _muse_cache.move_to_end(key)
        _muse_cache_bytes += len(audio)
        # O(1) byte counter: summing 250+ entries per put made
        # precache load and every brain reply pay O(n).
        while (len(_muse_cache) > MUSE_CACHE_MAX
               or _muse_cache_bytes > MUSE_CACHE_MAX_BYTES):
            _k, _evicted = _muse_cache.popitem(last=False)
            _muse_cache_bytes -= len(_evicted)
    return True


def muse_cache_stats() -> dict:
    with _muse_cache_lock:
        return {"entries": len(_muse_cache),
                "bytes": _muse_cache_bytes}


# Closest precached Muse line when exact audio is missing in
# muse-only mode. Deliberately conservative: only obvious categories
# get a substitute; novel brain content gets silence (parent must
# render it) rather than a wrong/generic spoken answer.
_MUSE_CLOSEST = (
    (("hello", "hey", "assalam", "salam"), "Hello User."),
    (("how are you", "how is everything", "how's your day"),
     "How are you?"),
    (("are you busy", "are you free", "updates"),
     "Are you busy?"),
    (("call you back", "call again", "what time should i call"),
     "When should I call you back with the updates?"),
    (("anything else",), "Anything else you need?"),
    (("talk soon", "bye", "let you go"), "Talk soon."),
    (("got it", "okay", "perfect", "good"), "Got it."),
    (("say that again", "did not hear", "could not make out",
      "missed that"), "Say that again."),
    (("wake up",), "Good morning."),
)


def muse_closest_text(text: str) -> str | None:
    """Closest precached Muse line for missing exact audio, or None
    for silence. Only returns a line actually in the Muse cache."""
    low = " " + re.sub(r"\s+", " ", (text or "").lower()).strip() + " "
    for needles, candidate in _MUSE_CLOSEST:
        if any(n in low for n in needles) \
                and muse_cache_peek(candidate):
            return candidate
    return None


def muse_exact_audio(text: str) -> bytes | None:
    """Exact Muse audio for every sentence part, concatenated, else
    None. Used for greeting/local bypass: partial exactness is not
    enough in muse-only mode (the missing part would change voice)."""
    parts = split_for_speech(text)
    if not parts:
        return None
    audios = [muse_cache_get(part) for part in parts]
    if any(a is None for a in audios):
        return None
    return b"".join(audios)


def muse_only_local_reply(text: str, local_text: str | None) -> str | None:
    """Local bypass decision in muse-only mode: keep the instant local
    answer only when exact Muse audio exists for all its sentences.
    Dynamic time/date/repeat answers without exact audio return None,
    so heard.json needs_brain=true and parent renders Muse TTS."""
    if local_text is None or not MUSE_VOICE_ONLY:
        return local_text
    return local_text if muse_exact_audio(local_text) is not None else None


def _muse_cache_clear() -> None:
    global _muse_cache_bytes
    with _muse_cache_lock:
        _muse_cache.clear()
        _muse_cache_bytes = 0


def validate_say_audio_manifest(data, base: Path | None = None,
                                now: float | None = None,
                                decode: bool = True) -> dict:
    """Validate a say_audio manifest + file; return queue payload with
    decoded PCM16. Raises ValueError(reason) on any mismatch: caller
    acks rejected/fallback, never plays unvalidated audio. Path is
    confined to <base>/audio_inbox/, basename only, no traversal."""
    if not MUSE_VOICE:
        raise ValueError("muse_voice_disabled")
    if not isinstance(data, dict):
        raise ValueError("manifest_not_object")
    base = HERE if base is None else Path(base)
    now = time.time() if now is None else now
    mid = str(data.get("id") or "").strip()
    text = str(data.get("text") or "").strip()
    kind = str(data.get("kind") or "say").strip().lower()
    if not mid or len(mid) > 160:
        raise ValueError("bad_id")
    if kind not in ("say", "precache", "greeting"):
        raise ValueError("bad_kind")
    if not text or len(text) > 600:
        raise ValueError("bad_text")
    turn_id = data.get("turn_id")
    if kind == "say" and not str(turn_id or "").strip():
        raise ValueError("missing_turn_id")
    rel = str(data.get("audio_file") or "")
    if not _AUDIO_FILE_RE.fullmatch(rel) or ".." in rel:
        raise ValueError("bad_audio_path")
    fmt = rel.rsplit(".", 1)[1].lower()
    declared_fmt = str(data.get("format") or fmt).strip().lower()
    if declared_fmt != fmt:
        raise ValueError("format_mismatch")
    # Precache exempt from age/expiry: sha256 validates integrity;
    # 30-day expiry would reject all 250 lines on a later restart.
    if kind != "precache":
        expires = data.get("expires_ts")
        if isinstance(expires, (int, float)) and now > float(expires):
            raise ValueError("expired")
        created = data.get("created_ts")
        if isinstance(created, (int, float)) and \
                now - float(created) > MUSE_AUDIO_MAX_AGE_SECS:
            raise ValueError("stale")
    path = base / rel
    try:
        if path.stat().st_size > MUSE_AUDIO_MAX_BYTES:
            raise ValueError("audio_size")  # before reading into RAM
        raw = path.read_bytes()
    except ValueError:
        raise
    except Exception:
        raise ValueError("audio_missing")
    if not raw or len(raw) > MUSE_AUDIO_MAX_BYTES:
        raise ValueError("audio_size")
    declared_bytes = data.get("bytes")
    if declared_bytes is not None and int(declared_bytes) != len(raw):
        raise ValueError("bytes_mismatch")
    sha = str(data.get("sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("bad_sha256")
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError("sha256_mismatch")
    if fmt == "mp3" and not (raw[:3] == b"ID3"
                             or (len(raw) > 1 and raw[0] == 0xFF
                                 and raw[1] & 0xE0 == 0xE0)):
        raise ValueError("mp3_magic_mismatch")
    if fmt == "wav" and raw[:4] != b"RIFF":
        raise ValueError("wav_magic_mismatch")
    pcm = _decode_audio_to_pcm16(raw, "." + fmt) if decode else b""
    duration = len(pcm) / 2 / SR if pcm else 0.0
    if decode and not (0.05 <= duration <= MUSE_AUDIO_MAX_SECS):
        raise ValueError("duration_out_of_range")
    declared_dur = data.get("duration_s")
    if decode and isinstance(declared_dur, (int, float)):
        if abs(float(declared_dur) - duration) > max(1.0, duration * 0.35):
            raise ValueError("duration_mismatch")
    try:
        part_index = int(data.get("part_index", 0) or 0)
    except Exception:
        raise ValueError("bad_part_index")
    if not 0 <= part_index <= 20:
        raise ValueError("bad_part_index")
    return {"id": mid, "kind": kind, "turn_id": turn_id, "text": text,
            "audio_file": rel, "path": str(path), "format": fmt,
            "sha256": sha, "bytes": len(raw), "pcm": pcm,
            "duration_s": round(duration, 3),
            "part_index": part_index,
            "final": bool(data.get("final", True)),
            "source": "muse_voice"}


_ack_seq = 0
_ack_lock = threading.Lock()


def write_say_audio_ack(payload: dict, status: str, reason: str = "",
                        base: Path | None = None) -> dict:
    """Atomic ack parent can poll: queued/played/interrupted/
    precached/fallback/rejected. Never includes audio/text beyond id."""
    global _ack_seq
    with _ack_lock:
        _ack_seq += 1
        seq_no = _ack_seq
    ack = {"id": payload.get("id"), "turn_id": payload.get("turn_id"),
           "kind": payload.get("kind", "say"), "status": status,
           "reason": reason, "source": payload.get("source", "muse_voice"),
           "duration_s": payload.get("duration_s"), "ts": time.time(),
           "ack_seq": seq_no,
           "part_index": payload.get("part_index")}
    _base = HERE if base is None else Path(base)
    try:
        atomic_write_json(_base / "say_audio_ack.json", ack)
        # Append-only history: latest-file alone let a later queued/
        # played ack mask an earlier rejection (cycle3 conflict), so
        # the operator never ran recovery. History is the truth.
        with _ack_lock:
            with (_base / "say_audio_ack_history.jsonl").open("a") as f:
                f.write(json.dumps(ack) + "\n")
    except Exception as e:
        log("SAY_AUDIO_ACK_ERROR", e)
    log("SAY_AUDIO_ACK", json.dumps(ack))
    _stat_inc(f"muse_audio_{status}")
    return ack


def cleanup_say_audio_file(payload: dict) -> None:
    """Delete live audio after use; precache files are retained for
    restart reload and rotated by rotate_audio_inbox()."""
    if payload.get("kind") == "precache":
        return
    try:
        Path(payload["path"]).unlink()
    except Exception:
        pass


_rotate_last_ts = 0.0


def rotate_audio_inbox(base: Path | None = None,
                       max_files: int = 1200,
                       max_bytes: int = 256 * 1024 * 1024,
                       min_interval_secs: float = 0.0) -> int:
    """Bound inbox growth without deleting needed precache.

    250 precache parts = 500 files (mp3 + manifest), so the old
    512-file cap deleted oldest precache lines as soon as a few
    brain replies landed. Non-precache files rotate first;
    precache is touched only past the hard cap.

    min_interval_secs throttles the full iterdir+stat scan: the
    say_audio watcher called this per precache manifest, so a
    250-line live-load paid 250 scans of a 500+ file inbox."""
    global _rotate_last_ts
    if min_interval_secs > 0:
        now = time.monotonic()
        if now - _rotate_last_ts < min_interval_secs:
            return 0
        _rotate_last_ts = now
    inbox = (HERE if base is None else Path(base)) / "audio_inbox"
    try:
        files = sorted((f for f in inbox.iterdir() if f.is_file()),
                       key=lambda f: f.stat().st_mtime)
    except Exception:
        return 0
    # Oldest non-precache first, precache last.
    files.sort(key=lambda f: f.name.startswith("muse-precache-"))
    removed = 0
    total = sum(f.stat().st_size for f in files)
    while files and (len(files) > max_files or total > max_bytes):
        f = files.pop(0)
        try:
            total -= f.stat().st_size
            f.unlink()
            removed += 1
        except Exception:
            pass
    return removed


def _edge_openultron_pcm16(text: str, timeout: float | None = None) -> bytes:
    """Edge TTS (Microsoft service) + OpenUltron FX. Only called when
    preset=openultron AND TWIN_OPENULTRON_EDGE=1 (explicit approval:
    spoken text leaves the Mac). Hard timeout; caller falls back to
    local Kokoro stronger. Adapted from OpenUltron (Apache-2.0)."""
    if not text.strip():
        raise ValueError("empty TTS text")
    if not re.fullmatch(r"[A-Za-z]{2}-[A-Z]{2}-[A-Za-z]+Neural",
                        OPENULTRON_VOICE or ""):
        raise ValueError("invalid OpenUltron voice")
    if not re.fullmatch(r"[+-]\d+Hz", OPENULTRON_PITCH or ""):
        raise ValueError("invalid OpenUltron pitch")
    if not re.fullmatch(r"[+-]\d+%", OPENULTRON_RATE or ""):
        raise ValueError("invalid OpenUltron rate")
    import edge_tts  # optional dependency; absence -> local fallback

    async def grab() -> bytes:
        buf = b""
        async for chunk in edge_tts.Communicate(
                text, OPENULTRON_VOICE, rate=OPENULTRON_RATE,
                pitch=OPENULTRON_PITCH,
                proxy=OPENULTRON_PROXY).stream():
            if chunk.get("type") == "audio":
                buf += chunk.get("data") or b""
                if len(buf) > 4 * 1024 * 1024:
                    raise ValueError("Edge audio too large")
        return buf

    async def bounded() -> bytes:
        return await asyncio.wait_for(
            grab(), timeout=OPENULTRON_TIMEOUT if timeout is None else timeout)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        data = asyncio.run(bounded())
    else:
        # tts_pcm16 is normally called via to_thread; never block the
        # event loop thread on network TTS.
        raise RuntimeError("Edge TTS called on event-loop thread")
    pcm = _decode_mp3_to_pcm16(data)
    return apply_openultron_fx_pcm16(pcm)


def _say_pcm16(text: str, name: str, preset: str | None = None) -> bytes:
    if not text.strip():
        raise ValueError("empty TTS text")
    # Unique temp names: concurrent fallback synths with the same
    # caller name ("reply") used to clobber each other's files.
    stem = f"{name}-{uuid.uuid4().hex[:8]}"
    aiff, wav = HERE / f"{stem}.aiff", HERE / f"{stem}.wav"
    try:
        subprocess.run(["say", "-v", VOICE, "-r",
                        str(voice_preset_config(preset)["say_rate"]),
                        "-o", str(aiff),
                        text], check=True, timeout=30)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000",
                        "-c", "1", str(aiff), str(wav)],
                       check=True, timeout=30)
        with wave.open(str(wav), "rb") as w:
            return apply_voice_preset_pcm16(
                w.readframes(w.getnframes()), preset)
    finally:
        for f in (aiff, wav):
            try:
                f.unlink()
            except Exception:
                pass


# Bounded TTS cache for short replies: repeats are instant instead of a
# fresh Kokoro synth (first-sentence synth was 4.68 s on 2026-12-17).
_tts_cache: OrderedDict[str, bytes] = OrderedDict()
_tts_cache_lock = threading.Lock()
# Serialises actual synthesis: Kokoro is not assumed thread-safe, and
# speak() prefetches sentence i+1 in a thread while a filler/reply
# synth could run concurrently. Cache hits never take this lock.
_tts_synth_lock = threading.Lock()


def _tts_cache_key(pronounced_text: str) -> str | None:
    # Comma/period/semicolon variants share an entry ("Yes, friend."
    # brain reply hits the precached part); ?/! stay in the key so
    # question intonation is not served a flat cached statement.
    key = re.sub(r"[.,;:]+", " ", pronounced_text.strip().lower())
    key = re.sub(r"\s+", " ", key).strip()
    if not key or len(key) > TTS_CACHE_MAX_CHARS:
        return None  # long/unique text is not cached
    cfg = voice_preset_config()
    mode = ""
    if cfg["preset"] == "openultron":
        mode = ":edge" if OPENULTRON_EDGE else ":local"
    return (f"{cfg['preset']}{mode}:{VOICE_PRESET_VERSION}:"
            f"{cfg['intensity']:.2f}:{key}")


def _tts_cache_get(key: str | None) -> bytes | None:
    if key is None:
        return None
    with _tts_cache_lock:
        audio = _tts_cache.get(key)
        if audio is not None:
            _tts_cache.move_to_end(key)
        return audio


def _tts_cache_put(key: str | None, audio: bytes) -> None:
    if key is None or not audio or len(audio) > TTS_CACHE_MAX_BYTES:
        return
    with _tts_cache_lock:
        _tts_cache[key] = audio
        _tts_cache.move_to_end(key)
        # Bound entries AND bytes. Byte total is summed here (<=128
        # entries, on the synth path) rather than tracked in a counter
        # that could desync from the dict.
        while (len(_tts_cache) > max(TTS_CACHE_MAX, 1)
               or sum(len(a) for a in _tts_cache.values())
               > TTS_CACHE_MAX_BYTES):
            _tts_cache.popitem(last=False)


def _tts_cache_clear() -> None:
    with _tts_cache_lock:
        _tts_cache.clear()


def _tts_pcm16_with_source(text: str, name: str = "reply"):
    """TTS with source label for cache honesty. Sources: kokoro,
    edge_openultron, openultron_local, kokoro_fallback,
    daniel_fallback, cache. Fallback audio is never cached under a
    key that would keep serving the wrong voice after recovery."""
    pronounced = pronounce(text)
    key = _tts_cache_key(pronounced)
    cached = _tts_cache_get(key)
    if cached is not None:
        _stat_inc("tts_cache_hit")
        log("TTS_TIMING", json.dumps(
            {"chars": len(text), "ms": 0, "cache": "hit",
             "audio_s": round(len(cached) / 2 / SR, 2),
             "text": text[:40]}))
        return cached, "cache"
    with _tts_synth_lock:
        cached = _tts_cache_get(key)
        if cached is not None:
            _stat_inc("tts_cache_hit_after_wait")
            return cached, "cache"
        _stat_inc("tts_cache_miss")
        t0 = time.monotonic()
        source = "kokoro"
        cacheable = True
        if VOICE_PRESET == "openultron" and OPENULTRON_EDGE:
            try:
                # Prewarm/precache can wait longer to fill cache;
                # live replies keep the tight budget then fall back.
                budget = 4.0 if name in ("filler", "common") else None
                audio = _edge_openultron_pcm16(pronounced, budget)
                source = "edge_openultron"
            except Exception as e:
                # Network/dep/decode failure must not stall or kill a
                # call: local stronger voice, uncached under Edge key.
                log("OPENULTRON_EDGE_FALLBACK", repr(e))
                _stat_inc("openultron_edge_fallback")
                source = "kokoro_fallback"
                cacheable = False
                try:
                    audio = _kokoro_pcm16(pronounced, "ultron_stronger")
                except Exception as e2:
                    log("KOKORO_FALLBACK", e2)
                    _stat_inc("tts_fallback")
                    source = "daniel_fallback"
                    audio = _say_pcm16(pronounced, name, "ultron_stronger")
        elif VOICE_PRESET == "openultron":
            # Preset selected without external-TTS opt-in: fully local
            # Kokoro stronger, then OpenUltron FX on top.
            try:
                base = _kokoro_pcm16(pronounced, "ultron_stronger")
                audio = apply_openultron_fx_pcm16(base)
                source = "openultron_local"
            except Exception as e:
                log("KOKORO_FALLBACK", e)
                _stat_inc("tts_fallback")
                source = "daniel_fallback"
                cacheable = False
                audio = _say_pcm16(pronounced, name, "ultron_stronger")
        else:
            try:
                audio = _kokoro_pcm16(pronounced)
            except Exception as e:
                log("KOKORO_FALLBACK", e)
                _stat_inc("tts_fallback")
                source = "daniel_fallback"
                cacheable = False
                audio = _say_pcm16(pronounced, name)
        if cacheable:
            _tts_cache_put(key, audio)
            cache_state = "miss" if key is not None else "uncacheable"
        else:
            cache_state = "fallback_uncached"
        log("TTS_TIMING", json.dumps(
            {"chars": len(text),
             "ms": round((time.monotonic() - t0) * 1000),
             "cache": cache_state, "source": source,
             "audio_s": round(len(audio) / 2 / SR, 2),
             "text": text[:40]}))
        return audio, source


def tts_pcm16(text: str, name: str = "reply") -> bytes:
    return _tts_pcm16_with_source(text, name)[0]


def enqueue_say(queue: asyncio.Queue, turn_id, text: str,
                max_items: int = SAY_QUEUE_MAX, part_index: int = 0,
                final: bool = True, audio_payload: dict | None = None) -> bool:
    """Queue a brain reply, bounded and duplicate-safe.

    Exact (turn_id, text) already queued -> dropped: a parent retry
    with a fresh say id (or a legacy untagged duplicate) must not be
    consumed as the NEXT turn's reply. Oldest items are dropped past
    max_items so stale replies cannot accumulate across a long call.
    Returns True if queued. Sync/no-await: safe from the watcher."""
    try:
        pending = list(queue._queue)  # asyncio.Queue internal deque
    except Exception:
        pending = []
    if any(len(x) >= 2 and x[0] == turn_id and x[1] == text
           and (len(x) < 5 or not x[4]
                or not audio_payload
                or x[4].get("id") == audio_payload.get("id"))
           for x in pending):
        log("SAY dropped exact duplicate for turn", turn_id)
        _stat_inc("say_duplicate_dropped")
        return False
    while queue.qsize() >= max_items:
        try:
            dropped_turn = queue.get_nowait()[0]
            log("SAY dropped oldest queued reply, turn", dropped_turn)
            _stat_inc("say_oldest_dropped")
        except asyncio.QueueEmpty:
            break
    queue.put_nowait((turn_id, text, part_index, final, audio_payload))
    return True


def enqueue_say_audio(queue: asyncio.Queue, payload: dict) -> bool:
    """Queue validated Muse-voice audio in FIFO turn/part order."""
    return enqueue_say(queue, payload.get("turn_id"), payload["text"],
                       part_index=payload.get("part_index", 0),
                       final=payload.get("final", True),
                       audio_payload=payload)


def _say_item(item):
    """Normalise queue items: legacy (turn_id, text) or streaming
    (turn_id, text, part_index, final[, audio_payload])."""
    if len(item) == 2:
        return item[0], item[1], 0, True
    return item[0], item[1], item[2], item[3]


def _say_item_full(item):
    turn_id, text, part_index, final = _say_item(item)
    payload = item[4] if len(item) > 4 else None
    return turn_id, text, part_index, final, payload


async def drain_say_audio_parts(queue: asyncio.Queue, turn_id: str,
                                first_final: bool,
                                wait_secs: float | None = None,
                                interrupt_check=None):
    """Streaming parts for same turn, sorted by part_index, deduped.
    Waits PART_WAIT_SECS (default 20) for the final part: rendering +
    copying a novel answer routinely exceeds the old 3 s, which dropped
    it as stale on the next turn. Other-turn items are requeued."""
    if first_final:
        return []
    wait = PART_WAIT_SECS if wait_secs is None else wait_secs
    by_index, final_idx, deadline = {}, None, time.monotonic() + wait
    _aside = []  # other-turn items held aside, requeued once at
    # exit; put_nowait+get loop busy-spun the event loop up to 20 s
    try:
     while time.monotonic() < deadline:
        if interrupt_check is not None and interrupt_check():
            log("DRAIN interrupted (barge-in); dropping later parts")
            return []
        _slice = deadline - time.monotonic()
        if interrupt_check is not None:
            _slice = min(_slice, 0.25)
        try:
            item = await asyncio.wait_for(
                queue.get(), timeout=max(0.01, _slice))
        except asyncio.TimeoutError:
            if interrupt_check is not None \
                    and time.monotonic() < deadline:
                continue
            break
        got_turn, text, idx, final, payload = _say_item_full(item)
        if got_turn is not None and got_turn != turn_id:
            _aside.append(item)
            continue
        if (text or "").strip() and idx not in by_index:
            by_index[idx] = (text, payload)
        if final:
            final_idx = idx
        # Final may arrive first (parallel render/copy): keep waiting
        # until parts 1..final_idx are all present or deadline.
        if final_idx is not None and all(
                i in by_index for i in range(1, final_idx + 1)):
            break
    finally:
        for _item in _aside:
            try:
                queue.put_nowait(_item)
            except Exception:
                pass
    return [by_index[i] for i in sorted(by_index)]


def parse_say_audio_batch(data) -> list:
    """say_audio.json may be one manifest or {"id": batch_id,
    "parts": [manifest, ...]}. Batch = ONE atomic commit for all parts,
    fixing the overwrite race where part 1 replaced part 0 in the single
    manifest file before the watcher polled it."""
    if isinstance(data, dict) and isinstance(data.get("parts"), list):
        return [p for p in data["parts"] if isinstance(p, dict)]
    return [data] if isinstance(data, dict) else []


async def drain_say_parts(queue: asyncio.Queue, turn_id: str,
                          first_final: bool, wait_secs: float = 3.0):
    return [text for text, _payload in await drain_say_audio_parts(
        queue, turn_id, first_final, wait_secs)]


# --- SIP media config (stage-1 silent-greeting fix) ---
# Pipecat 1.18 SIPConnection has no typed medianat/rtcp-mux/video-codec
# fields; they are raw baresip account params via extra_params, and raw
# baresip config lines via extra_config (verified in installed source).
# Native baresip strings confirm account keys medianat, stunserver,
# stunuser, stunpass, rtcp_mux, video_codecs and config keys ice_policy,
# opus_inbandfec, opus_packet_loss. No SRTP-suite restriction key exists.
_ALLOWED_AUDIO_CODECS = ("opus/48000/2", "opus/48000/1", "PCMU/8000/1",
                         "PCMA/8000/1", "g722/16000/1")
_DEFAULT_AUDIO_CODECS = ("opus/48000/2", "g722/16000/1", "PCMU/8000/1")


def sip_media_config(env: dict | None = None) -> dict:
    """Build extra_params/extra_config/audio_codecs from env (defaults:
    medianat=stun + rtcp_mux=yes). Pure and secret-free in `summary`:
    TURN credentials, if explicitly supplied via env, go only into
    extra_params and are never put in the summary/log dict.

    Why stun by default: medianat=ice produced the 18:39 re-INVITE loop
    and inaudible TX; the local Mac plan's documented next lever after
    ICE media failure is medianat=stun, then none, one change at a time.
    stun advertises the srflx address with no ICE candidates/re-INVITE.
    TWIN_MEDIANAT=ice reverts to the previous behaviour exactly (plus
    rtcp_mux, separately toggleable); =none advertises the LAN host
    address (same-Wi-Fi diagnostic only, breaks remote inbound);
    =turn requires TWIN_TURN_SERVER/USER/PASS and is stage-2 only.
    """
    e = os.environ if env is None else env

    def choice(name, default, choices):
        raw = e.get(name)
        if raw is None or not str(raw).strip():
            return default
        value = str(raw).strip().lower()
        if value not in choices:
            print(f"ENV_WARN {name}={raw!r} invalid, using {default}",
                  flush=True)
            return default
        return value

    medianat = choice("TWIN_MEDIANAT", "stun",
                      ("stun", "ice", "none", "turn"))
    rtcp_mux = choice("TWIN_RTCP_MUX", "yes", ("yes", "no"))
    ice_policy = choice("TWIN_ICE_POLICY", "all", ("all", "relay"))
    # FEC on by default: small bitrate cost, loss resilience on mobile
    # data. TWIN_OPUS_FEC=0 disables (A/B lever for an agreed test).
    opus_fec = str(e.get("TWIN_OPUS_FEC", "1")).strip().lower() in (
        "1", "yes", "true", "on")
    stun_server = (str(e.get("TWIN_STUN_SERVER") or "").strip()
                   or "stun:stun.l.google.com:19302")
    codecs_raw = str(e.get("TWIN_AUDIO_CODECS") or "").strip()
    if codecs_raw:
        codecs = tuple(c.strip() for c in codecs_raw.split(",") if c.strip())
        if not codecs or any(c not in _ALLOWED_AUDIO_CODECS for c in codecs):
            print(f"ENV_WARN TWIN_AUDIO_CODECS={codecs_raw!r} invalid, "
                  f"using {_DEFAULT_AUDIO_CODECS}", flush=True)
            codecs = _DEFAULT_AUDIO_CODECS
    else:
        codecs = _DEFAULT_AUDIO_CODECS
    video_codecs = str(e.get("TWIN_VIDEO_CODECS") or "").strip()
    if video_codecs and not re.fullmatch(r"[A-Za-z0-9_,/-]+|none",
                                         video_codecs):
        print(f"ENV_WARN TWIN_VIDEO_CODECS={video_codecs!r} invalid, "
              "leaving unset", flush=True)
        video_codecs = ""

    params: list[str] = []
    if medianat == "turn":
        turn_server = str(e.get("TWIN_TURN_SERVER") or "").strip()
        turn_user = str(e.get("TWIN_TURN_USER") or "").strip()
        turn_pass = str(e.get("TWIN_TURN_PASS") or "")
        if turn_server and turn_user and turn_pass:
            params += ["medianat=turn", f"stunserver={turn_server}",
                       f"stunuser={turn_user}", f"stunpass={turn_pass}"]
        else:
            print("ENV_WARN TWIN_MEDIANAT=turn needs TWIN_TURN_SERVER/"
                  "USER/PASS; falling back to medianat=stun", flush=True)
            medianat = "stun"
            params += ["medianat=stun", f"stunserver={stun_server}"]
    elif medianat in ("stun", "ice"):
        params += [f"medianat={medianat}", f"stunserver={stun_server}"]
    # medianat=none: no medianat/stunserver params at all (host address).
    params.append(f"rtcp_mux={rtcp_mux}")
    if video_codecs == "none":
        params.append("video_codecs=")  # stage-2, unproven; default unset
    elif video_codecs:
        params.append(f"video_codecs={video_codecs}")

    extra_config: list[str] = []
    if medianat == "ice" and ice_policy == "relay":
        extra_config.append("ice_policy relay")
    if opus_fec:
        extra_config += ["opus_inbandfec yes", "opus_packet_loss 10"]

    summary = {"medianat": medianat, "rtcp_mux": rtcp_mux,
               "audio_codecs": list(codecs),
               "video_codecs": video_codecs or "unset",
               "ice_policy": ice_policy if medianat == "ice" else "n/a",
               "opus_fec": opus_fec,
               "stun_server": stun_server if medianat in ("stun", "ice")
               else "n/a"}
    return {"extra_params": tuple(params),
            "extra_config": tuple(extra_config),
            "audio_codecs": codecs, "summary": summary}


def trim_filler_audio(audio: bytes, max_secs: float | None = None,
                      sample_rate: int = SR) -> bytes:
    """Trim Kokoro silence padding from a filler and cap its duration.

    "One sec." measured 1.6 s on 2026-12-17 despite two words: most of
    that is leading/trailing near-silence. Trim to the first/last sample
    above threshold (30 ms pad kept), then if still over max_secs,
    linearly time-compress to max_secs (filler only; slight pitch rise
    is preferable to blocking the real reply for >1 s)."""
    import array
    cap = FILLER_MAX_SECS if max_secs is None else max_secs
    samples = array.array("h")
    samples.frombytes(audio[: len(audio) // 2 * 2])
    if not samples:
        return audio
    threshold = 400
    first = next((i for i, v in enumerate(samples) if abs(v) > threshold),
                 None)
    if first is None:
        return audio  # all silence: leave as-is, caller logs duration
    last = len(samples) - 1 - next(
        i for i, v in enumerate(reversed(samples)) if abs(v) > threshold)
    pad = int(0.03 * sample_rate)
    start = max(0, first - pad)
    end = min(len(samples), last + 1 + pad)
    trimmed = samples[start:end]
    max_samples = int(cap * sample_rate)
    if len(trimmed) > max_samples and max_samples > 0:
        out = array.array("h", bytes(2 * max_samples))
        step = (len(trimmed) - 1) / max(max_samples - 1, 1)
        for i in range(max_samples):
            pos = i * step
            lo = int(pos)
            hi = min(lo + 1, len(trimmed) - 1)
            frac = pos - lo
            out[i] = int(trimmed[lo] * (1 - frac) + trimmed[hi] * frac)
        trimmed = out
    return trimmed.tobytes()


def stable_instance_id() -> str:
    path = HERE / "instance_id.txt"
    try:
        existing = path.read_text().strip()
        if existing:
            return existing
    except Exception:
        pass
    new = str(uuid.uuid4())
    try:
        path.write_text(new)
    except Exception:
        pass
    return new


def acquire_lock() -> bool:
    """Refuse to start if another daemon instance is alive (shared account:
    registration replacement fights). Stale lock from a crash is taken over."""
    lock = HERE / "daemon.lock"
    try:
        pid = int(lock.read_text().strip())
        os.kill(pid, 0)  # raises if not running
        log("LOCK held by live pid", pid, "- refusing to start")
        return False
    except Exception:
        pass
    lock.write_text(str(os.getpid()))
    return True


async def greeting_gate(answered_ts: float, gate_secs: float, is_active,
                        sleep=asyncio.sleep, now=time.monotonic,
                        last_media_event=None, quiet_secs: float = 0.0,
                        max_secs: float | None = None,
                        label: str = "GREETING_GATE") -> bool:
    """Wait for media to settle before the greeting.

    Minimum wait gate_secs after answered_ts; then, if last_media_event
    (callable returning the monotonic ts of the last renegotiated /
    media_restarted event, or None) is given, also wait until no media
    event for quiet_secs. Bounded by max_secs after answered_ts so a
    re-INVITE loop (18:39: every ~2 s, never stable) cannot delay the
    greeting forever. Returns False if the call ends during the wait."""
    min_deadline = answered_ts + gate_secs
    max_deadline = answered_ts + (gate_secs if max_secs is None
                                  else max(max_secs, gate_secs))
    log(label, "wait_s=", round(max(min_deadline - now(), 0.0), 2),
        "gate_secs=", gate_secs, "quiet_secs=", quiet_secs,
        "max_secs=", round(max_deadline - answered_ts, 2))
    while True:
        if not is_active():
            log(label, "abort: call ended during gate")
            return False
        target = min_deadline
        if last_media_event is not None and quiet_secs > 0:
            last = last_media_event()
            if last is not None:
                target = max(target, last + quiet_secs)
        target = min(target, max_deadline)
        remaining = target - now()
        if remaining <= 0:
            break
        await sleep(min(0.1, remaining))
    if not is_active():
        log(label, "abort: call ended during gate")
        return False
    reason = ("max" if now() >= max_deadline and max_deadline > min_deadline
              else "quiet/min")
    log(label, "done reason=", reason,
        "since_answered_s=", round(now() - answered_ts, 2))
    return True


def pad_opening_audio(audio: bytes, pad_secs: float | None = None,
                      fade_ms: float | None = None,
                      sample_rate: int = SR) -> bytes:
    """Prepend silence + fade-in to the first opening frame.
    Media/RTP settling after answer ate the start of "Hello User"
    (User, 2026-12-28): settling now eats silence. Fade avoids a
    click if the first samples land mid-renegotiation. Pure PCM16."""
    pad = OPENING_PAD_SECS if pad_secs is None else pad_secs
    fade = OPENING_FADE_MS if fade_ms is None else fade_ms
    if not audio:
        return audio
    out = bytearray(audio[:len(audio) // 2 * 2])
    fade_samples = min(len(out) // 2,
                       int(max(fade, 0.0) / 1000.0 * sample_rate))
    for i in range(fade_samples):
        sample = struct.unpack_from("<h", out, i * 2)[0]
        struct.pack_into("<h", out, i * 2,
                         int(sample * (i + 1) / max(fade_samples, 1)))
    silence = b"\x00\x00" * int(max(pad, 0.0) * sample_rate)
    return silence + bytes(out)


async def speak_parts(parts, speak_one, gap_secs: float, is_active,
                      sleep=asyncio.sleep,
                      tail_secs: float = SPEAK_TAIL_SECS,
                      pad_first: bool = False,
                      should_stop=None) -> bool:
    """Speak pre-generated (text, audio) parts as separate frames with a
    small gap between them, so losing one frame to media renegotiation
    does not lose the rest. Returns False if the call ended mid-opening.

    gap_secs is the TOTAL pause between parts. speak_one (speak_audio)
    already sleeps tail_secs past the audio, so only the remainder is
    slept here: default total ~0.3 s, not tail+gap ~0.6 s. A gap below
    the tail adds nothing (the tail is the no-overlap minimum)."""
    extra_gap = max(0.0, gap_secs - tail_secs)
    for i, (text, audio) in enumerate(parts):
        if not is_active() or (should_stop is not None and should_stop()):
            log("OPENING abort at part", i, "of", len(parts))
            return False
        if i and extra_gap > 0:
            await sleep(extra_gap)
            if not is_active() or (should_stop is not None
                                   and should_stop()):
                log("OPENING abort at part", i, "of", len(parts))
                return False
        if i == 0 and pad_first:
            audio = pad_opening_audio(audio)
        await speak_one(audio, "opening", text)
    return True


class PartialWriteGate:
    """Retry a mid-write JSON file fast, log slow (cycle3).

    Old behaviour blocked the same stamp for 1-2 s, adding dead air
    to a brain reply whose manifest landed mid-copy. Now retry after
    PARTIAL_RETRY_SECS (0.1 s) while logging at most once per second.
    A changed stamp (writer finished) always retries immediately."""

    def __init__(self, retry_secs=None, log_secs=1.0):
        self.retry_secs = PARTIAL_RETRY_SECS if retry_secs is None \
            else retry_secs
        self.log_secs = log_secs
        self.failed_stamp = None
        self.failed_at = 0.0
        self.logged_at = 0.0

    def blocked(self, stamp, now=None) -> bool:
        now = time.monotonic() if now is None else now
        return (stamp == self.failed_stamp
                and now - self.failed_at < self.retry_secs)

    def record_failure(self, stamp, now=None) -> bool:
        """Record parse failure; True if caller should log it."""
        now = time.monotonic() if now is None else now
        self.failed_stamp, self.failed_at = stamp, now
        if now - self.logged_at >= self.log_secs:
            self.logged_at = now
            return True
        return False

    def clear(self):
        self.failed_stamp = None


def say_queue_has_reply(queue, turn_id: str) -> bool:
    """Peek (never consume): is a usable reply for this turn already
    queued? Lets the filler opener stand down when the brain answered
    during STT/classification instead of speaking "Got it." in front
    of a reply that was already ready. Stale other-turn items and
    empty texts do not count; legacy untagged items do."""
    try:
        items = list(queue._queue)  # asyncio.Queue internal deque
    except Exception:
        return False
    for item in items:
        try:
            got_turn, text, _i, _f, _p = _say_item_full(item)
        except Exception:
            continue
        if (got_turn is None or got_turn == turn_id) \
                and (text or "").strip():
            return True
    return False


async def filler_scheduler(speak_filler, timers: dict,
                           stop: asyncio.Event, is_active=None,
                           filler_text: str | None = None,
                           gate: asyncio.Event | None = None,
                           should_skip=None) -> None:
    """Short filler acks on their own task, clocked from speech_end.

    Started the moment speech ends (before STT), so the first filler
    ("One sec." / "Got it.", rotating per turn) lands ~FILLER_AFTER
    after User stops talking even if STT/brain are slow. Runs
    concurrently with the brain wait: a ready reply is never blocked
    behind a filler. Skips a filler if stop is set (reply ready, reply
    speaking, turn over, call ended) or is_active() is False (this call
    is no longer the active seq) when it comes due. A filler that raises
    is logged and swallowed; there is no second filler."""
    base = timers.get("speech_end", time.monotonic())
    # Rotation is consumed only when a filler is actually spoken
    # (below), so suppressed local/flow/echo turns do not burn the
    # alternation and consecutive brain fillers really do rotate.
    # Exactly one filler. No still-here/still-thinking loop, whatever
    # legacy env values say (User, 2026-12-28).
    schedule = [(base + FILLER_AFTER, filler_text, "filler")]
    for due, text, timer_key in schedule:
        wait = due - time.monotonic()
        if wait > 0:
            try:
                await asyncio.wait_for(stop.wait(), timeout=wait)
                return  # reply ready / turn over before this filler
            except asyncio.TimeoutError:
                pass
        if gate is not None and not gate.is_set():
            # Pre-armed at speech end, before STT/classification:
            # local/flow turns never hear filler, so wait until the
            # turn is confirmed brain (gate) or cancelled (stop).
            # If classification lands after the due time, filler
            # fires immediately on gate - clock stays speech-end.
            gate_wait = asyncio.ensure_future(gate.wait())
            stop_wait = asyncio.ensure_future(stop.wait())
            try:
                await asyncio.wait({gate_wait, stop_wait},
                                   return_when=asyncio.FIRST_COMPLETED)
            finally:
                gate_wait.cancel(); stop_wait.cancel()
            if stop.is_set() or not gate.is_set():
                return
            timers["filler_gate_late_s"] = round(
                max(0.0, time.monotonic() - due), 3)
        if stop.is_set():
            return
        if should_skip is not None and should_skip():
            # Reply already queued: the opener would only delay it.
            timers["filler_skipped_reply_ready"] = time.monotonic()
            log("FILLER skip: reply already queued")
            return
        if text is None:
            text = next_filler_text()
        if is_active is not None and not is_active():
            log("FILLER abort: call no longer active, skipping", repr(text))
            return
        timers.setdefault(timer_key, time.monotonic())
        try:
            await speak_filler(text)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log("FILLER_ERROR", repr(text), repr(e),
                "(scheduler continues)")
        if stop.is_set():
            return


def stop_filler(task: asyncio.Task | None, stop: asyncio.Event) -> None:
    """Cancel/skip any pending filler. If a filler frame is already
    queued it is <1 s and the reply queues right behind it."""
    stop.set()
    if task is not None and not task.done():
        task.cancel()


async def wait_for_brain_reply(queue: asyncio.Queue, turn_id: str,
                               speak_filler, timers: dict,
                               filler_task: asyncio.Task | None = None,
                               filler_stop: asyncio.Event | None = None,
                               seq: int | None = None, is_active=None,
                               interrupt_check=None,
                               ) -> str | None:
    """Wait for the brain reply for THIS turn; fillers run concurrently.

    speak_filler(text) is an async callable. Returns reply text or None on
    BRAIN_TIMEOUT. Replies tagged with a different turn_id are dropped.
    If the caller already started a filler_scheduler at speech end (the
    converse path, so fillers can fire during STT), pass it in; otherwise
    one is started here. Either way it is stopped before returning, and
    the reply is returned immediately even if a filler is mid-speech.

    Cross-call guard: with seq + is_active (is_active() True only while
    this exact call is active), the wait aborts promptly when the call
    ends / a new call takes over, instead of sitting on the shared queue
    and consuming the NEW call's reply. If a reply for another turn was
    already dequeued in that race, it is requeued for its own call; this
    turn's (or an ambiguous legacy untagged) reply is dropped, never
    requeued into the next call.
    """
    def aborted() -> bool:
        if seq is not None and is_active is not None and not is_active():
            return True
        # Barge-in: User started a new utterance while the brain was
        # thinking. Abort the wait (sweep drops this turn's reply);
        # the caller distinguishes barge from timeout via its flag.
        return interrupt_check is not None and interrupt_check()

    def sweep_on_abort() -> None:
        """This wait was live for its call, then the call ended: drop
        own/legacy replies already queued (a legacy untagged reply must
        not be inherited by the next call), requeue other turns'."""
        keep = []
        for _ in range(queue.qsize()):
            try:
                item = queue.get_nowait()
                got_turn, text, _i, _f, _p = _say_item_full(item)
            except asyncio.QueueEmpty:
                break
            if got_turn is not None and got_turn != turn_id:
                keep.append(item)
            else:
                log("BRAIN_WAIT abort sweep: dropped own/legacy reply")
        for item in keep:
            queue.put_nowait(item)

    if filler_stop is None:
        filler_stop = asyncio.Event()
    if filler_task is None and not FAKE_BRAIN:
        filler_task = asyncio.create_task(
            filler_scheduler(
                speak_filler, timers, filler_stop, is_active=is_active,
                should_skip=lambda: say_queue_has_reply(queue, turn_id)))
    try:
        if seq is not None and is_active is not None and not is_active():
            # Never live for this call: queue belongs to the new call,
            # do not touch it.
            log("BRAIN_WAIT abort: seq", seq, "no longer active")
            return None
        if interrupt_check is not None and interrupt_check():
            # Barge before the wait even started: this turn is dead,
            # sweep its reply so it cannot land on the next turn.
            sweep_on_abort()
            log("BRAIN_WAIT abort: barge-in before wait")
            return None
        if FAKE_BRAIN:
            await asyncio.sleep(FAKE_DELAY)
            if aborted():
                sweep_on_abort()
                log("BRAIN_WAIT abort: seq", seq, "no longer active")
                return None
            timers["brain_reply"] = time.monotonic()
            return FAKE_REPLY
        deadline = time.monotonic() + BRAIN_TIMEOUT
        while True:
            if aborted():
                sweep_on_abort()
                log("BRAIN_WAIT abort: seq", seq, "no longer active")
                return None
            wait = deadline - time.monotonic()
            if wait <= 0:
                return None
            # Poll in short slices when seq-guarded so a hangup/new call
            # aborts promptly even if no reply ever arrives.
            poll = min(wait, 0.05) if (seq is not None
                                       or interrupt_check is not None) \
                else wait
            try:
                _item = await asyncio.wait_for(queue.get(), timeout=poll)
                got_turn, text, _part_idx, _final, _payload = \
                    _say_item_full(_item)
            except asyncio.TimeoutError:
                if time.monotonic() >= deadline:
                    return None
                continue
            if aborted():
                if got_turn is not None and got_turn != turn_id:
                    queue.put_nowait(_item)
                    log("BRAIN_WAIT abort: seq", seq,
                        "requeued reply for turn", got_turn)
                else:
                    log("BRAIN_WAIT abort: seq", seq,
                        "dropped own/legacy reply")
                return None
            if got_turn is not None and got_turn != turn_id:
                log("SAY dropped stale turn", got_turn, "!=", turn_id)
                if _payload:
                    write_say_audio_ack(_payload, "rejected", "stale_turn")
                    cleanup_say_audio_file(_payload)
                continue
            if not (text or "").strip():
                log("SAY dropped empty reply")
                continue
            timers["brain_reply"] = time.monotonic()
            timers["reply_final"] = _final
            timers["reply_audio"] = _payload
            return text
    finally:
        stop_filler(filler_task, filler_stop)


async def main():
    import keyring
    from faster_whisper import WhisperModel
    from pipecat.frames.frames import InputAudioRawFrame, OutputAudioRawFrame
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.pipeline.runner import PipelineRunner
    from pipecat.pipeline.task import PipelineParams, PipelineTask
    from pipecat.processors.frame_processor import FrameProcessor
    from pipecat.transports.sip.connection import SIPConnection
    from pipecat.transports.sip.media_encryption import SIPMediaEncryption
    from pipecat.transports.sip.transport import SIPParams, SIPTransport

    if not acquire_lock():
        raise SystemExit("ALREADY_RUNNING")
    password = keyring.get_password(
        "twin-linphone", "sip:assistant_example@sip.linphone.org")
    if not password:
        raise SystemExit("NO_PASSWORD")

    media_cfg = sip_media_config()
    # Summary is secret-free by construction (no TURN credentials).
    log("SIP_CONFIG", json.dumps(media_cfg["summary"]))
    connection = SIPConnection(
        user="assistant_example", domain="sip.linphone.org", password=password,
        transport="tls", media_encryption=SIPMediaEncryption.SRTP,
        audio_codecs=media_cfg["audio_codecs"],
        extra_params=media_cfg["extra_params"],
        extra_config=media_cfg["extra_config"],
        expose_headers=SIP_EXPOSE_HEADERS,
        instance_id=stable_instance_id(), reg_interval=120,
        native_log_level="info")  # info: codec/SRTP-suite/stream lines
    transport = SIPTransport(connection, params=SIPParams(
        auto_answer=False, audio_in_enabled=True, audio_out_enabled=True,
        audio_in_sample_rate=SR, audio_out_sample_rate=SR,
        audio_in_channels=1, audio_out_channels=1))

    buf = bytearray()

    class Recorder(FrameProcessor):
        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            if isinstance(frame, InputAudioRawFrame):
                buf.extend(frame.audio)
            await self.push_frame(frame, direction)

    # Pipecat idle detection defaults to cancelling after 300s without
    # activity frames (BotSpeaking/UserSpeaking/...). This daemon is
    # long-lived and pushes raw audio frames only, so that timer fired
    # mid-call while the brain was composing (2026-12-29: filler played,
    # then pipeline cancelled before closing reply). User was not idle;
    # the pipeline was. Disable idle cancellation entirely: call end is
    # owned by SIP events / closing timeout / watchdog, not Pipecat.
    try:
        task = PipelineTask(
            Pipeline([transport.input(), Recorder(), transport.output()]),
            params=PipelineParams(allow_interruptions=True),
            idle_timeout_secs=None, cancel_on_idle_timeout=False)
    except TypeError:  # older Pipecat without idle kwargs
        task = PipelineTask(
            Pipeline([transport.input(), Recorder(), transport.output()]),
            params=PipelineParams(allow_interruptions=True))
    log("PIPELINE_IDLE_TIMEOUT disabled (daemon owns call end)")
    # call_state: idle -> dialing -> in_call -> closing -> idle.
    # "closing" remains admission-blocking until the SIP-ended callback.
    # in_call mirrors call_state == "in_call" for the many existing checks.
    state = {"in_call": False, "call_state": "idle", "active_seq": None,
             "opening": None, "opening_parts": None, "answered_ts": None,
             "flow_obj": None, "flow_update_audio": [],
             "last_trigger": None, "last_text_id": None,
             "last_text_ts": 0.0, "say_queue": asyncio.Queue(),
             "last_say": None, "last_say_audio": None, "muse_stop_id": None,
             "registered": False, "registered_ts": None,
             "call_seq": 0, "greeted_seq": -1, "last_outcome": "none",
             "last_spoken": "", "filler_audio": {},
             "state_since": time.monotonic(),
             "whisper_ready": False, "tts_ready": False,
             "media_event_ts": None, "media_event_count": 0,
             "media_event_last": "", "out_frames": 0, "out_bytes": 0,
             "precache_cached": 0, "precache_errors": 0,
             "started_ts": time.time(), "wake_count": 0,
             "last_wake_gap_s": None, "registration_unverified": False,
             "registration_unverified_since": None,
             "barge_audio": None, "barge_pending": False,
             "barge_detector": None, "converse_task": None,
             "ringing": False, "ringing_ts": None,
             "call_direction": None, "local_hangup_reason": "",
             "pin_required": False, "pin_dtmf": "",
             "pin_lockout_until": 0.0,
             "silence_secs": SILENCE_SECS,
             "last_activity_mono": time.monotonic(),
             "out_audio_s": 0.0,
             "kokoro_ok": False, "prewarm_error": None,
             "sip_restart_exit": False}

    def set_call_state(new_state: str):
        state["call_state"] = new_state
        state["in_call"] = new_state == "in_call"
        state["state_since"] = time.monotonic()
        log("CALL_STATE", new_state)
        # Fresh status on every transition: the parent watcher must not
        # wait for the 30 s heartbeat to learn in_call flipped.
        # write_status is defined later in main(); resolved at call
        # time, and no transition happens before it exists.
        try:
            write_status()
        except NameError:
            pass
    model_holder: dict = {}
    prewarm_done = asyncio.Event()
    registered_event = asyncio.Event()

    async def prewarm():
        """Load Whisper + Kokoro and cache filler audio off the call path.
        Registration proceeds in parallel; triggers wait for this."""
        async def _load_precache():
            # Muse-voice precache manifests already in inbox.
            # Started as a task alongside STT load (below): decode
            # is CPU/ffmpeg work that does not depend on Whisper,
            # so serialising it after model load + warmup added its
            # whole duration to time-to-ready after every restart.
            try:
                inbox = HERE / "audio_inbox"
                inbox.mkdir(exist_ok=True)
                _manifests = sorted(inbox.glob("*.precache.json"))
                _sem = asyncio.Semaphore(2)  # 4-wide starved SIP thread

                async def _load_one(mf):
                    async with _sem:
                        try:
                            return mf, await asyncio.to_thread(
                                validate_say_audio_manifest,
                                json.loads(mf.read_text())), None
                        except Exception as e:
                            return mf, None, e

                for mf, payload, _err in await asyncio.gather(
                        *(_load_one(mf) for mf in _manifests)):
                    if _err is not None:
                        log("MUSE_PRECACHE_LOAD_ERROR", mf.name,
                            repr(_err))
                    elif payload["kind"] == "precache":
                        muse_cache_put(payload["text"], payload["pcm"])
                rotate_audio_inbox()
                log("MUSE_PRECACHE loaded", muse_cache_stats())
            except Exception as e:
                log("MUSE_PRECACHE_ERROR", repr(e))

        _precache_task = asyncio.create_task(_load_precache())
        try:
            def _load_stt():
                try:
                    import stt_backend
                    cfg = stt_backend.STTConfig.from_env()
                    cfg.initial_prompt = INITIAL_PROMPT
                    return stt_backend.STTEngine(cfg, log=log)
                except Exception as e:
                    log("STT_BACKEND_MODULE_FALLBACK", repr(e))
                    return None
            engine = await asyncio.to_thread(_load_stt)
            if engine is not None:
                model_holder["engine"] = engine
                state["stt_info"] = engine.info
                # Single source of truth: endpoint loop + status use
                # the engine config actually loaded (env > profile).
                # Before: profile said speculative=true while the
                # loop read a separate env flag=false, so it was OFF.
                state["speculative_stt"] = bool(engine.cfg.speculative)
                state["speculative_after"] = float(
                    engine.cfg.speculative_after)
                # Endpoint silence single source = loaded profile
                # (env already won inside from_env). Before part A
                # the profile's 0.55 s was silently ignored and the
                # daemon default 0.65 s always endpointed.
                state["silence_secs"] = min(
                    max(float(engine.cfg.silence_secs), 0.35), 1.0)
                log("SPECULATIVE_EFFECTIVE", state["speculative_stt"],
                    state["speculative_after"],
                    "silence_effective", state["silence_secs"])
            else:
                model_holder["model"] = await asyncio.to_thread(
                    WhisperModel, "base", device="cpu",
                    compute_type="int8")
                state["stt_info"] = {"backend": "faster-whisper",
                                      "model": "base",
                                      "speculative": SPECULATIVE_STT}
                state["speculative_stt"] = SPECULATIVE_STT
                state["speculative_after"] = SPECULATIVE_AFTER
            state["whisper_ready"] = True
            log("WHISPER_READY")
            if WHISPER_WARMUP:
                # First-inference cost must not land on the owner's first
                # question. Failure is logged, never fatal: dummy
                # noise failing does not prove real speech would.
                try:
                    _t0 = time.monotonic()
                    await asyncio.to_thread(
                        transcribe_audio, warmup_pcm16(1.0), False)
                    log("WHISPER_WARMUP_MS",
                        round((time.monotonic() - _t0) * 1000))
                except Exception as e:
                    log("WHISPER_WARMUP_ERROR", repr(e))
            # Verify Kokoro itself, not just the Daniel fallback: synth the
            # first filler through Kokoro directly before caching the rest.
            if MUSE_VOICE_ONLY:
                # Kokoro is not a fallback in one-voice mode; do not
                # warm it or let its health gate a Muse-voice call.
                state["kokoro_ok"] = False
                log("MUSE_VOICE_ONLY on: Kokoro/Edge/Daniel disabled")
            else:
                try:
                    # Verify local Kokoro fallback itself even in Edge mode;
                    # do not cache this probe under the active voice key.
                    await asyncio.to_thread(
                        _kokoro_pcm16, pronounce(FILLERS[0]),
                        "ultron_stronger" if VOICE_PRESET == "openultron"
                        else None)
                    state["kokoro_ok"] = True
                except Exception as e:
                    log("KOKORO_PREWARM_ERROR (Daniel fallback would be used)", e)
            await _precache_task
            filler_sources = {}
            for text in FILLERS:
                _muse = muse_cache_get(text)
                if _muse:
                    state["filler_audio"][text] = _muse
                    filler_sources[text] = "muse_voice"
                    continue
                if MUSE_VOICE_ONLY:
                    # Missing exact Muse filler = silence, never a
                    # deep/fast substitute voice.
                    filler_sources[text] = "muse_missing_silence"
                    log("MUSE_FILLER_MISSING exact precache absent:", text)
                    continue
                audio, source = await asyncio.to_thread(
                    _tts_pcm16_with_source, text, "filler")
                state["filler_audio"][text] = audio
                filler_sources[text] = source
            # Trim Kokoro silence padding + cap: fillers must stay <1 s
            # or they block replies ("One sec." measured 1.6 s raw).
            # NEVER trim/time-compress Muse audio: that was the fast
            # third voice User heard.
            for text, audio in list(state["filler_audio"].items()):
                trimmed = audio if filler_sources.get(text) == "muse_voice" \
                    else trim_filler_audio(audio)
                state["filler_audio"][text] = trimmed
                # Only primary-source audio enters the cache: trimmed
                # fallback cached here would outlive recovery and keep
                # serving the wrong voice under the active key.
                if filler_sources.get(text) in (
                        "kokoro", "edge_openultron", "openultron_local",
                        "cache"):  # muse_voice stays in muse cache only
                    _tts_cache_put(_tts_cache_key(pronounce(text)),
                                   trimmed)
                log("FILLER_AUDIO", repr(text),
                    round(len(trimmed) / 2 / SR, 2), "s",
                    "(raw", round(len(audio) / 2 / SR, 2), "s)",
                    "WARN >1s" if len(trimmed) / 2 / SR > 1.0 else "")
            # Muse-only ready must mean greeting/filler exact audio
            # + precache coverage, not merely "mode is on": health
            # said ready while greeting would be silence/closest.
            _missing = muse_precache_missing()
            _expected = len(precache_texts())
            _coverage_ok = _expected == 0 or \
                len(_missing) <= max(2, _expected // 20)
            state["tts_ready"] = (
                len(state["filler_audio"]) == len(set(FILLERS))
                and _coverage_ok) if MUSE_VOICE_ONLY else (
                len(state["filler_audio"]) == len(set(FILLERS)))
            log("TTS_READY fillers cached:", len(state["filler_audio"]),
                "tts_cache:", len(_tts_cache),
                "kokoro_ok:", state["kokoro_ok"])
            if not state["tts_ready"]:
                raise RuntimeError("filler cache incomplete")
            # Ready NOW: triggers/inbound must not wait for ~50
            # precache synths. Precache continues below in priority
            # order; prewarm_done means "ready gate passed", and the
            # finally clause re-setting it is harmless.
            prewarm_done.set()
            write_status()
            # Pre-synthesise common + local-brain replies into the TTS
            # cache so those answers are instant cache hits on a call.
            # precache_texts() = split_for_speech() parts (what speak()
            # actually requests), deduped, priority-ordered. Pauses
            # while a call is active so it never contends for the
            # synth lock with a live reply; one bad text is counted,
            # not fatal to every future call.
            if MUSE_VOICE_ONLY:
                _missing = muse_precache_missing()
                state["precache_cached"] = (
                    len(muse_precache_texts()) - len(_missing))
                state["precache_errors"] = len(_missing)
                log("MUSE_PRECACHE_COVERAGE cached:",
                    state["precache_cached"], "missing:", len(_missing),
                    "first_missing:", _missing[:5])
                write_status()
                return
            for text in precache_texts_for_tts():
                while state["call_state"] != "idle":
                    await asyncio.sleep(0.25)
                try:
                    await asyncio.to_thread(tts_pcm16, text, "common")
                    state["precache_cached"] += 1
                except Exception as e:
                    state["precache_errors"] += 1
                    log("PRECACHE_ERROR", repr(text[:40]), repr(e))
            log("PRECACHE_DONE cached:", state["precache_cached"],
                "errors:", state["precache_errors"],
                "tts_cache:", len(_tts_cache))
        except Exception as e:
            # Honest failure: prewarm_done means "attempt finished", NOT
            # success. Triggers/inbound gate on whisper_ready+tts_ready.
            state["prewarm_error"] = str(e)
            log("PREWARM_ERROR", e)
        finally:
            prewarm_done.set()
            write_status()

    async def with_timeout(coro, secs: float, label: str):
        try:
            return await asyncio.wait_for(coro, timeout=secs)
        except asyncio.TimeoutError:
            log("TIMEOUT", label, secs, "s (thread may linger, state freed)")
            raise

    def seq_active(seq: int | None) -> bool:
        return is_current_call(state["active_seq"], seq, state["in_call"])

    _stt_lock = threading.Lock()

    def transcribe_audio(audio: bytes, vad_filter=None) -> str:
        """Whisper on int16 PCM bytes. Serialised: a discarded
        speculative decode must never run concurrently with the real
        one (CTranslate2 thread-safety is not assumed)."""
        if "engine" in model_holder:
            # Engine serialises internally; speculative + real share it.
            return model_holder["engine"].transcribe_pcm16(
                audio, vad_filter)
        import numpy as np
        data = (np.frombuffer(audio[: len(audio) // 2 * 2],
                              dtype=np.int16).astype(np.float32)
                / 32768.0)
        kwargs = whisper_kwargs()
        if vad_filter is not None:
            kwargs["vad_filter"] = vad_filter
        with _stt_lock:
            segs, _ = model_holder["model"].transcribe(data, **kwargs)
            return " ".join(seg.text.strip() for seg in segs).strip()

    def touch_activity():
        state["last_activity_mono"] = time.monotonic()

    async def try_hangup(reason: str):
        """Best-effort SIP hangup when twin ends the conversation.
        connection.hangup is the documented lower-level Pipecat API
        (mac-route cheat sheet) but unproven in this daemon, so:
        absent/error/timeout is logged and state release proceeds
        exactly as before. Never raises."""
        if not HANGUP_ON_END:
            return
        state["local_hangup_reason"] = reason
        hangup = getattr(connection, "hangup", None)
        if hangup is None:
            log("HANGUP unavailable on connection, reason", reason)
            return
        try:
            result = hangup()
            if asyncio.iscoroutine(result):
                await asyncio.wait_for(result, timeout=3)
            log("HANGUP sent reason", reason)
        except Exception as e:
            log("HANGUP_ERROR reason", reason, repr(e))

    def new_barge_detector():
        state["barge_detector"] = (
            BargeDetector(time.monotonic() + BARGE_ARM_SECS)
            if BARGE_IN else None)
        return state["barge_detector"]

    def barge_poll() -> bool:
        """Poll inbound audio for a barge-in during playback / brain
        wait. On trigger, capture from ~0.2 s before the loud streak
        onset; listen_turn consumes it as the next utterance."""
        if not BARGE_IN:
            return False
        if state["barge_pending"]:
            return True
        detector = state.get("barge_detector")
        if detector is None or not state["in_call"]:
            return False
        now = time.monotonic()
        if detector.feed(now, trailing_rms_above(buf, BARGE_RMS)):
            onset = detector.onset or now
            back = int(max(now - onset + 0.2, 0.0) * SR) * 2
            state["barge_audio"] = bytes(buf[max(0, len(buf) - back):])
            state["barge_pending"] = True
            _stat_inc("barge_in")
            log("BARGE_IN captured_s=",
                round(len(state["barge_audio"]) / 2 / SR, 2))
            return True
        return False

    async def sleep_with_barge(duration: float) -> bool:
        """Sleep in 50 ms slices polling for barge-in. Returns True
        if barged. Plain sleep when barge-in is disabled."""
        if not BARGE_IN:
            await asyncio.sleep(duration)
            return False
        deadline = time.monotonic() + duration
        while True:
            if barge_poll():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return state["barge_pending"]
            await asyncio.sleep(min(0.05, remaining))

    async def speak_audio(audio: bytes, label: str, text: str,
                          seq: int | None = None) -> bool:
        if not seq_active(seq):
            log("SPEAK abort: seq", seq, "no longer active "
                f"(active={state['active_seq']})", label, text[:40])
            return False
        state["out_frames"] += 1
        state["out_bytes"] += len(audio)
        state["out_audio_s"] += len(audio) / 2 / SR
        log("SPEAKING", label, round(len(audio) / 2 / SR, 2), "s:",
            text[:80], "out_frames=", state["out_frames"],
            "out_audio_s=", round(state["out_audio_s"], 2))
        state["last_spoken"] = text
        touch_activity()
        if not BARGE_IN:
            await task.queue_frames([OutputAudioRawFrame(
                audio=audio, sample_rate=SR, num_channels=1)])
            await asyncio.sleep(len(audio) / 2 / SR + SPEAK_TAIL_SECS)
            return True
        # Barge mode: 0.25 s frames + poll between them. Already
        # queued audio (<0.25 s) cannot be recalled: honest limit.
        chunk = SR // 2  # 0.25 s of PCM16 mono, in bytes
        for off in range(0, len(audio), chunk):
            if not seq_active(seq):
                return False
            part = audio[off:off + chunk]
            await task.queue_frames([OutputAudioRawFrame(
                audio=part, sample_rate=SR, num_channels=1)])
            if await sleep_with_barge(len(part) / 2 / SR):
                log("SPEAK interrupted by barge-in:", label, text[:40])
                return False
        await sleep_with_barge(SPEAK_TAIL_SECS)
        return not state["barge_pending"]

    async def speak_muse_payload(payload: dict, seq=None) -> str:
        """Chunked Muse-voice playback: 0.5 s frames, seq + parent
        stop check between chunks. Returns played|interrupted.
        Already-queued chunk (<0.5 s) cannot be recalled: honest
        barge limit, no listen-while-speaking claim."""
        pcm, text = payload["pcm"], payload["text"]
        state["last_spoken"] = text
        touch_activity()
        chunk = SR // 2 if BARGE_IN else SR  # 0.25 s barge / 0.5 s
        for off in range(0, len(pcm), chunk):
            if not seq_active(seq) or (
                    state.get("muse_stop_id")
                    and state["muse_stop_id"] in
                    (payload.get("id"), payload.get("turn_id"), "all")):
                write_say_audio_ack(payload, "interrupted", "stop_or_hangup")
                cleanup_say_audio_file(payload)
                return "interrupted"
            part = pcm[off:off + chunk]
            state["out_frames"] += 1
            state["out_bytes"] += len(part)
            state["out_audio_s"] += len(part) / 2 / SR
            await task.queue_frames([OutputAudioRawFrame(
                audio=part, sample_rate=SR, num_channels=1)])
            if await sleep_with_barge(len(part) / 2 / SR):
                write_say_audio_ack(payload, "interrupted", "barge_in")
                cleanup_say_audio_file(payload)
                return "interrupted"
        await sleep_with_barge(SPEAK_TAIL_SECS)
        log("SPEAKING muse_voice", payload.get("duration_s"), "s:",
            text[:80])
        write_say_audio_ack(payload, "played")
        cleanup_say_audio_file(payload)
        return "played"

    async def speak(text: str, name: str = "reply",
                    timers: dict | None = None, seq: int | None = None):
        """Sentence-chunked: synth sentence 1, speak it while synth-ing next.
        Seq-guarded: if this call ended / a new call took over while TTS
        was synthesising, nothing is spoken into the new call."""
        if not (text or "").strip():
            log("SPEAK skipped empty text")
            return
        if not seq_active(seq):
            log("SPEAK abort: seq", seq, "no longer active", name)
            return
        sentences = split_for_speech(clean_spoken_text(text))
        if MUSE_VOICE_ONLY:
            # Exact Muse sentence audio only. Missing sentence ->
            # closest precached Muse line once, else silence. Never
            # Kokoro/Edge/Daniel, never time-compressed filler audio.
            spoke_closest = False
            for sentence in sentences:
                if not seq_active(seq) or state["barge_pending"]:
                    return
                audio = muse_cache_get(sentence)
                if audio is None:
                    _stat_inc("muse_only_missing_exact")
                    log("MUSE_ONLY_MISSING_EXACT", repr(sentence[:80]),
                        "name=", name)
                    if not spoke_closest:
                        closest = muse_closest_text(sentence)
                        if closest:
                            audio = muse_cache_get(closest)
                            sentence = closest
                            spoke_closest = True
                            _stat_inc("muse_only_closest")
                    if audio is None:
                        continue
                if timers is not None and "tts_first_audio" not in timers:
                    timers["tts_first_audio"] = time.monotonic()
                    timers["tts_first_chars"] = float(len(sentence))
                await speak_audio(audio, name, sentence, seq=seq)
            return

        def fetch(i):
            cached = muse_cache_get(sentences[i])
            if cached:
                async def _hit():
                    return cached
                return asyncio.ensure_future(_hit())
            return asyncio.ensure_future(with_timeout(
                asyncio.to_thread(tts_pcm16, sentences[i], name), 30,
                "tts"))

        def abandon(fut):
            # Aborted prefetch: thread may still finish; swallow its
            # result/exception so it never logs as unretrieved.
            if fut is not None and not fut.done():
                fut.cancel()
                fut.add_done_callback(
                    lambda f: None if f.cancelled() else f.exception())

        next_audio = fetch(0)
        for i, sentence in enumerate(sentences):
            try:
                audio = await next_audio
            except Exception as e:
                # One sentence's synth failing must not kill the whole
                # converse loop; skip it, speak the rest.
                log("SPEAK_TTS_ERROR sentence", i, repr(e))
                _stat_inc("tts_speak_error")
                audio = None
            if i + 1 < len(sentences):
                next_audio = fetch(i + 1)
            if not seq_active(seq) or state["barge_pending"]:
                log("SPEAK abort mid-reply: seq", seq,
                    "no longer active / barged at sentence", i)
                abandon(next_audio if i + 1 < len(sentences) else None)
                return
            if not audio:
                continue
            if timers is not None and "tts_first_audio" not in timers:
                timers["tts_first_audio"] = time.monotonic()
                timers["tts_first_chars"] = float(len(sentence))
            await speak_audio(audio, name, sentence, seq=seq)

    async def speak_filler(text: str, seq: int | None = None):
        if state["barge_pending"]:
            log("FILLER skipped: barge-in pending", repr(text))
            return
        if not seq_active(seq):
            log("FILLER abort: seq", seq, "no longer active", repr(text))
            return
        audio = muse_cache_get(text) or state["filler_audio"].get(text)
        if audio:
            await speak_audio(audio, "filler", text, seq=seq)
        elif MUSE_VOICE_ONLY:
            log("MUSE_FILLER_SILENCE missing exact:", repr(text))
            _stat_inc("muse_filler_silence")
        else:
            await speak(text, "filler", seq=seq)

    async def listen_turn(timers: dict, seq: int) -> bytes:
        touch_activity()
        start = time.monotonic()
        _flow = state.get("flow_obj")
        _silence = flow_endpoint_silence(
            state.get("silence_secs", SILENCE_SECS),
            _flow.state if _flow is not None else None)
        tracker = EndpointTracker(start, silence_secs=_silence)
        seed = state.get("barge_audio")
        if seed:
            # Barge-in audio captured during playback is the start of
            # this utterance; do not settle/clear it away.
            state["barge_audio"] = None
            state["barge_pending"] = False
            buf.clear()
            buf.extend(seed)
            tracker.seed_barge(
                start, len(seed) / 2 / SR,
                last_loud_offset_secs(seed, ENDPOINT_RMS))
            timers["speech_start"] = tracker.speech_start
            log("BARGE listen seeded_s=", round(len(seed) / 2 / SR, 2))
        else:
            # Settle after twin stops speaking (tail already slept).
            await asyncio.sleep(LISTEN_SETTLE_SECS)
            buf.clear()           # drop echo tail of twin's own voice
            start = time.monotonic()
            tracker = EndpointTracker(start, silence_secs=_silence)
        threshold = ENDPOINT_RMS
        noise_floor = None
        spec_task = None
        spec_valid = False
        spec_attempts = 0
        while (time.monotonic() - start < LISTEN_TIMEOUT
               and state["in_call"] and state["active_seq"] == seq):
            await asyncio.sleep(0.02)  # endpoint granularity; poll is
            # now ~5 us (rms_above), so 50 polls/s is cheap
            now = time.monotonic()
            if (ADAPTIVE_ENDPOINT and tracker.speech_start is None
                    and len(buf) >= 3200):
                # Ambient floor from the quietest pre-speech window;
                # frozen once speech starts so the owner's own voice
                # cannot raise his threshold.
                win_rms = trailing_rms(buf)
                noise_floor = win_rms if noise_floor is None else \
                    min(noise_floor, win_rms)
                threshold = adaptive_rms_threshold(noise_floor)
            # Trailing RMS window (default 0.1 s): last_loud tracks
            # the real speech end, so endpoint + filler clock are not
            # delayed by loud samples lingering in a 0.3 s window.
            loud = trailing_rms_above(buf, threshold)
            if loud and spec_task is not None:
                # Speech resumed: speculative transcript is stale.
                # Keep the handle: starting another speculative
                # queues it (and the real decode) behind the
                # discarded thread on the engine lock.
                spec_valid = False
                timers["spec_discarded"] = spec_task
                spec_task = None
                timers.pop("spec_task", None)
                timers["spec_valid"] = False
            if tracker.speech_start is not None \
                    and "speech_start" not in timers:
                timers["speech_start"] = tracker.speech_start
            endpoint = tracker.feed(now, loud, len(buf))
            if tracker.speech_start is not None \
                    and "speech_start" not in timers:
                timers["speech_start"] = tracker.speech_start
            if (state.get("speculative_stt", SPECULATIVE_STT)
                    and not endpoint and not loud
                    and tracker.last_loud is not None
                    and spec_task is None and spec_attempts < 2
                    and not (timers.get("spec_discarded") is not None
                             and not timers["spec_discarded"].done())
                    and len(buf) <= SR * 2 * 12
                    and now - tracker.last_loud >= state.get(
                        "speculative_after", SPECULATIVE_AFTER)
                    and now - tracker.last_loud
                    < tracker.required_silence()):
                snapshot = trim_turn_audio(
                    bytes(buf), tracker.speech_byte,
                    now - tracker.last_loud)
                spec_task = asyncio.create_task(
                    asyncio.to_thread(transcribe_audio, snapshot))
                spec_task.add_done_callback(
                    lambda t: None if t.cancelled() else t.exception())
                spec_valid = True
                spec_attempts += 1
                timers["spec_task"] = spec_task
                timers["spec_valid"] = True
                log("SPEC_STT started at silence_s=",
                    round(now - tracker.last_loud, 2))
            if endpoint:
                timers["speech_end"] = tracker.last_loud
                touch_activity()
                # Trim pre-speech silence + endpoint tail: STT only
                # pays for the speech span, not the waiting silence.
                return trim_turn_audio(bytes(buf), tracker.speech_byte,
                                       now - tracker.last_loud)
        if tracker.speech_start is not None:
            timers.setdefault("speech_end", tracker.last_loud)
            return trim_turn_audio(
                bytes(buf), tracker.speech_byte,
                time.monotonic() - (tracker.last_loud or start))
        return b""

    async def converse(opening: str, seq: int):
        if state["greeted_seq"] == seq:
            log("CONVERSE duplicate start ignored, seq", seq)
            return
        state["greeted_seq"] = seq
        try:
            await _converse_inner(opening, seq)
        except Exception as e:
            log("CONVERSE_ERROR seq", seq, repr(e))
            state["last_outcome"] = f"converse_error:{e}"
        finally:
            # Never wedge: if this call is still the active one, release it
            # whatever happened above. If the SIP ended-event already
            # cleared it, this is a no-op. Twin-initiated ends (bye /
            # streak / flow done) also hang up the SIP leg so it does
            # not linger ringing-open until User hangs up himself.
            if state["active_seq"] == seq:
                _local = state.get("local_hangup_reason") or ""
                state["active_seq"] = None
                begin_call_teardown(
                    state, _local or state["last_outcome"] or "converse_done",
                    set_call_state)
                log("CONVERSE released seq", seq,
                    "outcome:", state["last_outcome"])
                write_status()
                # Twin ended the conversation (bye, streak, flow
                # done, converse_done, error): hang up the SIP leg
                # so it does not linger until User hangs up. If
                # User hung up first, _ended already cleared
                # active_seq and this finally is a no-op above.
                await try_hangup(_local or state["last_outcome"]
                                 or "converse_done")

    async def _converse_inner(opening: str, seq: int):
        # Drop any brain replies queued before this call started.
        while not state["say_queue"].empty():
            state["say_queue"].get_nowait()
        def is_active():
            return seq_active(seq)

        async def filler_for_seq(text: str):
            await speak_filler(text, seq=seq)

        async def opening_speak_one(audio, label, text):
            await speak_audio(audio, label, text, seq=seq)

        opening = shorten_opening(opening)
        # Opening parts are pre-generated per sentence before dialling
        # (outbound); inbound synths here, inside the gate window, mostly
        # TTS-cache hits from prewarm. Never one long frame again: losing
        # frame 1 to ICE/SRTP renegotiation must not lose the rest.
        parts = state.get("opening_parts")
        if parts and " ".join(t for t, _ in parts) != opening:
            parts = None  # stale/uncapped pregen; rebuild from opening
        if not parts:
            parts = []
            for sentence in split_for_speech(opening):
                if MUSE_VOICE_ONLY:
                    audio = muse_cache_get(sentence)
                    if audio is None:
                        closest = muse_closest_text(sentence)
                        if closest:
                            sentence, audio = closest, muse_cache_get(closest)
                    if audio is None:
                        log("MUSE_OPENING_SILENCE missing exact:",
                            repr(sentence[:80]))
                        continue
                    parts.append((sentence, audio))
                else:
                    audio = await with_timeout(
                        asyncio.to_thread(tts_pcm16, sentence, "opening"),
                        60, "tts")
                    parts.append((sentence, audio))
        if not is_active():
            log("GREETING abort before gate: call ended")
            return
        answered_ts = state.get("answered_ts") or time.monotonic()
        if not await greeting_gate(
                answered_ts, GREETING_GATE_SECS, is_active,
                last_media_event=lambda: state["media_event_ts"],
                quiet_secs=MEDIA_QUIET_SECS,
                max_secs=GREETING_GATE_MAX_SECS):
            return
        try:  # negotiated rates/readiness, whatever the stack reports
            info = connection.audio_info()
            log("MEDIA_INFO", str(info)[:300] if info else None,
                "media_events=", state["media_event_count"],
                "last=", state["media_event_last"])
        except Exception as e:
            log("MEDIA_INFO_ERROR", repr(e))
        log("GREETING_START parts=", len(parts),
            "since_answered_s=", round(time.monotonic() - answered_ts, 2),
            "media_events=", state["media_event_count"])
        events_before = state["media_event_count"]
        new_barge_detector()
        completed = await speak_parts(
            parts, opening_speak_one, OPENING_GAP_SECS, is_active,
            pad_first=True,
            should_stop=lambda: state["barge_pending"])
        state["last_spoken"] = opening  # echo guard vs whole greeting
        state["last_reply_text"] = opening
        log("GREETING_END completed=", completed,
            "since_answered_s=", round(time.monotonic() - answered_ts, 2),
            "media_events_during=",
            state["media_event_count"] - events_before,
            "out_frames=", state["out_frames"])
        if not completed and not state["barge_pending"]:
            return
        # Renegotiation during the greeting is the 18:39 failure mode:
        # repeat once after a short quiet wait (bounded), never loop.
        if (GREETING_REPEAT and not state["barge_pending"]
                and state["media_event_count"] > events_before
                and is_active()):
            log("GREETING_REPEAT media event during greeting; repeating once")
            if not await greeting_gate(
                    time.monotonic(), 0.4, is_active,
                    last_media_event=lambda: state["media_event_ts"],
                    quiet_secs=MEDIA_QUIET_SECS, max_secs=3.0,
                    label="GREETING_REPEAT_GATE"):
                return
            events_before = state["media_event_count"]
            # Repeat only the identity line, not the whole opening:
            # a full repeat doubles an already-long greeting.
            completed = await speak_parts(
                parts[:1], opening_speak_one, OPENING_GAP_SECS,
                is_active, pad_first=True,
                should_stop=lambda: state["barge_pending"])
            state["last_spoken"] = opening
            log("GREETING_REPEAT_END completed=", completed,
                "media_events_during=",
                state["media_event_count"] - events_before,
                "out_frames=", state["out_frames"])
            if not completed and not state["barge_pending"]:
                return

        if state.get("pin_required"):
            # PIN gate: no heard.json, no brain, no local/personal
            # replies until verified. Spoken digits or DTMF keypad
            # (buffer filled by on_dtmf_event). Transcript/digits are
            # never logged. Greeting already used precached lines;
            # User knows from setup to say/type his PIN now.
            _stored = load_inbound_pin_hash()
            _ok = False
            for _attempt in range(INBOUND_PIN_MAX_ATTEMPTS):
                if not is_active():
                    return
                _dtmf = state.get("pin_dtmf", "")
                if "#" in _dtmf or len(extract_pin_digits(_dtmf)) >= 4:
                    _pin = extract_pin_digits(_dtmf.split("#")[0])
                    state["pin_dtmf"] = ""
                else:
                    _timers: dict = {}
                    _audio = await listen_turn(_timers, seq)
                    _dtmf = state.get("pin_dtmf", "")
                    if _dtmf:
                        _pin = extract_pin_digits(_dtmf.split("#")[0])
                        state["pin_dtmf"] = ""
                    elif _audio:
                        try:
                            _txt = await with_timeout(
                                asyncio.to_thread(
                                    transcribe_audio, _audio),
                                STT_TIMEOUT, "pin_transcribe")
                        except Exception:
                            _txt = ""
                        _pin = extract_pin_digits(
                            clean_transcript(_txt))
                    else:
                        _pin = ""
                if verify_inbound_pin(_pin, _stored):
                    _ok = True
                    break
                log("INBOUND_PIN fail attempt", _attempt + 1)
                if _attempt + 1 < INBOUND_PIN_MAX_ATTEMPTS:
                    await speak("Say that again.", "retry",
                                seq=seq)
            state["pin_required"] = False
            state["pin_dtmf"] = ""
            if not _ok:
                state["pin_lockout_until"] = (
                    time.time() + INBOUND_PIN_LOCKOUT_SECS)
                state["last_outcome"] = "inbound_pin_failed"
                state["local_hangup_reason"] = "inbound_pin_failed"
                log("INBOUND_PIN lockout secs",
                    INBOUND_PIN_LOCKOUT_SECS)
                return
            log("INBOUND_PIN verified")
            notify_inbound_wake_async()
            await speak("I can hear you.", "reply", seq=seq)
        brain_timeout_spoken = False
        silent_streak = 0
        unheard_streak = 0
        for turn in range(MAX_TURNS):
            if not state["in_call"] or state["active_seq"] != seq:
                break
            timers: dict = {"turn_start": time.monotonic()}
            audio = await listen_turn(timers, seq)
            if not state["in_call"] or state["active_seq"] != seq:
                break
            # Filler pre-armed NOW (speech end known, before STT),
            # clocked from speech_end, but GATED: it can only speak
            # once classification confirms a brain turn, so local/
            # flow turns never hear "One sec." (User, 2026-12-28).
            # Cycle3: previously the scheduler only started after
            # STT+classification, so its speech-end clock was late.
            filler_stop = asyncio.Event()
            filler_gate = asyncio.Event()
            # turn_id is minted after STT; the holder lets the filler
            # stand down if the brain reply beat the gate (checked
            # only after gate.set(), by which time the id is set).
            filler_turn: dict = {}
            filler_task = asyncio.create_task(filler_scheduler(
                filler_for_seq, timers, filler_stop,
                is_active=is_active, gate=filler_gate,
                should_skip=lambda: bool(filler_turn.get("id")) and
                say_queue_has_reply(state["say_queue"],
                                    filler_turn["id"]))) \
                if audio and not FAKE_BRAIN else None
            if not audio:
                stop_filler(filler_task, filler_stop)
                silent_streak += 1
                if streak_action(silent_streak, MAX_SILENT_TURNS) == "end":
                    log("SILENT_STREAK_END", silent_streak)
                    state["last_outcome"] = "silent_streak_end"
                    state["local_hangup_reason"] = "silent_streak_end"
                    await speak(FLOW_ENDING, "retry", seq=seq)
                    break
                await speak("I did not hear anything. Say that again.",
                            "retry", seq=seq)
                continue
            # Barge detector for this turn: armed shortly after
            # speech end, polled during brain wait + filler + reply.
            new_barge_detector()

            def save_turn_wav():  # debug artefact, off the critical path
                try:
                    with wave.open(str(HERE / "last_turn.wav"), "wb") as w:
                        w.setnchannels(1); w.setsampwidth(2)
                        w.setframerate(SR); w.writeframes(audio)
                except Exception:
                    pass

            text = None
            _spec = timers.get("spec_task")
            if _spec is not None and timers.get("spec_valid"):
                try:
                    text = await with_timeout(_spec, STT_TIMEOUT,
                                              "spec_transcribe")
                    timers["spec_stt_hit"] = time.monotonic()
                    log("SPEC_STT_HIT")
                except Exception as e:
                    log("SPEC_STT_ERROR (real decode next)", repr(e))
                    text = None
            if text is None:
                try:
                    text = await with_timeout(
                        asyncio.to_thread(transcribe_audio, audio),
                        STT_TIMEOUT, "transcribe")
                except Exception as e:
                    log("TRANSCRIBE_ERROR", e); text = ""
            if state["active_seq"] != seq:
                stop_filler(filler_task, filler_stop)
                break  # hung up + new call started; never speak into it
            timers["stt_done"] = time.monotonic()
            text = apply_glossary(clean_transcript(text))
            # Debug WAV only when diagnostic (empty/garbled) or
            # explicitly enabled: writing it every turn put disk/CPU
            # work inside the brain-wait window for no benefit.
            if SAVE_TURN_WAV or not text or is_garbled_transcript(text):
                asyncio.create_task(asyncio.to_thread(save_turn_wav))
            log("HEARD_TEXT:", repr(text))
            if text and is_echo(text, state["last_spoken"]):
                stop_filler(filler_task, filler_stop)
                _stat_inc("echo_dropped")
                log("ECHO dropped:", repr(text))
                continue
            if not text or is_garbled_transcript(text):
                # Bracketed Whisper markers ([inaudible]) are noise,
                # not a brain turn: same local unheard path as empty.
                stop_filler(filler_task, filler_stop)
                unheard_streak += 1
                # Do NOT write heard.json for empty transcripts: the brain
                # must never be woken for silence/noise.
                if streak_action(unheard_streak, MAX_SILENT_TURNS) == "end":
                    log("UNHEARD_STREAK_END", unheard_streak)
                    state["last_outcome"] = "unheard_streak_end"
                    state["local_hangup_reason"] = "unheard_streak_end"
                    await speak(FLOW_ENDING, "reply", seq=seq)
                    break
                await speak("I heard sound but could not make out words.",
                            "reply", seq=seq)
                continue
            silent_streak = 0
            unheard_streak = 0
            turn_id = f"{seq}-{turn}-{int(time.time() * 1000)}"
            filler_turn["id"] = turn_id
            # Local instant brain first: known intents answer now from
            # the precached TTS, no brain wait at all. heard.json is
            # still written (needs_brain=False) so the parent can see
            # the turn and must not reply to it.
            # Normalise once, share across reply/action/payload.
            normalised = _normalise_utterance(text)
            action = local_action(text, normalised=normalised)
            flow_obj = state.get("flow_obj")
            flow_result = None
            flow_audio_payloads = []
            local_text = None
            if flow_obj is not None and LOCAL_BRAIN and \
                    flow_local_preempt(text, flow_obj.state):
                # Name/age/hear-me: instant local, flow does not advance.
                local_text = muse_only_local_reply(
                    text, local_reply(
                        text, last_spoken=state.get("last_reply_text", ""),
                        normalised=normalised))
                flow_result = {"state": flow_obj.state, "done": False}
                if local_text is None:
                    flow_obj._resume_state = flow_obj.state
                    flow_result["needs_brain"] = True
            elif flow_obj is not None:
                flow_result = flow_obj.handle(text)
                action = flow_result.get("action") or action
                if flow_result.get("intent"):
                    _intent = flow_result["intent"]
                    atomic_write_json(HERE / "callback_intent.json",
                                      _intent)
                    if _intent.get("kind") == "callback_cancel":
                        clear_callback_schedule()
                    elif _intent.get("call_at"):
                        save_callback_schedule(_intent)
                        log("CALLBACK_INTENT", _intent["call_at"],
                            _intent["dedupe_key"])
                if not flow_result["needs_brain"]:
                    local_text = flow_result["reply"]
                    if flow_result.get("delivered"):
                        flow_audio_payloads = [
                            a for a in state.get("flow_update_audio", [])
                            if a]
                    if MUSE_VOICE_ONLY and local_text and \
                            not flow_audio_payloads and \
                            muse_exact_audio(local_text) is None:
                        # Update/confirm audio was not precached:
                        # brain renders this exact line instead of
                        # silence/closest-line. Resume prompt follows.
                        log("FLOW_PRECACHE_MISSING brain renders:",
                            repr(local_text[:80]))
                        flow_result = {**flow_result,
                                       "needs_brain": True,
                                       "reply_hint": local_text}
                        flow_obj._resume_state = flow_result["state"]
                        local_text = None
                else:
                    local_text = None
            elif explicit_callback(text):
                _reply, _intent = explicit_callback(text)
                atomic_write_json(HERE / "callback_intent.json",
                                  _intent)
                save_callback_schedule(_intent)
                local_text = _reply
                flow_result = {"state": "free", "done": False,
                               "intent": _intent}
            else:
                local_text = (local_reply(
                    text, last_spoken=state.get("last_reply_text", ""),
                    normalised=normalised) if LOCAL_BRAIN else None)
                # Muse-only: instant local answer only with exact
                # Muse audio; otherwise parent brain renders Muse TTS.
                local_text = muse_only_local_reply(text, local_text)
            atomic_write_json(HERE / "heard.json",
                              heard_payload(turn_id, text, time.time(),
                                            local_text, action=action,
                                            flow=flow_result))
            # Debug artefact AFTER heard.json: it must not delay the
            # brain notification it merely mirrors.
            try:
                (HERE / "last_heard.txt").write_text(text)
            except Exception:
                pass
            timers["brain_sent"] = time.monotonic()
            if local_text is not None:
                stop_filler(filler_task, filler_stop)
                timers["brain_reply"] = time.monotonic()
                timers["local_reply"] = time.monotonic()
                _stat_inc("local_turn")
                log("LOCAL_REPLY:", local_text[:80])
                reply = local_text
            else:
                _stat_inc("brain_turn")
                filler_gate.set()  # confirmed brain: filler may speak
                reply = await wait_for_brain_reply(
                    state["say_queue"], turn_id, filler_for_seq, timers,
                    filler_task=filler_task, filler_stop=filler_stop,
                    seq=seq, is_active=is_active,
                    interrupt_check=barge_poll if BARGE_IN else None)
            if not state["in_call"] or state["active_seq"] != seq:
                break
            log("BRAIN_WAIT_S",
                round(time.monotonic() - timers.get("brain_sent",
                                                   time.monotonic()), 2),
                "reply=", reply is not None,
                "local=", local_text is not None)
            if reply is None and state["barge_pending"]:
                log("BARGE during brain wait; listening to new utterance")
                reply = ""
            elif reply is None:
                _stat_inc("brain_timeout")
                if brain_timeout_spoken:
                    # Honest line once per call; later timeouts are
                    # silence + keep listening, no apology loop.
                    log("BRAIN_TIMEOUT again, silence (already told once)")
                    reply = ""
                else:
                    log("BRAIN_TIMEOUT, honest fallback once")
                    reply = BRAIN_TIMEOUT_REPLY
                    brain_timeout_spoken = True
            elif local_text is None:
                log("BRAIN_REPLY:", reply[:80])
            _audio_payload = timers.get("reply_audio") \
                if local_text is None else None
            if flow_audio_payloads and local_text is not None:
                # Updates carried their own exact Muse audio in the
                # trigger: play payloads, not sentence-cache text.
                timers.setdefault("tts_first_audio", time.monotonic())
                for _fp in flow_audio_payloads:
                    if not state["in_call"] or state["active_seq"] != seq:
                        break
                    await speak_muse_payload(_fp, seq=seq)
            elif _audio_payload:
                timers.setdefault("tts_first_audio", time.monotonic())
                await speak_muse_payload(_audio_payload, seq=seq)
            else:
                await speak(reply, "reply", timers, seq=seq)
            if local_text is None and reply not in ("", BRAIN_TIMEOUT_REPLY) \
                    and not state["barge_pending"]:
                for _part, _part_payload in await drain_say_audio_parts(
                        state["say_queue"], turn_id,
                        bool(timers.get("reply_final", True)),
                        interrupt_check=barge_poll if BARGE_IN else None):
                    if not state["in_call"] or state["active_seq"] != seq:
                        break
                    if _part_payload:
                        await speak_muse_payload(_part_payload, seq=seq)
                    else:
                        await speak(_part, "reply", timers, seq=seq)
                    reply = reply + " " + _part
            if flow_obj is not None and local_text is None and \
                    reply not in ("", BRAIN_TIMEOUT_REPLY) and \
                    not state["barge_pending"]:
                # Brain answered a real question: flow resumes locally
                # in the same turn (busy ask / anything else / when).
                _resume = flow_obj.resume_after_brain()
                if _resume:
                    await speak(_resume, "reply", timers, seq=seq)
                    reply = reply + " " + _resume
            if reply:
                state["last_reply_text"] = reply
                # Echo guard vs the WHOLE reply (speak_audio leaves
                # last_spoken as only the final sentence; speakerphone
                # echo captures the whole line, as with the greeting).
                state["last_spoken"] = reply
            timers["reply_spoken_end"] = time.monotonic()
            base = timers.get("speech_end", timers["turn_start"])
            # Timing for EVERY completed turn, including stop/bye
            # (previously break skipped it, hiding those turns).
            log("TURN_TIMING", json.dumps(
                {k: round(v - base, 3) for k, v in timers.items()
                 if isinstance(v, float)}))
            if action == "end_converse":
                log("LOCAL_ACTION end_converse:", repr(text))
                if state["last_outcome"] == "in_call":
                    state["last_outcome"] = "bye_end"
                state["local_hangup_reason"] = \
                    state["last_outcome"]
                break
        # Only claim converse_done if nothing terminal (hangup,
        # streak, bye) already named this call's outcome.
        if state["last_outcome"] == "in_call":
            state["last_outcome"] = "converse_done"

    def start_converse(data=None):
        if not call_answer_admissible(state):
            log("ANSWERED ignored outside dialing, state",
                state["call_state"])
            return
        # Field names only: raw data may carry sipFrom/header values.
        log("ANSWERED data_keys:", event_data_keys(data))
        state["answered_ts"] = time.monotonic()  # greeting gate clock
        state["media_event_ts"] = None
        state["media_event_count"] = 0
        state["media_event_last"] = ""
        state["out_frames"] = 0
        state["out_bytes"] = 0
        state["out_audio_s"] = 0.0
        buf.clear()  # no audio carried over from a previous call
        state["barge_audio"] = None
        state["barge_pending"] = False
        state["barge_detector"] = None
        state["ringing"] = False
        state["local_hangup_reason"] = ""
        # Sentinel: converse may only claim converse_done while this
        # is untouched; a hangup/streak outcome must survive it.
        state["last_outcome"] = "in_call"
        touch_activity()
        set_call_state("in_call")
        state["call_seq"] += 1
        state["active_seq"] = state["call_seq"]
        state["converse_task"] = asyncio.create_task(
            converse(state["opening"] or "Yo, RingBrain here.",
                     state["call_seq"]))

    @connection.event_handler("incoming")
    async def _incoming(conn, data):
        identity = inbound_identity_diagnostics(data)
        log("INCOMING identity headers=", identity["header_names"],
            "identity_present=", identity["identity_present"],
            "pai_present=", identity["pai_present"],
            "pai_matches=", identity["pai_matches"])
        _admit, _pin_req, _reason = inbound_admission(
            data, TRUSTED_SIP_PAI, load_inbound_pin_hash(),
            state.get("pin_lockout_until", 0.0), time.time())
        if not _admit:
            log("INCOMING rejected:", _reason)
            await conn.reject(603)
        elif not call_admission_open(state):
            log("INCOMING rejected: busy, state", state["call_state"])
            await conn.reject(603)
        elif not (state["whisper_ready"] and state["tts_ready"]
                     and (state["kokoro_ok"] or MUSE_VOICE_ONLY)):
            log("INCOMING rejected: models not ready",
                state["prewarm_error"])
            await conn.reject(603)
        else:
            state["opening"] = "Yo, RingBrain here. Say something."
            state["opening_parts"] = None
            state["flow_obj"] = None
            state["flow_update_audio"] = []
            state["call_direction"] = "inbound"
            state["pin_required"] = _pin_req
            state["pin_dtmf"] = ""
            log("INCOMING admitted reason=", _reason,
                "pin_required=", _pin_req)
            state["ringing"] = False
            state["local_hangup_reason"] = ""
            set_call_state("dialing")
            try:
                await conn.answer()
            except Exception as e:
                log("INCOMING answer error", e)
                set_call_state("idle")

    @transport.event_handler("on_dialin_ready")
    async def _ready(_t, aor):
        log("REGISTERED:", aor)
        state["registered"] = True
        registered_event.set()
        state["registered_ts"] = time.time()
        state["registration_unverified"] = False
        state["registration_unverified_since"] = None
        write_status()

    @transport.event_handler("on_dialout_answered")
    async def _ans(_t, data):
        log("ANSWERED outbound")
        start_converse(data)

    @transport.event_handler("on_dialin_connected")
    async def _in_connected(_t, data):
        log("ANSWERED inbound")
        start_converse(data)

    def _media_event(kind, detail=""):
        state["media_event_ts"] = time.monotonic()
        state["media_event_count"] += 1
        state["media_event_last"] = f"{kind}:{detail}"
        log("MEDIA_EVENT", kind, str(detail)[:120],
            "count=", state["media_event_count"],
            "since_answered_s=",
            round(time.monotonic() - (state["answered_ts"]
                                      or time.monotonic()), 2))

    @connection.event_handler("renegotiated")
    async def _renegotiated(_c, data):
        # Payload carries sdp="offer"/"answer" only, no SDP body/codec/
        # suite; those stay in native info logs (stream/srtp lines).
        _media_event("renegotiated",
                     data.get("sdp", "") if isinstance(data, dict) else data)

    @connection.event_handler("media_restarted")
    async def _media_restarted(_c, kind):
        _media_event("media_restarted", kind)

    @connection.event_handler("audio_warning")
    async def _audio_warning(_c, warning, direction, session_id):
        log("AUDIO_WARNING", direction, str(warning)[:200])

    @transport.event_handler("on_call_quality_stats")
    async def _quality(_t, stats):
        # CallStats dataclass: tx/rx packets+bytes, loss, jitter, rtt.
        try:
            log("CALL_STATS", json.dumps(
                {k: getattr(stats, k) for k in (
                    "duration_s", "tx_packets", "tx_bytes", "tx_errors",
                    "rx_packets", "rx_bytes", "rx_errors", "tx_lost",
                    "rx_lost", "rtt_ms") if hasattr(stats, k)}))
        except Exception:
            log("CALL_STATS", str(stats)[:300])

    def _ended(label, data):
        # Field names only in the log (raw data may carry sipFrom/
        # header values); classify_call_end below still gets the
        # original data, so the outcome is classified exactly as
        # before and lands in the CALL_OUTCOME line.
        log(label, "data_keys:", event_data_keys(data),
            "media_events=", state["media_event_count"],
            "out_frames=", state["out_frames"],
            "out_bytes=", state["out_bytes"],
            "out_audio_s=", round(state["out_audio_s"], 2),
            "state=", state["call_state"],
            "ringing=", state.get("ringing"))
        if state["call_state"] == "idle" \
                and state["active_seq"] is None:
            # Duplicate/stale stopped+error pair (decline often
            # fires both): the first terminal outcome stands, and
            # a late event must not clear a newer call's state.
            log("ENDED duplicate/stale ignored, outcome kept:",
                state["last_outcome"])
            return
        outcome = classify_call_end(
            label, data, state["call_state"],
            ringing=bool(state.get("ringing")),
            local_reason=state.get("local_hangup_reason") or "")
        buf.clear()
        state["barge_audio"] = None
        state["barge_pending"] = False
        state["barge_detector"] = None
        state["active_seq"] = None
        state["ringing"] = False
        state["flow_obj"] = None
        state["flow_update_audio"] = []
        state["opening_parts"] = None
        set_call_state("idle")
        state["last_outcome"] = outcome
        log("CALL_OUTCOME", outcome)
        write_status()

    async def _ringing(_t, data):
        # Phone is actually ringing (push reached it): distinguishes
        # no-answer/decline from never-rang (locked/offline/no push)
        # in the terminal outcome. Registered defensively below:
        # an unknown event name must not kill daemon startup.
        state["ringing"] = True
        state["ringing_ts"] = time.monotonic()
        log("RINGING outbound data_keys:", event_data_keys(data))
        write_status()

    try:
        transport.event_handler("on_dialout_connected")(_ringing)
    except Exception as e:
        log("RINGING_HANDLER unavailable", repr(e))

    async def _dtmf(_t, data):
        # Keypad digits only buffered during PIN gate; never logged.
        if not state.get("pin_required"):
            return
        digit = ""
        if isinstance(data, dict):
            digit = str(data.get("digit") or data.get("dtmf")
                        or data.get("key") or "")
        else:
            digit = str(getattr(data, "digit", "") or data or "")
        digit = digit.strip()[:1]
        if digit and digit in "0123456789#*":
            state["pin_dtmf"] = (state.get("pin_dtmf", "")
                                  + digit)[:13]

    try:
        transport.event_handler("on_dtmf_event")(_dtmf)
    except Exception as e:
        log("DTMF_HANDLER unavailable", repr(e))

    @transport.event_handler("on_dialout_stopped")
    async def _stop(_t, data):
        _ended("CALL_STOPPED", data)

    @transport.event_handler("on_dialin_stopped")
    async def _in_stop(_t, data):
        _ended("INBOUND_STOPPED", data)

    @transport.event_handler("on_dialout_error")
    async def _err(_t, data):
        _ended("CALL_ERROR", data)

    def write_status():
        try:
            atomic_write_json(HERE / "daemon_status.json", {
                "registered": state["registered"],
                "registered_ts": state["registered_ts"],
                "in_call": state["in_call"],
                "call_state": state["call_state"],
                "call_direction": state.get("call_direction"),
                "ringing": bool(state.get("ringing")),
                "last_outcome": state["last_outcome"],
                "prewarm_attempt_done": prewarm_done.is_set(),
                "whisper_ready": state["whisper_ready"],
                "tts_ready": state["tts_ready"],
                "kokoro_ok": state["kokoro_ok"],
                "prewarm_error": state["prewarm_error"],
                "precache_cached": state["precache_cached"],
                "precache_errors": state["precache_errors"],
                "muse_voice": {"enabled": MUSE_VOICE,
                               "only": MUSE_VOICE_ONLY,
                               "precache_expected":
                                   len(muse_precache_texts()),
                               "precache_missing":
                                   len(muse_precache_missing()),
                               **muse_cache_stats()},
                "stats": stats_snapshot(),
                "started_ts": state["started_ts"],
                "uptime_s": max(0.0, time.time() - state["started_ts"]),
                "wake_count": state["wake_count"],
                "last_wake_gap_s": state["last_wake_gap_s"],
                "registration_unverified":
                    state["registration_unverified"],
                "registration_unverified_since":
                    state["registration_unverified_since"],
                "features": {"barge_in": BARGE_IN,
                             "adaptive_endpoint": ADAPTIVE_ENDPOINT,
                             "speculative_stt": state.get("speculative_stt", SPECULATIVE_STT),
                             "stt": state.get("stt_info", {}),
                             "caffeinate": CAFFEINATE},
                **health_snapshot(
                    state["registered"], state["registered_ts"],
                    bool(state["whisper_ready"] and state["tts_ready"]
                         and (state["kokoro_ok"] or MUSE_VOICE_ONLY)),
                    state["call_state"],
                    state["registration_unverified"], time.time()),
                "ts": time.time()})
            # Legacy plain-text status kept for existing checks.
            (HERE / "daemon_status.txt").write_text(
                f"{'registered' if state['registered'] else 'unregistered'} "
                f"sip:assistant_example@sip.linphone.org {time.time()}")
        except Exception as e:
            log("STATUS_ERROR", e)

    async def heartbeat():
        prev_wall, prev_mono = time.time(), time.monotonic()
        while True:
            await asyncio.sleep(HEARTBEAT_SECS)
            wall, mono = time.time(), time.monotonic()
            gap = wake_gap_secs(prev_wall, prev_mono, wall, mono)
            prev_wall, prev_mono = wall, mono
            if gap > WAKE_GAP_SECS:
                # Slept (or clock jumped): SIP registration may have
                # expired while asleep. Mark unverified until
                # on_dialin_ready; do not block triggers on it.
                state["wake_count"] += 1
                state["last_wake_gap_s"] = round(gap, 1)
                if state["registered"] \
                        and not state["registration_unverified"]:
                    state["registration_unverified"] = True
                    state["registration_unverified_since"] = time.time()
                log("WAKE_DETECTED gap_s=", round(gap, 1),
                    "registration_unverified=",
                    state["registration_unverified"])
            # Ring/no-answer bound: dialing that never answers must
            # not ring a locked phone for 90 s or block triggers
            # forever. Outcome names what we know: ringing seen =
            # no_answer, never rang = phone unreachable/locked/no
            # push. Hangup attempted so the SIP leg actually ends;
            # a late stopped event then hits the duplicate guard.
            if (state["call_state"] == "dialing"
                    and time.monotonic() - state["state_since"]
                    > RING_TIMEOUT_SECS):
                _inbound = state.get("call_direction") == "inbound"
                _outcome = ("inbound_answer_timeout" if _inbound
                            else "no_answer_ring_timeout"
                            if state.get("ringing")
                            else "never_rang_timeout")
                log("RING_TIMEOUT releasing dialing state",
                    _outcome, "ringing=", state.get("ringing"))
                state["active_seq"] = None
                state["ringing"] = False
                begin_call_teardown(state, _outcome, set_call_state)
                state["last_outcome"] = _outcome
                write_status()
                await try_hangup(_outcome)
            # In-call watchdog: converse finally{} releases on error,
            # but a wedged await (SIP queue, stuck thread hand-off)
            # would hold in_call forever and block every future call.
            # Activity is touched on listen/speak/turn boundaries;
            # every legitimate wait is bounded well under this.
            _ct = state.get("converse_task")
            if state["call_state"] == "in_call" and (
                    (_ct is not None and _ct.done())
                    or time.monotonic() - state["last_activity_mono"]
                    > INCALL_WATCHDOG_SECS):
                log("INCALL_WATCHDOG releasing wedged call state",
                    "task_done=", bool(_ct is not None and _ct.done()))
                state["active_seq"] = None
                state["barge_audio"] = None
                state["barge_pending"] = False
                begin_call_teardown(state, "incall_watchdog", set_call_state)
                state["last_outcome"] = "incall_watchdog"
                await try_hangup("incall_watchdog")
            if expire_closing_call(
                    state, time.monotonic(), CLOSING_TIMEOUT_SECS,
                    set_call_state):
                log("CLOSING_TIMEOUT force-idle after",
                    CLOSING_TIMEOUT_SECS, "seconds; outcome preserved:",
                    state["last_outcome"])
            write_status()

    async def trigger_watcher():
        trig = HERE / "trigger.json"
        seen_stamp = None  # (mtime_ns, size): parse only when changed
        partial = PartialWriteGate()
        # Restart safety: a fresh trigger written during restart
        # must still dial (22:00), a processed one must not redial.
        # Persisted last id + expiry bound both directions.
        try:
            state["last_trigger"] = (HERE / "last_trigger_id.txt") \
                .read_text().strip() or None
        except Exception:
            pass
        try:
            if trig.exists():
                _data = json.loads(trig.read_text())
                if _data.get("id") == state["last_trigger"] or \
                        trigger_expired(_data, time.time()):
                    seen_stamp = (trig.stat().st_mtime_ns,
                                  trig.stat().st_size)
        except Exception:
            pass
        while True:
            await asyncio.sleep(TRIGGER_POLL_SECS)
            try:
                if not trig.exists():
                    continue
                stamp = (trig.stat().st_mtime_ns, trig.stat().st_size)
                if stamp == seen_stamp:
                    continue
                if partial.blocked(stamp):
                    continue  # partial write: fast retry, slow log
                try:
                    data = json.loads(trig.read_text())
                except Exception as e:
                    # Do not mark seen: a non-atomic writer may still
                    # be mid-write; retry this stamp in 0.1 s.
                    if partial.record_failure(stamp):
                        log("TRIGGER parse error (will retry):", e)
                    continue
                seen_stamp = stamp
                tid = data.get("id")
                if not tid or tid == state["last_trigger"]:
                    continue

                def _consume_trigger():
                    # Persist ONLY once the trigger is terminal
                    # (dialling/expired/ignored). Persisting before
                    # the registration gate ate a live trigger when
                    # SIP startup failed: blocked once, never retried
                    # after registration recovered (2026-12-28).
                    state["last_trigger"] = tid
                    try:
                        (HERE / "last_trigger_id.txt").write_text(
                            str(tid))
                    except Exception:
                        pass

                if trigger_expired(data, time.time()):
                    _consume_trigger()
                    log("TRIGGER expired, not dialling", tid,
                        "ts=", data.get("ts"))
                    state["last_outcome"] = "trigger_expired"
                    write_status(); continue
                if not call_admission_open(state):
                    _consume_trigger()
                    log("TRIGGER ignored, not idle:", state["call_state"], tid)
                    state["last_outcome"] = "trigger_ignored_not_idle"
                    write_status(); continue
                # Wait for models + registration until the trigger
                # itself expires: a restart/re-register inside the
                # expiry window must still dial (22:00), and an
                # unregistered daemon must expire it cleanly once,
                # not block-consume it.
                while not trigger_expired(data, time.time()):
                    if (prewarm_done.is_set() and state["registered"]):
                        break
                    await asyncio.sleep(0.5)
                if trigger_expired(data, time.time()):
                    _consume_trigger()
                    log("TRIGGER expired waiting for ready, "
                        "not dialling", tid,
                        "registered=", state["registered"])
                    state["last_outcome"] = "trigger_expired"
                    write_status(); continue
                if not (state["whisper_ready"] and state["tts_ready"]
                     and (state["kokoro_ok"] or MUSE_VOICE_ONLY)):
                    _consume_trigger()
                    log("TRIGGER blocked: models not ready",
                        state["prewarm_error"])
                    state["last_outcome"] = "trigger_blocked_prewarm"
                    write_status(); continue
                if not call_admission_open(state):
                    _consume_trigger()
                    log("TRIGGER aborted: state changed during gates:",
                        state["call_state"]); continue
                _consume_trigger()
                set_call_state("dialing")
                try:
                    _flow_cfg = parse_flow_trigger(data)
                    state["flow_obj"] = LocalFlow(
                        _flow_cfg["updates"], _flow_cfg["category"]) \
                        if _flow_cfg else None
                    state["flow_update_audio"] = []
                    if _flow_cfg:
                        for _utext, _umanifest in zip(
                                _flow_cfg["updates"],
                                _flow_cfg["update_audio"]):
                            _upayload = None
                            if isinstance(_umanifest, dict):
                                try:
                                    _upayload = await asyncio.to_thread(
                                        validate_say_audio_manifest,
                                        {**_umanifest, "kind": "precache",
                                         "text": _utext})
                                    muse_cache_put(_utext, _upayload["pcm"])
                                except Exception as e:
                                    log("FLOW_UPDATE_AUDIO_INVALID",
                                        repr(e))
                            state["flow_update_audio"].append(_upayload)
                        _missing = flow_missing_precache(
                            _flow_cfg["updates"],
                            state["flow_update_audio"])
                        log("FLOW_TRIGGER updates=",
                            len(_flow_cfg["updates"]),
                            "precache_missing=", len(_missing),
                            _missing[:3])
                    state["opening"] = shorten_opening(
                        _flow_cfg["greeting"] if _flow_cfg else
                        data.get("message") or "Yo, RingBrain here.")
                    # Pre-generate per sentence before dialling. Opening
                    # is capped (shorten_opening) so pregen parts match
                    # exactly what converse() will speak.
                    parts = []
                    _opening_audio = data.get("opening_audio")
                    if isinstance(_opening_audio, dict):
                        try:
                            _payload = await asyncio.to_thread(
                                validate_say_audio_manifest,
                                {**_opening_audio, "kind": "greeting",
                                 "text": state["opening"]})
                            parts = [(state["opening"], _payload["pcm"])]
                            write_say_audio_ack(_payload, "queued",
                                                "greeting")
                            cleanup_say_audio_file(_payload)
                            log("OPENING_MUSE_VOICE", _payload["id"],
                                _payload["duration_s"], "s")
                        except Exception as e:
                            log("OPENING_MUSE_VOICE_FALLBACK", repr(e))
                            write_say_audio_ack(
                                {"id": _opening_audio.get("id"),
                                 "kind": "greeting"},
                                "fallback", str(e))
                            parts = []
                    if not parts:
                        _cached = muse_cache_get(state["opening"])
                        if _cached:
                            parts = [(state["opening"], _cached)]
                    if not parts and MUSE_VOICE_ONLY:
                        for sentence in split_for_speech(state["opening"]):
                            audio = muse_cache_get(sentence)
                            if audio is None:
                                closest = muse_closest_text(sentence)
                                if closest:
                                    sentence = closest
                                    audio = muse_cache_get(closest)
                            if audio is not None:
                                parts.append((sentence, audio))
                            else:
                                log("MUSE_OPENING_SILENCE missing exact:",
                                    repr(sentence[:80]))
                    if not parts and not MUSE_VOICE_ONLY:
                        for sentence in split_for_speech(state["opening"]):
                            audio = await with_timeout(
                                asyncio.to_thread(tts_pcm16, sentence,
                                                  "opening"), 60, "tts")
                            parts.append((sentence, audio))
                    state["opening_parts"] = parts
                    log("OPENING_PREGEN parts=", len(parts),
                        "audio_s=", [round(len(a) / 2 / SR, 2)
                                      for _, a in parts])
                    state["state_since"] = time.monotonic()
                    state["call_direction"] = "outbound"
                    state["ringing"] = False
                    state["ringing_ts"] = None
                    state["local_hangup_reason"] = ""
                    log("TRIGGER calling User", tid)
                    sid, err = await transport.start_dialout(
                        {"sipUri": USER_URI})
                    log("DIALOUT", sid, err)
                    if err:
                        state["last_outcome"] = f"dialout_error:{err}"
                        set_call_state("idle")
                        write_status()
                except Exception as e:
                    log("TRIGGER dial error", e)
                    if state["call_state"] == "dialing":
                        set_call_state("idle")
            except Exception as e:
                log("TRIGGER_ERROR", e)

    async def text_trigger_watcher():
        """One parent-authorized Linphone text per text_trigger.json
        {id, text, ts, expires_at}. User-only target enforced in
        parse_text_trigger; dedupe by id; expiry + length cap +
        rate cap; ack in text_ack.json (+ history) with outcome and
        SIP code only, never the message content. Sending runs off
        loop (blocking TLS) and never blocks a call."""
        trig = HERE / "text_trigger.json"
        seen_stamp = None
        partial = PartialWriteGate()
        try:  # ignore a trigger left over from before this start
            if trig.exists():
                seen_stamp = (trig.stat().st_mtime_ns, trig.stat().st_size)
                state["last_text_id"] = json.loads(
                    trig.read_text()).get("id")
        except Exception:
            pass
        while True:
            await asyncio.sleep(0.5)
            try:
                if not trig.exists():
                    continue
                stamp = (trig.stat().st_mtime_ns, trig.stat().st_size)
                if stamp == seen_stamp:
                    continue
                if partial.blocked(stamp):
                    continue
                try:
                    data = json.loads(trig.read_text())
                except Exception as e:
                    if partial.record_failure(stamp):
                        log("TEXT_TRIGGER parse error (will retry):", e)
                    continue
                seen_stamp = stamp
                tid = data.get("id") if isinstance(data, dict) else None
                if tid and tid == state["last_text_id"]:
                    continue  # dedupe: same id never sends twice
                trigger, reason = parse_text_trigger(data, time.time())
                if trigger is None:
                    ack = {"id": tid, "outcome": f"rejected_{reason}",
                           "sip_code": None, "ts": time.time()}
                    log("TEXT_TRIGGER rejected", tid, reason)
                elif (time.time() - state["last_text_ts"]
                        < TEXT_MIN_INTERVAL_SECS):
                    ack = {"id": tid, "outcome": "rejected_too_fast",
                           "sip_code": None, "ts": time.time()}
                    log("TEXT_TRIGGER rejected too_fast", tid)
                else:
                    state["last_text_id"] = tid
                    state["last_text_ts"] = time.time()
                    result = await asyncio.to_thread(
                        send_sip_text, trigger["text"], password)
                    ack = {"id": tid, "outcome": result["outcome"],
                           "sip_code": result["sip_code"],
                           "chars": len(trigger["text"]),
                           "ts": time.time()}
                    log("TEXT_SENT", tid, result["outcome"],
                        result["sip_code"])
                if tid:
                    state["last_text_id"] = tid
                atomic_write_json(HERE / "text_ack.json", ack)
                with open(HERE / "text_ack_history.jsonl", "a") as fh:
                    fh.write(json.dumps(ack) + "\n")
            except Exception as e:
                log("TEXT_TRIGGER_ERROR", repr(e))

    async def say_watcher():
        say = HERE / "say.json"
        seen_stamp = None  # (mtime_ns, size): parse only when changed
        partial = PartialWriteGate()
        try:  # ignore a reply left over from before this start
            if say.exists():
                seen_stamp = (say.stat().st_mtime_ns, say.stat().st_size)
                state["last_say"] = json.loads(say.read_text()).get("id")
        except Exception:
            pass
        while True:
            await asyncio.sleep(SAY_POLL_SECS)
            try:
                if not say.exists():
                    continue
                stamp = (say.stat().st_mtime_ns, say.stat().st_size)
                if stamp == seen_stamp:
                    continue
                if partial.blocked(stamp):
                    continue  # partial write: fast retry, slow log
                try:
                    data = json.loads(say.read_text())
                except Exception as e:
                    # Previously the stamp was marked seen BEFORE the
                    # parse, so a mid-write snapshot could permanently
                    # swallow the completed reply.
                    if partial.record_failure(stamp):
                        log("SAY parse error (will retry):", e)
                    continue
                seen_stamp = stamp
                sid = data.get("id")
                if not sid or sid == state["last_say"]:
                    continue
                state["last_say"] = sid
                _parts = data.get("parts")
                if isinstance(_parts, list) and _parts:
                    for _i, _t in enumerate(_parts):
                        if isinstance(_t, str) and _t.strip():
                            enqueue_say(state["say_queue"],
                                        data.get("turn_id"), _t,
                                        part_index=_i,
                                        final=(_i == len(_parts) - 1))
                    log("SAY_QUEUED parts", sid, len(_parts))
                elif (data.get("text") or "").strip():
                    if enqueue_say(state["say_queue"],
                                   data.get("turn_id"), data["text"],
                                   part_index=int(data.get("part_index", 0)
                                                  or 0),
                                   final=bool(data.get("final", True))):
                        log("SAY_QUEUED", sid)
            except Exception as e:
                log("SAY_ERROR", e)


    async def say_audio_watcher():
        """Muse-voice manifests: audio copied first, say_audio.json
        second. Validate+decode off-loop; precache warms cache, say
        queues FIFO, invalid falls back to text TTS when text+turn
        present. say_audio_stop.json interrupts chunked playback."""
        manifest = HERE / "say_audio.json"
        stop_file = HERE / "say_audio_stop.json"
        seen, stop_seen = None, None
        partial = PartialWriteGate()
        try:
            (HERE / "audio_inbox").mkdir(exist_ok=True)
            if manifest.exists():
                seen = (manifest.stat().st_mtime_ns, manifest.stat().st_size)
                state["last_say_audio"] = json.loads(
                    manifest.read_text()).get("id")
        except Exception:
            pass
        while True:
            await asyncio.sleep(SAY_POLL_SECS)
            try:
                if stop_file.exists():
                    stamp = (stop_file.stat().st_mtime_ns,
                             stop_file.stat().st_size)
                    if stamp != stop_seen:
                        stop_seen = stamp
                        data = json.loads(stop_file.read_text())
                        state["muse_stop_id"] = str(
                            data.get("stop_id") or data.get("id")
                            or "all")
                        log("SAY_AUDIO_STOP", state["muse_stop_id"])
                if not manifest.exists():
                    continue
                stamp = (manifest.stat().st_mtime_ns, manifest.stat().st_size)
                if stamp == seen:
                    continue
                if partial.blocked(stamp):
                    continue
                try:
                    data = json.loads(manifest.read_text())
                except Exception as e:
                    if partial.record_failure(stamp):
                        log("SAY_AUDIO parse error (will retry):", e)
                    continue
                seen = stamp
                mid = data.get("id")
                if not mid or mid == state["last_say_audio"]:
                    continue
                state["last_say_audio"] = mid
                state["muse_stop_id"] = None
                for data in parse_say_audio_batch(data):
                    try:
                        payload = await asyncio.to_thread(
                            validate_say_audio_manifest, data)
                    except Exception as e:
                        reason = str(e)
                        text = str(data.get("text") or "").strip()
                        if MUSE_VOICE_ONLY:
                            # No text-TTS fallback voice. Parent polls ack,
                            # re-renders Muse audio within 25 s window.
                            write_say_audio_ack(
                                data, "rejected",
                                f"muse_only_no_text_fallback:{reason}")
                            log("SAY_AUDIO_REJECTED muse-only", mid, reason)
                        elif data.get("kind", "say") == "say" and text \
                                and data.get("turn_id"):
                            enqueue_say(
                                state["say_queue"], data.get("turn_id"), text,
                                part_index=int(data.get("part_index", 0) or 0),
                                final=bool(data.get("final", True)))
                            write_say_audio_ack(data, "fallback", reason)
                            log("SAY_AUDIO_FALLBACK text TTS", mid, reason)
                        else:
                            write_say_audio_ack(data, "rejected", reason)
                            log("SAY_AUDIO_REJECTED", mid, reason)
                        continue
                    if payload["kind"] == "precache":
                        muse_cache_put(payload["text"], payload["pcm"])
                        if payload["text"] in FILLERS:
                            # Natural Muse speed; never time-compress.
                            state["filler_audio"][payload["text"]] = payload["pcm"]
                        rotate_audio_inbox(min_interval_secs=60.0)
                        write_say_audio_ack(payload, "precached")
                    elif payload["kind"] == "greeting":
                        muse_cache_put(payload["text"], payload["pcm"])
                        write_say_audio_ack(payload, "precached", "greeting")
                        cleanup_say_audio_file(payload)
                    elif enqueue_say_audio(state["say_queue"], payload):
                        write_say_audio_ack(payload, "queued")
                    else:
                        write_say_audio_ack(payload, "rejected", "duplicate")
                        cleanup_say_audio_file(payload)
            except Exception as e:
                log("SAY_AUDIO_ERROR", e)

    _caff = caffeinate_command(os.getpid(), __import__("sys").platform,
                               CAFFEINATE)
    if _caff:
        try:
            subprocess.Popen(_caff, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            log("CAFFEINATE idle-sleep assertion held while daemon alive")
        except Exception as e:
            log("CAFFEINATE_ERROR", e)
    async def prewarm_after_sip():
        # SIP thread first, heavy models second (see constants).
        # Bounded: slow network registration must not delay models
        # forever; by then the SIP thread itself is long started.
        try:
            await asyncio.wait_for(registered_event.wait(),
                                   SIP_PREWARM_WAIT_SECS)
            log("SIP registered, starting prewarm")
        except asyncio.TimeoutError:
            log("SIP not registered within",
                SIP_PREWARM_WAIT_SECS, "s; starting prewarm anyway")
        await prewarm()

    async def callback_scheduler():
        """Ring at exact call_at: wake operator 45 s early, write
        trigger.json at call_at (trigger_watcher dials). Fires
        within the X+3 grace even after daemon restart; drops
        stale schedules instead of ringing late."""
        while True:
            await asyncio.sleep(1)
            try:
                path = HERE / CALLBACK_SCHEDULE_FILE
                if not path.exists():
                    continue
                sched = json.loads(path.read_text())
                action = callback_due_action(sched, time.time())
                if action == "wake":
                    sched["wake_sent"] = True
                    atomic_write_json(path, sched)
                    notify_wake_async("callback_due_soon", {
                        "call_at": sched["call_at"],
                        "dedupe_key": sched["dedupe_key"]})
                    log("CALLBACK_WAKE", sched["call_at"])
                elif action == "fire":
                    if not call_admission_open(state):
                        continue  # in a call: retry within grace
                    sched["fired"] = True
                    atomic_write_json(path, sched)
                    atomic_write_json(HERE / "trigger.json", {
                        "id": sched["dedupe_key"],
                        "flow": True, "category": "callback",
                        "message": "Yo, RingBrain here.",
                        "updates": sched.get("updates") or
                        ["RingBrain here."],
                        "ts": time.time(),
                        "expires_at": time.time() + 180})
                    log("CALLBACK_FIRE", sched["call_at"])
                elif action == "drop":
                    path.unlink(missing_ok=True)
                    log("CALLBACK_DROPPED_STALE",
                        sched.get("call_at"))
                    state["last_outcome"] = "callback_dropped_stale"
                    write_status()
            except Exception as e:
                log("CALLBACK_SCHEDULER_ERROR", e)

    asyncio.create_task(callback_scheduler())
    asyncio.create_task(trigger_watcher())
    asyncio.create_task(text_trigger_watcher())
    asyncio.create_task(say_watcher())
    asyncio.create_task(say_audio_watcher())
    asyncio.create_task(heartbeat())

    runner = PipelineRunner(handle_sigint=False)
    run_task = asyncio.ensure_future(runner.run(task))
    # Prewarm only once the pipeline/SIP thread is starting, gated
    # on registration above. Previously prewarm raced runner.run.
    asyncio.create_task(prewarm_after_sip())

    async def registration_watchdog():
        # Never-registered = SIP thread died at startup (runtime is
        # poisoned in-process) or network down. Exit nonzero so
        # launchd (KeepAlive SuccessfulExit=false, throttle 30 s)
        # restarts a fresh process, at most twice/hour; after that
        # stay down + alert instead of restart-looping.
        await asyncio.sleep(SIP_REGISTRATION_TIMEOUT_SECS)
        if state["registered"] or state["call_state"] != "idle":
            return
        _attempts = []
        try:
            _attempts = json.loads(
                (HERE / "sip_restart_attempts.json").read_text())
        except Exception:
            pass
        _restart, _pruned = sip_restart_decision(
            _attempts, time.time())
        log("SIP_REGISTRATION_TIMEOUT after",
            SIP_REGISTRATION_TIMEOUT_SECS, "s restart=", _restart)
        if not _restart:
            state["last_outcome"] = "sip_registration_failed"
            try:
                atomic_write_json(HERE / "watchdog_alert.json", {
                    "ts": time.time(),
                    "reason": "sip_registration_failed",
                    "note": "daemon never registered; parent must "
                            "tell User, check network/Linphone"})
            except Exception:
                pass
            write_status()
            return
        try:
            atomic_write_json(HERE / "sip_restart_attempts.json",
                              _pruned)
        except Exception:
            pass
        state["sip_restart_exit"] = True
        state["last_outcome"] = "sip_registration_timeout_restart"
        write_status()
        run_task.cancel()

    asyncio.create_task(registration_watchdog())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, run_task.cancel)
    try:
        await run_task
    except asyncio.CancelledError:
        if state.get("sip_restart_exit"):
            log("SHUTDOWN sip restart exit (launchd will restart)")
            raise SystemExit(75)
        log("SHUTDOWN signal received, exiting cleanly")
        state["last_outcome"] = "shutdown"
        write_status()
    finally:
        try:
            (HERE / "daemon.lock").unlink()
        except Exception:
            pass


if __name__ == "__main__":
    asyncio.run(main())
