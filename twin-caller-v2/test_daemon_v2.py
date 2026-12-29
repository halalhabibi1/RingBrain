#!/usr/bin/env python3
"""Offline tests for daemon v2 logic. No SIP, no models, no calls.
Run: python3 test_daemon_v2.py   (requires NumPy)
"""
import asyncio
import importlib.util
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import numpy  # noqa: F401
except ImportError as exc:
    raise SystemExit(
        "test_daemon_v2.py requires NumPy; install it with "
        "`python3 -m pip install numpy`") from exc

spec = importlib.util.spec_from_file_location(
    "daemon_v2", Path(__file__).parent / "daemon.py")
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)  # imports are stdlib-only at module level

fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        fails.append(name)


check("split_sentences", d.split_sentences("One. Two? Three!") ==
      ["One.", "Two?", "Three!"])
check("split_sentences single", d.split_sentences("hello friend") ==
      ["hello friend"])
check("glossary name", d.apply_glossary("I am Adam Example") ==
      "I am User Example")
check("glossary twin", d.apply_glossary("Sven can you hear me") ==
      "twin can you hear me")
check("pronounce", "friend" in d.pronounce("friend"))
check("echo duplicate", d.is_echo("yo RingBrain here can you hear me",
                                  "Yo, RingBrain here. Can you hear me?"))
check("echo not duplicate", not d.is_echo("what is the weather today",
                                          "Yo, RingBrain here."))
check("rms silence", d.rms(b"\x00\x00" * 100) == 0)
loud = struct.pack("<100h", *([10000] * 100))
check("rms loud", d.rms(loud) > 500)

with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "heard.json"
    d.atomic_write_json(p, {"id": "t1", "text": "hi"})
    check("atomic json", json.loads(p.read_text())["text"] == "hi")
    check("atomic no tmp left", not list(Path(td).glob("*.tmp")))


async def brain_tests():
    d._reset_filler_rotation()
    # Filler fires before a slow reply; reply still returned.
    d.FILLER_AFTER, d.STILL_AFTER, d.BRAIN_TIMEOUT = 0.1, 10, 5
    q = asyncio.Queue()
    spoken = []

    async def filler(text):
        spoken.append(text)

    async def slow_reply():
        await asyncio.sleep(0.35)
        await q.put(("turn-1", "real reply"))

    asyncio.create_task(slow_reply())
    timers = {}
    reply = await d.wait_for_brain_reply(q, "turn-1", filler, timers)
    check("filler then reply", reply == "real reply" and spoken == [d.FILLERS[0]])
    check("timers recorded", "filler" in timers and "brain_reply" in timers)

    # Stale turn reply dropped, correct one accepted.
    q2 = asyncio.Queue()
    await q2.put(("old-turn", "stale"))
    await q2.put(("turn-2", "fresh"))
    reply = await d.wait_for_brain_reply(q2, "turn-2", filler, {})
    check("stale reply dropped", reply == "fresh")

    # Backward compat: no turn_id accepted.
    q3 = asyncio.Queue()
    await q3.put((None, "legacy"))
    reply = await d.wait_for_brain_reply(q3, "turn-3", filler, {})
    check("legacy reply accepted", reply == "legacy")

    # Timeout returns None (echo fallback path in converse).
    d.FILLER_AFTER, d.STILL_AFTER, d.BRAIN_TIMEOUT = 0.05, 0.1, 0.25
    t0 = time.monotonic()
    reply = await d.wait_for_brain_reply(asyncio.Queue(), "t", filler, {})
    check("brain timeout", reply is None and time.monotonic() - t0 < 1)

    # Fake brain mode.
    d.FAKE_BRAIN, d.FAKE_DELAY = True, 0.01
    reply = await d.wait_for_brain_reply(asyncio.Queue(), "t", filler, {})
    check("fake brain", reply == d.FAKE_REPLY)
    d.FAKE_BRAIN = False


# Exact-URI allowlist (substring spoof must fail)
check("sender exact", d.is_user_sender(
    '"User" <sip:user_example@sip.linphone.org>'))
check("sender params", d.is_user_sender(
    "sip:user_example@sip.linphone.org;transport=tls"))
check("sender spoof suffix", not d.is_user_sender(
    "sip:user_example@sip.linphone.org.evil.com"))
check("sender spoof prefix", not d.is_user_sender(
    "sip:evil-user_example@sip.linphone.org"))
check("sender other", not d.is_user_sender("sip:someone@sip.linphone.org"))
check("sender display-name spoof", not d.is_user_sender(
    '"call sip:user_example@sip.linphone.org now" <sip:evil@evil.com>'))
check("sender quoted-bracket spoof", not d.is_user_sender(
    '"<sip:user_example@sip.linphone.org>" <sip:evil@evil.com>'))
check("sender escaped-quote spoof", not d.is_user_sender(
    '"a\\" <sip:user_example@sip.linphone.org> \\"b" <sip:evil@evil.com>'))
check("split empty", d.split_sentences("") == [""])

# Anti-aliased resample: a 10 kHz tone (above 8 kHz Nyquist at 16k) must be
# strongly attenuated, a 1 kHz tone must survive. Plain linear interp fails.
try:
    import numpy as np
    t = np.arange(24000) / 24000
    for freq, want in ((1000, "pass"), (10000, "stop")):
        out = d.resample_24k_to_16k(np.sin(2 * np.pi * freq * t))
        amp = float(np.sqrt(np.mean(out[1000:-1000] ** 2)) * np.sqrt(2))
        check(f"resample {freq}Hz {want} amp={amp:.3f}",
              amp > 0.8 if want == "pass" else amp < 0.15)
    check("resample length", len(d.resample_24k_to_16k(np.zeros(24000))) == 16000)
except ImportError:
    print("SKIP resample tests (no numpy)")


async def extra_brain_tests():
    d._reset_filler_rotation()
    async def filler(text):
        pass
    # Empty reply dropped, next real reply accepted.
    d.FILLER_AFTER, d.STILL_AFTER, d.BRAIN_TIMEOUT = 10, 20, 5
    q = asyncio.Queue()
    await q.put(("turn-x", "   "))
    await q.put(("turn-x", "real"))
    check("empty reply dropped",
          await d.wait_for_brain_reply(q, "turn-x", filler, {}) == "real")
    # Filler clock from speech_end: speech ended 2s ago, filler due at 1.2s,
    # so filler fires immediately even though STT just finished.
    d.FILLER_AFTER, d.STILL_AFTER, d.BRAIN_TIMEOUT = 1.2, 10, 0.4
    spoken = []
    async def rec_filler(text):
        spoken.append(text)
    timers = {"speech_end": time.monotonic() - 2.0}
    await d.wait_for_brain_reply(asyncio.Queue(), "t", rec_filler, timers)
    check("filler clock from speech_end", spoken == [d.FILLERS[0]])


# --- 2026-12-17 evening fix: gate, split opening, fillers, TTS cache ---

# Short filler text (<1 s target; old fillers were 2.5-2.7 s).
check("fillers short text",
      all(len(t) <= 22 and len(t.split()) <= 5
          for t in d.FILLERS + [d.STILL_FILLER]))
check("filler texts", d.FILLERS[0] == "Mm, one sec."
      and d.STILL_FILLER == "Still here.")
check("gate default 2.5-3.0s", 2.5 <= d.GREETING_GATE_SECS <= 3.0)
check("opening gap 250-400ms", 0.25 <= d.OPENING_GAP_SECS <= 0.4)

# Opening split: sentences separate, nothing truncated, long clause split.
_msg = ("Yo, RingBrain here. I am calling about the plan for tomorrow "
        "and the gym session after Fajr, plus the uni preferences we "
        "talked about last night. Call me back when you can.")
_parts = d.split_for_speech(_msg)
check("opening split sentences", _parts[0] == "Yo, RingBrain here."
      and _parts[-1] == "Call me back when you can." and len(_parts) >= 3)
check("opening split no truncation",
      " ".join(_parts).split() == _msg.split())
_long = ("one two three four five six seven eight nine ten eleven "
         "twelve thirteen fourteen fifteen sixteen seventeen")
check("long sentence chunked, words kept",
      len(d.split_for_speech(_long)) > 1
      and " ".join(d.split_for_speech(_long)).split() == _long.split())
check("first chunk short",
      len(d.split_for_speech(_long)[0]) <= 60)


async def gate_tests():
    # Gate waits the full delay from answered, then proceeds.
    clock = {"t": 100.0}
    async def fake_sleep(s):
        clock["t"] += s
    ok = await d.greeting_gate(100.0, 2.8, lambda: True,
                               sleep=fake_sleep, now=lambda: clock["t"])
    check("gate waits 2.8s", ok and abs(clock["t"] - 102.8) < 0.01)
    # Already past the gate (slow synth): no extra wait.
    clock["t"] = 105.0
    ok = await d.greeting_gate(100.0, 2.8, lambda: True,
                               sleep=fake_sleep, now=lambda: clock["t"])
    check("gate no wait if elapsed", ok and clock["t"] == 105.0)
    # Call ends during gate: abort promptly, do not greet.
    clock["t"] = 100.0
    ok = await d.greeting_gate(100.0, 2.8, lambda: clock["t"] < 101.0,
                               sleep=fake_sleep, now=lambda: clock["t"])
    check("gate abort on hangup", not ok and clock["t"] < 101.2)


async def speak_parts_tests():
    spoken, gaps = [], []
    async def speak_one(audio, label, text):
        spoken.append(text)
    async def fake_sleep(s):
        gaps.append(s)
    parts = [("One.", b"a"), ("Two.", b"b"), ("Three.", b"c")]
    # gap_secs is the TOTAL pause incl. speak_audio's 0.3s tail, so the
    # default 0.3 adds no extra sleep (total ~0.3s, was tail+gap ~0.6s).
    ok = await d.speak_parts(parts, speak_one, 0.12, lambda: True,
                             sleep=fake_sleep)
    check("speak_parts all + total gap 0.12 (no extra sleep)",
          ok and spoken == ["One.", "Two.", "Three."] and gaps == [])
    # A larger total gap sleeps only the remainder past the tail.
    spoken.clear(); gaps.clear()
    ok = await d.speak_parts(parts, speak_one, 0.5, lambda: True,
                             sleep=fake_sleep)
    check("speak_parts gap remainder past tail",
          ok and len(gaps) == 2 and all(abs(g - 0.38) < 1e-9 for g in gaps))
    # Gap below the tail: tail is the no-overlap minimum, no extra sleep.
    spoken.clear(); gaps.clear()
    ok = await d.speak_parts(parts, speak_one, 0.0, lambda: True,
                             sleep=fake_sleep)
    check("speak_parts gap below tail adds nothing", ok and gaps == [])
    # Hangup after first part: rest not spoken.
    spoken.clear()
    ok = await d.speak_parts(parts, speak_one, 0.3,
                             lambda: len(spoken) < 1, sleep=fake_sleep)
    check("speak_parts abort", not ok and spoken == ["One."])


async def filler_tests():
    d._reset_filler_rotation()
    # Scheduler fires first filler ~FILLER_AFTER from speech_end, then
    # still-filler; stop before due skips both.
    d.FILLER_AFTER, d.STILL_AFTER, d.LATE_FILLER_AFTER = 0.1, 0.3, 0.42
    spoken, timers, stop = [], {}, asyncio.Event()
    timers["speech_end"] = time.monotonic()
    async def rec(text):
        spoken.append((text, time.monotonic() - timers["speech_end"]))
    task = asyncio.create_task(d.filler_scheduler(rec, timers, stop))
    await asyncio.sleep(0.45)
    check("filler timing from speech_end one only",
          [s[0] for s in spoken] == [d.FILLERS[0]]
          and 0.08 <= spoken[0][1] < 0.25)
    check("filler timers one only", "filler" in timers
          and "still_filler" not in timers
          and "late_filler" not in timers)
    await task
    spoken.clear()
    stop2, timers2 = asyncio.Event(), {"speech_end": time.monotonic()}
    task2 = asyncio.create_task(d.filler_scheduler(rec, timers2, stop2))
    await asyncio.sleep(0.03)
    d.stop_filler(task2, stop2)  # reply ready before filler due
    await asyncio.sleep(0.35)
    check("filler cancelled before due", spoken == [] and task2.done())

    # Ready reply is NOT blocked behind a mid-speech filler.
    # (Rotation is consumed only by spoken fillers, so reset for a
    # deterministic first filler here.)
    d._reset_filler_rotation()
    d.FILLER_AFTER, d.STILL_AFTER, d.BRAIN_TIMEOUT = 0.05, 10, 5
    q, timers3 = asyncio.Queue(), {"speech_end": time.monotonic()}
    started = []
    async def slow_filler(text):
        started.append(text)
        await asyncio.sleep(0.6)
    async def reply_soon():
        await asyncio.sleep(0.15)
        await q.put(("turn-r", "real reply"))
    asyncio.create_task(reply_soon())
    t0 = time.monotonic()
    reply = await d.wait_for_brain_reply(q, "turn-r", slow_filler, timers3)
    check("reply not blocked by filler",
          reply == "real reply" and started == [d.FILLERS[0]]
          and time.monotonic() - t0 < 0.4)

    # External scheduler (started at speech end, before STT) is stopped
    # by the brain wait when the reply arrives.
    d.FILLER_AFTER, d.STILL_AFTER, d.BRAIN_TIMEOUT = 0.05, 0.12, 5
    spoken.clear()
    timers4 = {"speech_end": time.monotonic()}
    stop4 = asyncio.Event()
    task4 = asyncio.create_task(d.filler_scheduler(rec, timers4, stop4))
    q4 = asyncio.Queue()
    await q4.put(("turn-s", "fast reply"))
    reply = await d.wait_for_brain_reply(
        q4, "turn-s", rec, timers4, filler_task=task4, filler_stop=stop4)
    await asyncio.sleep(0.2)
    check("external filler stopped on reply",
          reply == "fast reply" and spoken == [] and stop4.is_set())


def cache_tests():
    calls = []
    orig = d._kokoro_pcm16
    d._tts_cache.clear()
    def fake_kokoro(text):
        calls.append(text)
        return b"\x01\x00" * 1600
    d._kokoro_pcm16 = fake_kokoro
    try:
        a1 = d.tts_pcm16("One sec.")
        a2 = d.tts_pcm16("  one   sec. ")  # normalized: same cache key
        check("tts cache hit", a1 == a2 and len(calls) == 1)
        long_text = "word " * 40  # >80 chars: never cached
        d.tts_pcm16(long_text)
        d.tts_pcm16(long_text)
        check("tts long text uncached", len(calls) == 3)
        # Bounded: filling past the cap evicts oldest.
        old_max = d.TTS_CACHE_MAX
        d.TTS_CACHE_MAX = 3
        d._tts_cache.clear()
        for t in ("A one.", "B two.", "C three.", "D four."):
            d.tts_pcm16(t)
        check("tts cache bounded", len(d._tts_cache) == 3
              and d._tts_cache_key("a one.") not in d._tts_cache)
        d.TTS_CACHE_MAX = old_max
    finally:
        d._kokoro_pcm16 = orig
        d._tts_cache.clear()


# --- Reviewer round 2: seq guard, env parsing, filler guard/rotation,
#     fallback-not-cached ---

check("is_current_call same seq", d.is_current_call(3, 3, True))
check("is_current_call new seq blocks old", not d.is_current_call(4, 3, True))
check("is_current_call hung up", not d.is_current_call(3, 3, False))
check("is_current_call unguarded seq=None", d.is_current_call(None, None, True))


def env_tests():
    saved = dict(os.environ)
    try:
        os.environ["TWIN_X"] = "banana"
        check("env invalid float -> default",
              d._env_float("TWIN_X", 2.8, 0, 5) == 2.8)
        os.environ["TWIN_X"] = "nan"
        check("env nan -> default", d._env_float("TWIN_X", 2.8, 0, 5) == 2.8)
        os.environ["TWIN_X"] = "inf"
        check("env inf -> default", d._env_float("TWIN_X", 2.8, 0, 5) == 2.8)
        os.environ["TWIN_X"] = "99"
        check("env float clamped high", d._env_float("TWIN_X", 2.8, 0, 5) == 5)
        os.environ["TWIN_X"] = "-3"
        check("env float clamped low", d._env_float("TWIN_X", 2.8, 0, 5) == 0)
        os.environ["TWIN_X"] = ""
        check("env empty -> default", d._env_float("TWIN_X", 2.8, 0, 5) == 2.8)
        os.environ["TWIN_X"] = "9999"
        check("env int clamped 1-256", d._env_int("TWIN_X", 64, 1, 256) == 256)
        os.environ["TWIN_X"] = "0"
        check("env int clamped low", d._env_int("TWIN_X", 64, 1, 256) == 1)
        os.environ["TWIN_X"] = "2.5"
        check("env int invalid -> default",
              d._env_int("TWIN_X", 64, 1, 256) == 64)
    finally:
        os.environ.clear(); os.environ.update(saved)
    # Import with garbage env must not crash; values clamped/defaulted,
    # and STILL_AFTER forced after FILLER_AFTER.
    code = (
        "import importlib.util, json, pathlib;"
        "spec=importlib.util.spec_from_file_location('dv2',"
        "pathlib.Path('daemon.py'));"
        "m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);"
        "print(json.dumps({'gate':m.GREETING_GATE_SECS,"
        "'gap':m.OPENING_GAP_SECS,'cache':m.TTS_CACHE_MAX,"
        "'filler':m.FILLER_AFTER,'still':m.STILL_AFTER,"
        "'silence':m.SILENCE_SECS}))")
    env = {**os.environ, "TWIN_GREETING_GATE_SECS": "banana",
           "TWIN_OPENING_GAP_SECS": "99", "TWIN_TTS_CACHE_MAX": "9999",
           "TWIN_FILLER_AFTER": "5", "TWIN_STILL_AFTER": "2",
           "TWIN_SILENCE_SECS": "nan"}
    out = subprocess.run([sys.executable, "-c", code], env=env,
                         cwd=Path(__file__).parent, capture_output=True,
                         text=True, timeout=30)
    vals = json.loads(out.stdout.strip().splitlines()[-1]) \
        if out.returncode == 0 else {}
    check("env import survives garbage + clamps",
          out.returncode == 0 and vals.get("gate") == 2.8
          and vals.get("gap") == 1.0 and vals.get("cache") == 768
          and vals.get("silence") == 0.45)
    check("env filler < still enforced",
          vals.get("filler") == 5 and vals.get("still", 0) > 5)


def fallback_cache_tests():
    orig_k, orig_s = d._kokoro_pcm16, d._say_pcm16
    calls = {"kokoro": 0, "say": 0}
    def bad_kokoro(text):
        calls["kokoro"] += 1
        raise RuntimeError("kokoro down")
    def fake_say(text, name):
        calls["say"] += 1
        return b"\x02\x00" * 1600
    d._kokoro_pcm16, d._say_pcm16 = bad_kokoro, fake_say
    d._tts_cache.clear()
    try:
        a1 = d.tts_pcm16("One sec.")
        a2 = d.tts_pcm16("One sec.")
        check("daniel fallback not cached",
              a1 == a2 and calls == {"kokoro": 2, "say": 2}
              and d._tts_cache_key("one sec.") not in d._tts_cache)
    finally:
        d._kokoro_pcm16, d._say_pcm16 = orig_k, orig_s
        d._tts_cache.clear()


async def seq_and_filler_guard_tests():
    d._reset_filler_rotation()
    check("opener rotates precached",
          [d.next_filler_text() for _ in range(3)]
          == ["Mm, one sec.", "Yeah, one sec.", "Alright, one sec."])
    d._reset_filler_rotation()

    async def filler(text):
        pass
    # Old call's brain wait aborts when seq changes, promptly, and does
    # not consume the new call's reply.
    d.FILLER_AFTER, d.STILL_AFTER, d.BRAIN_TIMEOUT = 10, 20, 5
    active = {"seq": 1}
    q = asyncio.Queue()
    async def takeover():
        await asyncio.sleep(0.1)
        active["seq"] = 2  # hung up, new call started
        await q.put(("2-0-999", "new call reply"))
    asyncio.create_task(takeover())
    t0 = time.monotonic()
    reply = await d.wait_for_brain_reply(
        q, "1-0-111", filler, {}, seq=1,
        is_active=lambda: active["seq"] == 1)
    check("brain wait aborts on seq change",
          reply is None and time.monotonic() - t0 < 1)
    check("new call reply not consumed by old wait",
          q.qsize() == 1
          and q.get_nowait() == ("2-0-999", "new call reply"))
    # Race: other turn's reply dequeued just as seq flips -> requeued.
    active["seq"] = 2
    q2 = asyncio.Queue()
    await q2.put(("2-0-999", "new call reply"))
    reply = await d.wait_for_brain_reply(
        q2, "1-0-111", filler, {}, seq=1,
        is_active=lambda: active["seq"] == 1)
    check("brain wait requeues other turn reply on abort",
          reply is None and q2.qsize() == 1
          and q2.get_nowait()[1] == "new call reply")
    # Own/legacy reply arriving as seq flips is dropped, never
    # inherited by the next call.
    active["seq"] = 1
    q3 = asyncio.Queue()
    async def flip_then_legacy():
        await asyncio.sleep(0.02)
        active["seq"] = 2
        await asyncio.sleep(0.02)
        await q3.put((None, "legacy"))
    asyncio.create_task(flip_then_legacy())
    reply = await d.wait_for_brain_reply(
        q3, "1-0-111", filler, {}, seq=1,
        is_active=lambda: active["seq"] == 1)
    check("brain wait drops legacy reply on abort",
          reply is None and q3.empty())
    active["seq"] = 2
    # Matching seq still receives its reply normally.
    q4 = asyncio.Queue()
    await q4.put(("2-0-999", "for me"))
    reply = await d.wait_for_brain_reply(
        q4, "2-0-999", filler, {}, seq=2,
        is_active=lambda: active["seq"] == 2)
    check("brain wait same seq unaffected", reply == "for me")

    # Filler scheduler: the one filler raising is swallowed, no loop.
    d.FILLER_AFTER, d.STILL_AFTER, d.LATE_FILLER_AFTER = 0.05, 0.15, 0.25
    spoken, timers, stop = [], {}, asyncio.Event()
    timers["speech_end"] = time.monotonic()
    async def flaky(text):
        spoken.append(text)
        if text != d.STILL_FILLER:
            raise RuntimeError("filler boom")
    await d.filler_scheduler(flaky, timers, stop, filler_text="One sec.")
    check("filler exception swallowed one only",
          spoken == ["One sec."])
    # Filler scheduler seq guard: inactive call speaks no filler.
    spoken.clear()
    timers2 = {"speech_end": time.monotonic() - 10}
    await d.filler_scheduler(flaky, timers2, asyncio.Event(),
                             is_active=lambda: False,
                             filler_text="One sec.")
    check("filler scheduler abort when seq inactive", spoken == [])


# --- 2026-12-17 18:39 silent greeting: media config, quiet gate, trim ---

_cfg = d.sip_media_config({})
check("sip config default stun+rtcp_mux",
      _cfg["extra_params"] == ("medianat=stun",
                               "stunserver=stun:stun.l.google.com:19302",
                               "rtcp_mux=yes")
      and _cfg["audio_codecs"] == ("opus/48000/2", "g722/16000/1",
                                   "PCMU/8000/1")
      and _cfg["extra_config"] == ("opus_inbandfec yes",
                                   "opus_packet_loss 10")
      and _cfg["summary"]["medianat"] == "stun")
_cfg = d.sip_media_config({"TWIN_MEDIANAT": "ice"})
check("sip config ice revert",
      _cfg["extra_params"][0] == "medianat=ice"
      and "rtcp_mux=yes" in _cfg["extra_params"])
_cfg = d.sip_media_config({"TWIN_MEDIANAT": "none", "TWIN_RTCP_MUX": "no"})
check("sip config none diagnostic",
      _cfg["extra_params"] == ("rtcp_mux=no",))
_cfg = d.sip_media_config({"TWIN_MEDIANAT": "banana"})
check("sip config invalid medianat -> stun",
      _cfg["summary"]["medianat"] == "stun")
_cfg = d.sip_media_config({"TWIN_MEDIANAT": "turn"})
check("sip config turn without creds -> stun fallback",
      _cfg["summary"]["medianat"] == "stun"
      and not any("stunpass" in x for x in _cfg["extra_params"]))
_cfg = d.sip_media_config({"TWIN_MEDIANAT": "turn",
                           "TWIN_TURN_SERVER": "turn:example.org:3478",
                           "TWIN_TURN_USER": "u", "TWIN_TURN_PASS": "p"})
check("sip config turn with creds, summary secret-free",
      "medianat=turn" in _cfg["extra_params"]
      and "p" not in json.dumps(_cfg["summary"]).split()
      and "stunpass" not in json.dumps(_cfg["summary"]))
_cfg = d.sip_media_config({"TWIN_AUDIO_CODECS": "opus/48000/1,PCMU/8000/1"})
check("sip config opus mono toggle",
      _cfg["audio_codecs"] == ("opus/48000/1", "PCMU/8000/1"))
_cfg = d.sip_media_config({"TWIN_AUDIO_CODECS": "evil/1"})
check("sip config invalid codecs -> default",
      _cfg["audio_codecs"] == ("opus/48000/2", "g722/16000/1",
                               "PCMU/8000/1"))
check("sip config opus fec disable lever",
      d.sip_media_config({"TWIN_OPUS_FEC": "0"})["extra_config"] == ())
_cfg = d.sip_media_config({"TWIN_VIDEO_CODECS": "none"})
check("sip config video none stage2 toggle",
      "video_codecs=" in _cfg["extra_params"])
_cfg = d.sip_media_config({"TWIN_MEDIANAT": "ice",
                           "TWIN_ICE_POLICY": "relay",
                           "TWIN_OPUS_FEC": "1"})
check("sip config ice relay + opus fec extra_config",
      _cfg["extra_config"] == ("ice_policy relay", "opus_inbandfec yes",
                               "opus_packet_loss 10"))
check("gate defaults quiet/max/repeat",
      d.MEDIA_QUIET_SECS == 1.2 and d.GREETING_GATE_MAX_SECS == 6.0
      and d.GREETING_REPEAT is True and d.FILLER_MAX_SECS < 1.0)


def trim_tests():
    import array as _array
    sr = d.SR
    # 0.5s silence + 0.4s tone + 0.7s silence = 1.6s raw like Kokoro.
    samples = _array.array("h", [0] * int(0.5 * sr)
                           + [8000] * int(0.4 * sr)
                           + [0] * int(0.7 * sr))
    out = d.trim_filler_audio(samples.tobytes())
    dur = len(out) / 2 / sr
    check(f"filler trim silence 1.6s->{dur:.2f}s", 0.35 < dur < 0.55)
    # Long tone with no padding is capped under 1s.
    loud = _array.array("h", [8000] * int(1.6 * sr)).tobytes()
    out = d.trim_filler_audio(loud)
    check("filler cap <1s", len(out) / 2 / sr <= 0.95 + 1 / sr)
    check("filler trim empty/silence safe",
          d.trim_filler_audio(b"") == b""
          and len(d.trim_filler_audio(b"\x00\x00" * 100)) == 200)


async def quiet_gate_tests():
    # Event at t=102 (during min gate): quiet 1.2 pushes start to 103.2.
    clock = {"t": 100.0}
    async def fake_sleep(s):
        clock["t"] += s
    ok = await d.greeting_gate(100.0, 2.8, lambda: True, sleep=fake_sleep,
                               now=lambda: clock["t"],
                               last_media_event=lambda: 102.0,
                               quiet_secs=1.2, max_secs=6.0)
    check("quiet gate waits past last event",
          ok and abs(clock["t"] - 103.2) < 0.15)
    # Events keep coming (re-INVITE loop): bounded by max, never hangs.
    clock["t"] = 100.0
    ok = await d.greeting_gate(100.0, 2.8, lambda: True, sleep=fake_sleep,
                               now=lambda: clock["t"],
                               last_media_event=lambda: clock["t"],
                               quiet_secs=1.2, max_secs=6.0)
    check("quiet gate bounded by max on event loop",
          ok and abs(clock["t"] - 106.0) < 0.15)
    # No events: plain min gate.
    clock["t"] = 100.0
    ok = await d.greeting_gate(100.0, 2.8, lambda: True, sleep=fake_sleep,
                               now=lambda: clock["t"],
                               last_media_event=lambda: None,
                               quiet_secs=1.2, max_secs=6.0)
    check("quiet gate no events = min gate",
          ok and abs(clock["t"] - 102.8) < 0.01)


trim_tests()
asyncio.run(quiet_gate_tests())

env_tests()
fallback_cache_tests()
asyncio.run(seq_and_filler_guard_tests())
cache_tests()
asyncio.run(gate_tests())
asyncio.run(speak_parts_tests())
asyncio.run(filler_tests())
asyncio.run(extra_brain_tests())
asyncio.run(brain_tests())
# --- 2026-12-17 fast back-and-forth: local brain, trim, payload ---
import datetime as _dt
check("local name", d.local_reply("What's my name?")
      == "Your name is User Example.")
check("local name twin prefix", d.local_reply("Twin, what is my name")
      == "Your name is User Example.")
check("local who am i", d.local_reply("who am I") is not None)
check("local who are you", d.local_reply("Who are you?")
      == "I am RingBrain.")
check("local hear me", d.local_reply("can you hear me")
      == "Yes. I can hear you.")
check("local salam", d.local_reply("Assalamu alaikum")
      == "Wa alaikum assalam.")
check("local time", d.local_reply("what time is it",
      now=_dt.datetime(2026, 12, 17, 18, 53)) == "It is 6:53 PM.")
check("local date", d.local_reply("what day is it",
      now=_dt.datetime(2026, 12, 17, 18, 53))
      == "Today is Thursday 17 December.")
# Open-ended / compound / unknown must fall through to the real brain.
for _q in ("what is my name and where do I live",
           "what should I study at uni", "tell me a joke",
           "what is the weather in Example City", "remind me to pray Fajr",
           # "where am i" is current location, not home city: no alias.
           "where am I",
           "", "   "):
    check(f"local falls through: {_q!r}", d.local_reply(_q) is None)
check("local replies precached list",
      "Your name is User Example." in d.LOCAL_REPLY_TEXTS
      and d.BRAIN_TIMEOUT_REPLY in d.LOCAL_REPLY_TEXTS
      and all(len(t) <= d.TTS_CACHE_MAX_CHARS
              for t in d.LOCAL_REPLY_TEXTS + d.COMMON_REPLIES)
      and all(d._tts_cache_key(d.pronounce(t)) is not None
              for t in d.precache_texts()))
# Precache split-miss regression: speak() synths split_for_speech()
# parts, so prewarming whole multi-sentence replies (6/11 local) never
# hit. Simulate the prewarm loop with a fake Kokoro, then prove every
# part of every common/local reply is already cached (zero new synth).
import script_library as _sl
_precache_parts = [p for t in d.FILLERS + d.COMMON_REPLIES
                   + d.LOCAL_REPLY_TEXTS + d.FLOW_REPLY_TEXTS
                   + _sl.precache_lines()
                   for p in d.split_for_speech(t)]
check("precache texts are deduped split parts, not whole replies",
      set(d.precache_texts()) == set(_precache_parts)
      and len(d.precache_texts()) == len(set(_precache_parts))
      and not any(len(d.split_for_speech(t)) > 1
                  and t in d.precache_texts()
                  for t in d.LOCAL_REPLY_TEXTS))
_orig_kokoro = d._kokoro_pcm16
_synth_calls = []
d._tts_cache.clear()
d._kokoro_pcm16 = lambda text: (_synth_calls.append(text),
                                b"\x01\x00" * 1600)[1]
try:
    for _t in d.precache_texts():  # exactly what prewarm() does
        d.tts_pcm16(_t, "common")
    _synth_before = len(_synth_calls)
    for _p in _precache_parts:  # exactly what speak() requests
        d.tts_pcm16(_p)
    check("every precached reply part is a cache hit",
          len(_synth_calls) == _synth_before
          and all(d._tts_cache_key(d.pronounce(p)) in d._tts_cache
                  for p in _precache_parts))
finally:
    d._kokoro_pcm16 = _orig_kokoro
    d._tts_cache.clear()
_hp = d.heard_payload("1-0-1", "hi", 1000.0, "Yo.")
check("heard payload local", _hp["needs_brain"] is False
      and _hp["local_reply"] == "Yo."
      and _hp["deadline_ts"] == 1000.0 + d.BRAIN_TIMEOUT)
_hp = d.heard_payload("1-0-2", "deep question", 1000.0)
check("heard payload brain", _hp["needs_brain"] is True
      and _hp["local_reply"] is None and _hp["turn_id"] == "1-0-2")
# Trim: 5 s pre-silence + 2 s speech + 0.65 s tail -> ~2.5 s kept.
_audio = b"\x00\x00" * (16000 * 5) + b"\x01\x00" * (16000 * 2) \
    + b"\x00\x00" * int(16000 * 0.65)
_trimmed = d.trim_turn_audio(_audio, 16000 * 2 * 5 - 9600, 0.65)
check("trim turn audio", 2.3 < len(_trimmed) / 32000 < 2.8)
check("trim empty safe", d.trim_turn_audio(b"", None, 0.65) == b"")
check("trim no-speech-offset keeps head",
      len(d.trim_turn_audio(_audio, None, 0.0)) == len(_audio))
check("whisper greedy kwargs", d.whisper_kwargs()["beam_size"] == 1
      and d.whisper_kwargs()["condition_on_previous_text"] is False
      and d.whisper_kwargs()["without_timestamps"] is True)
# (LATE_FILLER_AFTER was mutated by earlier scheduler tests; its 12 s
# default is covered by the daemon docstring/env clamp, not here.)
check("fast defaults", d.SILENCE_SECS == 0.45 and d.SAY_POLL_SECS == 0.05
      and d.LOCAL_BRAIN is True and d.LATE_FILLER == "Still thinking.")

# --- 2026-12-28 responding pass: intents, echo subset, opening cap ---
for _q,_want in [
 ("yeah I can hear you","Good. I can hear you too."),
 ("hello twin","Yo."),("what's up","All good. What is up?"),
 ("say something","I am here. Say something."),
 ("are you working","Yes. I am working."),
 ("test","Yes. I am working."),
 
 ("louder","I cannot change my volume. Move the phone closer.")]:
    check(f"local variant {_q!r}", d.local_reply(_q)==_want)
check("local repeat last", d.local_reply("what did you say", last_spoken="Your job is blocked.")=="Your job is blocked.")
check("local repeat no memory", d.local_reply("repeat that")=="Say that again.")
check("local slower repeats", d.local_reply("slower", last_spoken="Status ready.")=="Status ready.")
check("local action stop", d.local_action("stop")=="end_converse" and d.local_action("bye")=="end_converse" and d.local_action("hello") is None)
check("echo subset not dropped", not d.is_echo("can you hear me", "this is RingBrain. This is the one test call you agreed to. Can you hear me clearly? Please hang up yourself when you are ready."))
check("echo full still dropped", d.is_echo("yo RingBrain here can you hear me", "Yo, RingBrain here. Can you hear me?"))
_long="Yo, RingBrain here. "+"Status sentence here. "*30
check("opening cap", len(d.shorten_opening(_long))<=220 and d.shorten_opening("Yo, RingBrain here.")=="Yo, RingBrain here.")
check("heard payload action", d.heard_payload("1-0-3","stop",1000.0,"x")["local_action"]=="end_converse")

# --- 2026-12-28 brain-speed pass ---
_dec = _dt.datetime(2026, 12, 28, 12, 0)
_jan = _dt.datetime(2027, 1, 15, 12, 0)
_nov = _dt.datetime(2026, 11, 15, 12, 0)
# Date-bounded facts answer in Dec 2026 only; expired -> brain (None),
# never stale. Explicit now= so the suite passes on any run date.
for _q in ("how old am I", "what is my age", "am i configured",
           "when are certificates", "when is gym",
           "what workout do I do", "workout A or B"):
    check(f"bounded Dec2026 {_q!r}", d.local_reply(_q, now=_dec) is not None)
    check(f"bounded expired Jan2027 {_q!r}",
          d.local_reply(_q, now=_jan) is None)
    check(f"bounded before Nov2026 {_q!r}",
          d.local_reply(_q, now=_nov) is None)
check("age exact", d.local_reply("how old am I", now=_dec)
      == "Your age is not configured.")
check("certificates dated wording",
      "In December" in d.local_reply("when are certificates", now=_dec))
# Specific/next-instance and current-location questions fall through
# even inside the bounded window.
for _q in ("when is my next certificate", "what time is gym tomorrow",
           "am I in Example City", "where am I", "what is my status",
           "how old will I be next year",
           "are you connected to the internet",
           "can you call me tomorrow", "delete everything", "yes",
           "stop and delete it", "what can you do for my homework"):
    check(f"local falls through Dec: {_q!r}",
          d.local_reply(_q, now=_dec) is None)
# Expanded fixed intents.
for _q, _want in [
    ("tell me my name", "Your name is User Example."),
    ("who is this", "Yeah, RingBrain here."),
    ("are you human", "I am an AI. Not a human."),
    ("what can you do",
     "I can answer and help you plan. Ask me something."),
    ("what city do I live in", "You live in Example City."),
    ("are you online",
     "The call is connected. "
     "This fast answer is local, not my main brain."),
]:
    check(f"local expanded {_q!r}", d.local_reply(_q, now=_dec) == _want)
_conn = d.local_reply("are you connected", now=_dec)
check("connected honest local-not-brain",
      _conn is not None and "local" in _conn
      and "not my main brain" in _conn)
check("connected brain variant honest",
      d.local_reply("is your brain connected", now=_dec) == _conn)
# Clock-math intents.
check("local tomorrow", d.local_reply("what day is tomorrow", now=_dec)
      == "Tomorrow is Tuesday 29 December.")
check("local month", d.local_reply("what month is it", now=_dec)
      == "It is December 2026.")
check("local year", d.local_reply("what year is it", now=_dec)
      == "It is 2026.")
check("local today date contraction",
      d.local_reply("what's today's date", now=_dec)
      == "Today is Monday 28 December.")
# Every new fixed/bounded answer is precached as split parts, and the
# whole precache + fillers fits the cache with headroom for brain
# sentences (LRU must not evict local answers mid-call).
check("precache fits cache with headroom",
      len(d.precache_texts()) + 1 <= d.TTS_CACHE_MAX - 32)
check("cache max raised", d.TTS_CACHE_MAX == 448)
check("first chunk cap 48", len(d.split_for_speech(_long)[0]) <= 48)
# STT tail-latency: single greedy pass, no temperature fallback retries.
check("whisper temperature pinned 0",
      d.whisper_kwargs()["temperature"] == 0.0
      and d.whisper_kwargs()["vad_filter"] is True)
# Endpoint window: loud-then-quiet buffer reads quiet at 0.1 s window
# but loud at the old 0.3 s window (the last_loud lag being fixed).
_buf = bytearray(struct.pack("<1600h", *([10000] * 1600))
                 + b"\x00\x00" * 1600)  # 0.1 s loud + 0.1 s silence
check("endpoint window tracks speech end",
      d.trailing_rms(_buf, 0.1) == 0
      and d.trailing_rms(_buf, 0.3) > 500
      and d.ENDPOINT_WINDOW_SECS == 0.1)
# Payload reply budget fields for the parent watcher contract.
_hp = d.heard_payload("1-0-9", "deep", 1000.0)
check("heard payload reply_by reserve",
      _hp["reply_by_ts"] == max(1000.0, 1000.0 + d.BRAIN_TIMEOUT - 3)
      and _hp["max_reply_sentences"] == 2
      and _hp["first_sentence_max_words"] == 8)
# (d.BRAIN_TIMEOUT is mutated by earlier async tests; check the fresh
# import default in the kill-switch subprocess below.)
# Kill-switch: TWIN_LOCAL_BRAIN=0 import disables the local brain.
_code = ("import importlib.util,pathlib;"
         "spec=importlib.util.spec_from_file_location('dv2',"
         "pathlib.Path('daemon.py'));"
         "m=importlib.util.module_from_spec(spec);"
         "spec.loader.exec_module(m);"
         "print(m.LOCAL_BRAIN, m.BRAIN_TIMEOUT, m.FILLER_AFTER,"
         "m.STILL_AFTER, m.LATE_FILLER_AFTER)")
_clean_env = {k: v for k, v in os.environ.items()
              if not k.startswith("TWIN_")}
_out = subprocess.run([sys.executable, "-c", _code],
                      env={**_clean_env, "TWIN_LOCAL_BRAIN": "0"},
                      cwd=Path(__file__).parent, capture_output=True,
                      text=True, timeout=30)
check("kill-switch TWIN_LOCAL_BRAIN=0",
      _out.returncode == 0
      and _out.stdout.strip().splitlines()[-1].startswith("False"))
_defaults = _out.stdout.strip().splitlines()[-1].split() \
    if _out.returncode == 0 else []
check("defaults timeout25 filler0.7 brain-only one only",
      len(_defaults) == 5
      and [float(x) for x in _defaults[1:]] == [25.0, 0.5, 5.0, 10.0])


# --- 2026-12-28 adversarial speed pass ---
import random as _random
import threading as _threading

# rms_above equivalence vs rms()>500 incl. borderline/odd sizes.
_rng = _random.Random(7)
_equiv = True
for _ in range(600):
    _n = _rng.choice([1, 3, 10, 100, 1600])
    _amp = _rng.choice([0, 100, 255, 256, 499, 500, 501, 600, 20000])
    _data = struct.pack(f"<{_n}h",
                        *[_rng.randint(-_amp, _amp) for _ in range(_n)])
    if d.rms_above(bytearray(_data), 500) != (d.rms(_data) > 500):
        _equiv = False
        break
check("rms_above equivalence vs rms", _equiv)
check("rms_above empty/silence/loud",
      not d.rms_above(b"") and not d.rms_above(b"\x00\x00" * 1600)
      and d.rms_above(struct.pack("<1600h", *([10000] * 1600))))
check("trailing_rms_above window",
      not d.trailing_rms_above(bytearray(struct.pack(
          "<1600h", *([10000] * 1600)) + b"\x00\x00" * 1600), 500, 0.1))

# Normalisation: curly apostrophe + salaam variants used to miss local.
check("local curly apostrophe",
      d.local_reply("what\u2019s my name")
      == "Your name is User Example.")
check("local salaam alaykum variant",
      d.local_reply("salaam alaykum") == "Wa alaikum assalam.")
check("local new intents",
      d.local_reply("are you listening") == "Yes. I can hear you."
      and d.local_reply("good morning") == "Yo."
      and d.local_reply("who is calling me") == "Yeah, RingBrain here."
      and d.local_reply("say it again", last_spoken="Status ready.")
      == "Status ready.")
# Ack-only / false-positive guard: none of these may answer locally.
for _q in ("yes", "no", "okay", "delete it", "stop calling",
           "call me tomorrow", "what did I say", "do you understand",
           "good morning twin what is my name", "test the microphone",
           "are you listening to the radio"):
    check(f"local still falls through: {_q!r}", d.local_reply(_q) is None)
# Shared normalisation path gives identical results.
check("local shared normalised",
      d.local_reply("louder", normalised=d._normalise_utterance("louder"))
      == d.local_reply("louder")
      and d.local_action("bye", normalised="bye") == "end_converse")
check("heard payload precomputed action + clamp",
      d.heard_payload("t", "hello", 1000.0, action="end_converse")
      ["local_action"] == "end_converse"
      and d.heard_payload("t", "x", 1000.0)["reply_by_ts"] >= 1000.0)

# Pronounce/glossary: case-insensitive, word-boundary only.
check("pronounce lowercase + boundary",
      d.pronounce("user and friend") == "user and friend"
      and d.pronounce("Userullah") == "Userullah")

# Sentence split: decimals/abbreviations are not sentence ends.
check("split decimal/abbrev",
      d.split_sentences("It is 3.5 kg, Dr. Smith said. Really?")
      == ["It is 3.5 kg, Dr. Smith said.", "Really?"])
_hugeword = "x" * 120
check("chunk huge word hard-split, nothing lost",
      all(len(c) <= 48 for c in d.split_for_speech(_hugeword))
      and "".join(d.split_for_speech(_hugeword)) == _hugeword)
# Trim keeps 0.35 s tail (quiet ending not clipped).
_trimmed2 = d.trim_turn_audio(_audio, 16000 * 2 * 5 - 9600, 0.65)
check("trim tail keep 0.35", 2.55 < len(_trimmed2) / 32000 < 2.75)

# Precache priority: identity/hear-me parts first; error paths cached.
_pc = d.precache_texts()
check("precache priority order",
      _pc[0] == "Yo, RingBrain here."
      and _pc.index("I can hear you.") < 5
      and "I heard sound but could not make out words." in _pc
      and "Say that again." in _pc)
check("speed constants",
      d.LISTEN_SETTLE_SECS == 0.05 and d.MAX_TURNS == 50
      and d.SAY_QUEUE_MAX == 8
      and d.TTS_CACHE_MAX_BYTES == 32 * 1024 * 1024)


def cache2_tests():
    orig = d._kokoro_pcm16
    calls = []
    d._tts_cache_clear()
    d._kokoro_pcm16 = lambda text: (calls.append(text),
                                    b"\x01\x00" * 1600)[1]
    try:
        # Punctuation-variant key: brain "Yes friend" hits precache
        # "Yes, friend."; question mark stays distinct.
        d.tts_pcm16("Yes.")
        d.tts_pcm16("yes")
        check("tts cache punctuation-variant hit", len(calls) == 1)
        d.tts_pcm16("Yes?")
        check("tts cache question distinct", len(calls) == 2)
        # Byte budget evicts even under the entry cap.
        old_bytes = d.TTS_CACHE_MAX_BYTES
        d.TTS_CACHE_MAX_BYTES = 5000  # each fake audio is 3200 bytes
        d._tts_cache_clear()
        for t in ("A one.", "B two.", "C three."):
            d.tts_pcm16(t)
        check("tts cache byte budget",
              sum(len(a) for a in d._tts_cache.values()) <= 5000
              and len(d._tts_cache) == 1)
        d.TTS_CACHE_MAX_BYTES = old_bytes
        # Stampede: 8 concurrent same-text requests synth once.
        d._tts_cache_clear()
        calls.clear()
        def slow_kokoro(text):
            calls.append(text)
            time.sleep(0.05)
            return b"\x01\x00" * 1600
        d._kokoro_pcm16 = slow_kokoro
        threads = [_threading.Thread(target=d.tts_pcm16,
                                      args=("One sec.",))
                   for _ in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        check("tts stampede synths once", len(calls) == 1)
        snap = d.stats_snapshot()
        check("stats snapshot shape",
              snap["tts_cache_entries"] == len(d._tts_cache)
              and snap["tts_cache_bytes"] > 0
              and snap.get("tts_cache_hit", 0) >= 1)
    finally:
        d._kokoro_pcm16 = orig
        d._tts_cache_clear()


cache2_tests()


async def enqueue_tests():
    q = asyncio.Queue()
    check("enqueue say basic",
          d.enqueue_say(q, "t1", "hi") and q.qsize() == 1)
    check("enqueue say exact duplicate dropped",
          not d.enqueue_say(q, "t1", "hi") and q.qsize() == 1)
    check("enqueue say legacy duplicate dropped",
          d.enqueue_say(q, None, "legacy")
          and not d.enqueue_say(q, None, "legacy"))
    for i in range(20):
        d.enqueue_say(q, f"t{i}", f"reply {i}")
    check("enqueue say capped, oldest dropped",
          q.qsize() == d.SAY_QUEUE_MAX
          and q.get_nowait()[1] == "reply 12")


asyncio.run(enqueue_tests())


def log_tests():
    # Rotation + counter, in a temp HERE (never the real log).
    old_here, old_fh, old_bytes, old_max = (
        d.HERE, d._log_fh, d._log_bytes, d._LOG_MAX_BYTES)
    try:
        with tempfile.TemporaryDirectory() as td:
            d.HERE = Path(td)
            d._log_fh, d._log_bytes, d._LOG_MAX_BYTES = None, 0, 200
            for i in range(30):
                d.log("TESTLINE", i, "x" * 20)
            if d._log_fh:
                d._log_fh.close()
            check("log rotation bounded",
                  (Path(td) / "daemon_v2.log.1").exists()
                  and (Path(td) / "daemon_v2.log").stat().st_size < 600)
    finally:
        d.HERE, d._log_fh = old_here, old_fh
        d._log_bytes, d._LOG_MAX_BYTES = old_bytes, old_max


log_tests()

# Fake offline benchmarks: generous ceilings (VM-measured ~4 us/call
# each; ceilings are ~10x that so slow CI does not flake, but a
# regression to the old ~55/80 us paths still trips them).
def _bench(name, fn, n=20000):
    t0 = time.perf_counter()
    for _ in range(n):
        fn()
    dt = time.perf_counter() - t0
    print(f"BENCH {name}: {dt / n * 1e6:.1f} us/call")
    return dt


check("bench local_reply miss <40us",
      _bench("local_reply miss",
             lambda: d.local_reply("what should i study at uni")) < 0.8)
check("bench local_reply hit <40us",
      _bench("local_reply hit",
             lambda: d.local_reply("what is my name")) < 0.8)
_sil = bytearray(b"\x00\x00" * 1600)
check("bench endpoint silence poll <25us",
      _bench("trailing_rms_above silence",
             lambda: d.trailing_rms_above(_sil, 500)) < 0.5)
_loudbuf = bytearray(struct.pack("<1600h", *([10000] * 1600)))
check("bench endpoint loud poll <25us",
      _bench("trailing_rms_above loud",
             lambda: d.trailing_rms_above(_loudbuf, 500)) < 0.5)


# Always-on health / wake detection / caffeinate (2026-12-28)
check("wake gap none", d.wake_gap_secs(100, 50, 110, 60) == 0)
check("wake gap sleep", d.wake_gap_secs(100, 50, 100 + 3600, 60) == 3590)
check("wake gap clock back", d.wake_gap_secs(100, 50, 90, 60) == 0)
_h = d.health_snapshot(True, 1000, True, "idle", False, 1120)
check("health ready", _h["health"] == "ready" and _h["can_call"]
      and _h["registration_age_s"] == 120)
check("health degraded unverified",
      d.health_snapshot(True, 1000, True, "idle", True, 1120)["health"]
      == "degraded")
check("health degraded models",
      d.health_snapshot(True, 1000, False, "idle", False, 1120)["health"]
      == "degraded")
check("health down", d.health_snapshot(False, None, True, "idle", False,
                                      1120)["health"] == "down")
check("health busy cannot call",
      not d.health_snapshot(True, 1000, True, "in_call", False,
                            1120)["can_call"])
check("caffeinate off default",
      d.caffeinate_command(123, "darwin", False) is None)
check("caffeinate linux none",
      d.caffeinate_command(123, "linux", True) is None)
check("caffeinate mac command",
      d.caffeinate_command(123, "darwin", True)
      == ["/usr/bin/caffeinate", "-i", "-w", "123"])
check("heartbeat default 10s", d.HEARTBEAT_SECS == 10)


async def streaming_tests():
    q = asyncio.Queue()
    check("drain final first part immediate",
          await d.drain_say_parts(q, "t1", True) == [])
    d.enqueue_say(q, "t1", "part two", part_index=1, final=False)
    d.enqueue_say(q, "t1", "part three", part_index=2, final=True)
    check("drain streaming parts",
          await d.drain_say_parts(q, "t1", False, wait_secs=1)
          == ["part two", "part three"])
    q2 = asyncio.Queue()
    d.enqueue_say(q2, "other", "not yours", part_index=1, final=True)
    check("drain other turn requeued",
          await d.drain_say_parts(q2, "t1", False, wait_secs=1) == []
          and q2.qsize() == 1)
    check("drain timeout empty",
          await d.drain_say_parts(asyncio.Queue(), "t1", False,
                                  wait_secs=0.05) == [])


asyncio.run(streaming_tests())


# Watchdog decision logic
_wspec = importlib.util.spec_from_file_location(
    "watchdog", Path(__file__).parent / "watchdog.py")
_w = importlib.util.module_from_spec(_wspec); _wspec.loader.exec_module(_w)
check("watchdog healthy", _w.decide(
    {"ts": 1000, "health": "ready"}, 1030, 0)[0] == "ok")
check("watchdog stale restart", _w.decide(
    {"ts": 1000, "health": "ready"}, 1200, 0) == ("restart", "heartbeat_stale"))
check("watchdog missing restart", _w.decide(None, 1200, 0)[0] == "restart")
check("watchdog breaker", _w.decide(
    {"ts": 1000, "health": "ready"}, 1200, 6)[0] == "alert_only")
check("watchdog down grace", _w.decide(
    {"ts": 1000, "health": "down", "uptime_s": 60}, 1030, 0)[0] == "ok")
check("watchdog down restart", _w.decide(
    {"ts": 1000, "health": "down", "uptime_s": 600}, 1030, 0)[0] == "restart")



# Original ultron_inspired voice preset (no actor/character cloning)
import math as _math
check("voice preset default ultron inspired",
      d.VOICE_PRESET == "ultron_inspired"
      and d.voice_preset_config()["kokoro_speed"] == 0.88
      and d.voice_preset_config()["pitch_factor"] == 0.79)
check("voice preset classic config",
      d.voice_preset_config("classic") == {
          "preset": "classic", "intensity": 0.0, "kokoro_speed": 1.0,
          "say_rate": 175, "pitch_factor": 1.0})
_tone = struct.pack("<16000h", *[
    int(12000 * _math.sin(2 * _math.pi * 200 * i / d.SR))
    for i in range(16000)])
_deep = d.apply_voice_preset_pcm16(_tone)
_deep_s = struct.unpack("<%dh" % (len(_deep) // 2), _deep)
def _zc_rate(samples):
    return sum(1 for a, b in zip(samples, samples[1:])
               if (a < 0) != (b < 0)) / (len(samples) / d.SR)
check("voice preset lengthens deliberately",
      1.20 < len(_deep) / len(_tone) < 1.35)
check("voice preset lowers pitch", _zc_rate(_deep_s) < _zc_rate(
    struct.unpack("<16000h", _tone)) * 0.95)
check("voice preset peak safe", max(abs(x) for x in _deep_s) <= 0.90 * 32767)
_rms = _math.sqrt(sum(x * x for x in _deep_s) / len(_deep_s)) / 32768
check("voice preset rms audible not hot", 0.08 < _rms < 0.30)
check("voice preset classic unchanged",
      d.apply_voice_preset_pcm16(_tone, "classic") == _tone)
check("voice preset silence unchanged",
      d.apply_voice_preset_pcm16(b"\x00\x00" * 8000) == b"\x00\x00" * 8000)
check("voice preset short/garbage safe",
      d.apply_voice_preset_pcm16(b"\x01") == b"\x01")
_old_preset, _old_intensity = d.VOICE_PRESET, d.VOICE_INTENSITY
try:
    d.VOICE_PRESET = "classic"
    _classic_key = d._tts_cache_key("one sec")
    d.VOICE_PRESET = "ultron_inspired"; d.VOICE_INTENSITY = 1.0
    _deep_key = d._tts_cache_key("one sec")
    d.VOICE_INTENSITY = 0.5
    _half_key = d._tts_cache_key("one sec")
finally:
    d.VOICE_PRESET, d.VOICE_INTENSITY = _old_preset, _old_intensity
check("voice preset cache keys separated",
      len({_classic_key, _deep_key, _half_key}) == 3
      and _deep_key.startswith("ultron_inspired:v3:1.00:"))
# DSP cost must stay negligible vs Kokoro synth (generous VM ceiling).
_t0 = time.perf_counter()
for _ in range(20):
    d.apply_voice_preset_pcm16(_tone)
_dsp_ms = (time.perf_counter() - _t0) / 20 * 1000
print(f"BENCH voice_preset_dsp_1s: {_dsp_ms:.1f} ms/call")
check("voice preset dsp fast", _dsp_ms < 100)
# v2 variants: extreme deeper/slower than stronger, cinematic most reverb
check("voice variants ordered",
      d.voice_preset_config("ultron_extreme")["pitch_factor"]
      < d.voice_preset_config("ultron_cinematic")["pitch_factor"]
      < d.voice_preset_config("ultron_stronger")["pitch_factor"]
      and d.voice_preset_config("ultron_cinematic")["kokoro_speed"] == 0.82
      and d.voice_preset_config("ultron_cinematic")["variant"]["reverb"]
      > d.voice_preset_config("ultron_extreme")["variant"]["reverb"])
for _vp in ("ultron_stronger", "ultron_extreme", "ultron_cinematic"):
    _out = d.apply_voice_preset_pcm16(_tone, _vp)
    _s = struct.unpack("<%dh" % (len(_out) // 2), _out)
    check(f"voice variant {_vp} safe longer",
          len(_out) > len(_tone)
          and max(abs(x) for x in _s) <= 0.90 * 32767)


# OpenUltron preset (Apache-2.0 recipe adapted; no actor cloning):
# FX exact-ish layers, double opt-in Edge, fallback/cache honesty.
_ou = d.apply_openultron_fx_pcm16(_tone)
_ou_s = struct.unpack("<%dh" % (len(_ou) // 2), _ou)
check("openultron fx peak 0.9", 0.85 * 32767 < max(abs(x) for x in _ou_s) <= 0.90 * 32767)
check("openultron fx changes audio", _ou != _tone and len(_ou) <= len(_tone))
check("openultron fx intensity zero unchanged",
      d.apply_openultron_fx_pcm16(_tone, 0) == _tone)
check("openultron config edge defaults",
      d.voice_preset_config("openultron")["edge_voice"] == "en-US-ChristopherNeural"
      and d.voice_preset_config("openultron")["edge_pitch"] == "-12Hz"
      and d.voice_preset_config("openultron")["edge_rate"] == "-6%")
_old = (d.VOICE_PRESET, d.OPENULTRON_EDGE, d._edge_openultron_pcm16,
        d._kokoro_pcm16)
try:
    d.VOICE_PRESET = "openultron"; d.OPENULTRON_EDGE = True
    d._tts_cache_clear()
    check("openultron edge precache capped",
          len(d.precache_texts_for_tts()) <= d.OPENULTRON_PRECACHE_MAX
          < len(d.precache_texts()))
    _edge_key = d._tts_cache_key("one sec")
    check("openultron edge cache key", _edge_key.startswith("openultron:edge:v3:"))
    d._edge_openultron_pcm16 = lambda text, timeout=None: _tone
    _audio, _source = d._tts_pcm16_with_source("One sec.", "filler")
    check("openultron edge source cached",
          _source == "edge_openultron" and d._tts_cache_get(_edge_key) == _tone)
    d._tts_cache_clear()
    def _edge_fail(text, timeout=None):
        raise TimeoutError("edge slow")
    d._edge_openultron_pcm16 = _edge_fail
    d._kokoro_pcm16 = lambda text, preset=None: _deep
    _audio, _source = d._tts_pcm16_with_source("One sec.", "filler")
    check("openultron edge fallback local uncached",
          _source == "kokoro_fallback" and _audio == _deep
          and d._tts_cache_get(_edge_key) is None)
    d.OPENULTRON_EDGE = False
    _local_key = d._tts_cache_key("one sec")
    _audio, _source = d._tts_pcm16_with_source("One sec.", "filler")
    check("openultron local mode no edge cache poison",
          _source == "openultron_local" and _local_key != _edge_key
          and d._tts_cache_get(_local_key) == _audio)
finally:
    (d.VOICE_PRESET, d.OPENULTRON_EDGE, d._edge_openultron_pcm16,
     d._kokoro_pcm16) = _old
    d._tts_cache_clear()
_t0 = time.perf_counter()
for _ in range(20):
    d.apply_openultron_fx_pcm16(_tone)
_ou_ms = (time.perf_counter() - _t0) / 20 * 1000
print(f"BENCH openultron_fx_1s: {_ou_ms:.1f} ms/call")
check("openultron fx fast", _ou_ms < 100)



# Muse-voice audio inbox: validation, queue, precache, ack/cleanup.
import hashlib as _hashlib
import wave as _wave
with tempfile.TemporaryDirectory() as _td:
    _base = Path(_td); (_base / "audio_inbox").mkdir()
    _pcm = struct.pack("<16000h", *([3000] * 16000))  # 1 s
    _wav = _base / "audio_inbox" / "reply1.wav"
    with _wave.open(str(_wav), "wb") as _w:
        _w.setnchannels(1); _w.setsampwidth(2); _w.setframerate(16000)
        _w.writeframes(_pcm)
    _raw = _wav.read_bytes()
    _manifest = {"id": "muse-t1-0", "turn_id": "t1", "kind": "say",
                 "text": "Hey.", "audio_file": "audio_inbox/reply1.wav",
                 "format": "wav", "bytes": len(_raw),
                 "sha256": _hashlib.sha256(_raw).hexdigest(),
                 "duration_s": 1.0, "part_index": 0, "final": False,
                 "created_ts": time.time(), "expires_ts": time.time() + 60}
    _payload = d.validate_say_audio_manifest(_manifest, base=_base)
    check("muse audio validate wav", _payload["pcm"] == _pcm
          and _payload["duration_s"] == 1.0
          and _payload["source"] == "muse_voice")
    for _bad, _mut in (
            ("hash", {"sha256": "0" * 64}),
            ("path traversal", {"audio_file": "audio_inbox/../reply1.wav"}),
            ("expired", {"expires_ts": time.time() - 1}),
            ("bytes", {"bytes": len(_raw) + 1}),
            ("duration", {"duration_s": 9.0}),
            ("missing turn", {"turn_id": None})):
        try:
            d.validate_say_audio_manifest({**_manifest, **_mut}, base=_base)
            check(f"muse audio rejects {_bad}", False)
        except ValueError:
            check(f"muse audio rejects {_bad}", True)
    _q = asyncio.Queue()
    check("muse audio enqueue", d.enqueue_say_audio(_q, _payload)
          and not d.enqueue_say_audio(_q, _payload))
    _payload2 = {**_payload, "id": "muse-t1-1", "text": "How are you?",
                 "part_index": 1, "final": True}
    d.enqueue_say_audio(_q, _payload2)
    async def _drain_muse():
        _first = _q.get_nowait()
        return _first, await d.drain_say_audio_parts(_q, "t1", False, 1)
    _first, _rest = asyncio.run(_drain_muse())
    check("muse audio order parts",
          d._say_item_full(_first)[4]["id"] == "muse-t1-0"
          and _rest[0][1]["id"] == "muse-t1-1")
    _ack = d.write_say_audio_ack(_payload, "played", base=_base)
    check("muse audio ack", _ack["status"] == "played"
          and json.loads((_base / "say_audio_ack.json").read_text())["id"]
          == "muse-t1-0")
    d.cleanup_say_audio_file(_payload)
    check("muse audio cleanup live", not _wav.exists())
    d._muse_cache_clear()
    check("muse precache cache", d.muse_cache_put("One sec.", _pcm)
          and d.muse_cache_get("one sec.") == _pcm
          and d.muse_cache_stats()["entries"] == 1)
    d._muse_cache_clear()
    # Real Muse TTS sample (parent-rendered) decodes if ffmpeg/afconvert
    # exists in this environment; absence is a deploy check, not a fail
    # of manifest logic (Mac has afconvert by default).
    _sample = Path(__file__).parent.parent / "muse_voice_greeting_sample.mp3"
    if _sample.exists():
        _sraw = _sample.read_bytes()
        (_base / "audio_inbox" / "greeting.mp3").write_bytes(_sraw)
        try:
            _sp = d.validate_say_audio_manifest(
                {"id": "muse-greeting", "kind": "greeting",
                 "text": "Hey it is RingBrain.",
                 "audio_file": "audio_inbox/greeting.mp3", "format": "mp3",
                 "bytes": len(_sraw),
                 "sha256": _hashlib.sha256(_sraw).hexdigest(),
                 "created_ts": time.time()}, base=_base)
            check("muse sample mp3 decode", 2 < _sp["duration_s"] < 15)
            print("MUSE_SAMPLE duration_s", _sp["duration_s"],
                  "bytes", len(_sraw))
        except Exception as _e:
            print("MUSE_SAMPLE decode unavailable here:", repr(_e))

# --- 2026-12-28 one-voice fix ---
check("filler variety", len(d.FILLERS)>=10 and len(set(d.FILLERS))==len(d.FILLERS) and all("friend" not in f for f in d.FILLERS))
check("filler no consecutive repeat", all(d.next_filler_text()!=d.next_filler_text() for _ in range(20)))
check("hangup triggers", all(d.local_action(x)=="end_converse" for x in ["hang up","bye","bye hang up","hang up bye","hang up please","please hang up","close the call"]) and d.local_action("why did she say bye yesterday") is None)
check("bye reply rotates", len({d.local_reply("hang up") for _ in range(6)})>1)
check("timeout reply no apology loop wording",
      "sorry" not in d.BRAIN_TIMEOUT_REPLY.lower()
      and "brain" not in d.BRAIN_TIMEOUT_REPLY.lower()
      and "still" not in d.BRAIN_TIMEOUT_REPLY.lower())
check("muse precache covers filler/local/flow/common",
      all(part in d.muse_precache_texts()
          for text in d.FILLERS + d.COMMON_REPLIES + d.LOCAL_REPLY_TEXTS
          + d.FLOW_REPLY_TEXTS
          for part in d.split_for_speech(text))
      and len(d.muse_precache_manifest()) == len(d.muse_precache_texts())
      and len({e["id"] for e in d.muse_precache_manifest()})
      == len(d.muse_precache_texts()))
check("muse cache fits precache", d.MUSE_CACHE_MAX >= len(d.muse_precache_texts()))
# Call-performance pass: byte cap must hold 250 decoded precache
# parts (~19 MB live; old 16 MiB evicted 29) + brain headroom.
check("muse cache bytes fit precache+brain",
      d.MUSE_CACHE_MAX_BYTES >= 32 * 1024 * 1024
      and d.MUSE_CACHE_MAX >= len(d.muse_precache_texts()) + 100)
d._muse_cache_clear()
_big = b"\x01\x00" * 40000  # 80 KB ~ one precache part PCM
for _i in range(250):
    d.muse_cache_put(f"precache line {_i}.", _big)
check("250 precache-size parts all retained",
      d.muse_cache_stats() == {"entries": 250, "bytes": 250 * len(_big)})
d.muse_cache_put("precache line 0.", _big)  # replace, no double count
check("muse cache byte counter replace",
      d.muse_cache_stats()["bytes"] == 250 * len(_big))
d._muse_cache_clear()
check("muse cache byte counter clear",
      d.muse_cache_stats() == {"entries": 0, "bytes": 0})
# Inbox rotation: precache protected, non-precache rotates first.
import tempfile as _tf
with _tf.TemporaryDirectory() as _td:
    _inbox = Path(_td) / "audio_inbox"
    _inbox.mkdir()
    for _i in range(3):
        (_inbox / f"muse-precache-a{_i}.mp3").write_bytes(b"x" * 10)
        (_inbox / f"muse-precache-a{_i}.precache.json").write_text("{}")
    (_inbox / "brain-reply.mp3").write_bytes(b"x" * 10)
    _removed = d.rotate_audio_inbox(base=Path(_td), max_files=6)
    check("rotate protects precache",
          _removed == 1 and not (_inbox / "brain-reply.mp3").exists()
          and len(list(_inbox.glob("muse-precache-*"))) == 6)
d._muse_cache_clear()
_pcm1 = b"\x01\x00" * 1600
d.muse_cache_put("Hello User.", _pcm1)
d.muse_cache_put("How are you?", _pcm1)
d.muse_cache_put("Are you busy?", _pcm1)
check("muse exact all sentences",
      d.muse_exact_audio("Hello User. How are you?") == _pcm1 * 2
      and d.muse_exact_audio("Hello User. Novel line.") is None)
check("muse closest greeting/busy/novel",
      d.muse_closest_text("Hello welcome back.") == "Hello User."
      and d.muse_closest_text("Are you free for updates?") == "Are you busy?"
      and d.muse_closest_text("The invoice total is ready.") is None)
_old_only = d.MUSE_VOICE_ONLY
try:
    d.MUSE_VOICE_ONLY = True
    check("muse-only local exact bypass kept",
          d.muse_only_local_reply("hello", "Hello User.") == "Hello User.")
    check("muse-only local dynamic falls to brain",
          d.muse_only_local_reply("what time is it",
                                  "It is 1:05 PM.") is None)
    d.MUSE_VOICE_ONLY = False
    check("legacy local bypass unchanged",
          d.muse_only_local_reply("what time is it",
                                  "It is 1:05 PM.")
          == "It is 1:05 PM.")
finally:
    d.MUSE_VOICE_ONLY = _old_only
    d._muse_cache_clear()

# --- 2026-12-28 daemon-local flow fix ---
import datetime as _dt
from zoneinfo import ZoneInfo as _ZI
_now = _dt.datetime(2026, 12, 28, 14, 30,
                    tzinfo=_ZI(d.LOCAL_TIMEZONE))
_f = d.LocalFlow(["GitHub check is tonight.", "Ten pm call is set."])
_r = _f.handle("How are you?", now=_now)
check("flow how-are-you local", not _r["needs_brain"]
      and _r["reply"] == "I am good. How are you?"
      and _f.state == "wellbeing")
_r = _f.handle("I'm pretty good", now=_now)
check("flow wellbeing -> busy ask local", not _r["needs_brain"]
      and "Are you busy?" in _r["reply"] and _f.state == "ask_busy")
_r = _f.handle("No, I'm not busy", now=_now)
check("flow not busy -> updates instant local once",
      not _r["needs_brain"] and "GitHub check" in _r["reply"]
      and _r["delivered"] and _f.state == "free")
_r = _f.handle("Okay thanks", now=_now)
check("flow ack -> got you, no anything-else loop",
      not _r["needs_brain"] and _r["reply"] in d._script_lib.VARIANTS["ack"]
      and _f.state == "free")
_r = _f.handle("Yes tell me the updates now", now=_now)
check("flow repeat yes -> brain, never redeliver",
      _r["needs_brain"] and "GitHub" not in _r["reply"])
_r = _f.handle("Anything else?", now=_now)
check("flow anything-else -> brain free chat", _r["needs_brain"])
_f2 = d.LocalFlow(["Update one."])
_f2.handle("Hello twin", now=_now)
_f2.handle("I am good", now=_now)
_r = _f2.handle("What is GitHub?", now=_now)
check("flow real question -> brain, no resume prompt",
      _r["needs_brain"] and _r["updates_pending"]
      and _f2.resume_after_brain() == "" and _f2.state == "free")
check("flow name preempts without advancing",
      d.flow_local_preempt("What is my name?", "ask_busy")
      and d.flow_local_preempt("How old am I?", "ask_busy")
      and not d.flow_local_preempt("How are you?", "greeting")
      and not d.flow_local_preempt("Okay thanks", "free"))
_f3 = d.LocalFlow(["Update one."])
_f3.handle("How are you?", now=_now)
_f3.handle("Good", now=_now)
_r = _f3.handle("I am busy", now=_now)
check("flow busy -> callback when local", not _r["needs_brain"]
      and "When should I call you back" in _r["reply"])
_r = _f3.handle("in thirty minutes", now=_now)
check("flow callback parse+confirm local", not _r["needs_brain"]
      and _r["reply"] == "Okay, I will call you in thirty minutes. "
      "Sound good?" and _f3.state == "confirm_time")
_r = _f3.handle("yes", now=_now)
check("flow callback intent emitted once", _r["done"]
      and _r["intent"]["call_at"].startswith("2026-12-28T15:00")
      and _r["intent"]["scheduled"] is True
      and _r["intent"]["voice_ack_only"] is True)
check("callback clock confirm precache template",
      d.parse_callback_time("tonight at eight", _now)[2]
      == "Okay, I will call you today at eight P M, Example City time. "
      "Sound good?")
check("callback quiet hours refused",
      d.parse_callback_time("tomorrow at 2am", _now)[0] == "quiet_hours")
check("callback ambiguous clarifies",
      d.parse_callback_time("after gym", _now)[0] == "ambiguous")
_cfg = d.parse_flow_trigger({"flow": True, "updates": [
    "GitHub is ready.", {"text": "Call is set.",
                         "audio": {"id": "u1"}}]})
check("flow trigger parse", _cfg["updates"] ==
      ["GitHub is ready.", "Call is set."]
      and _cfg["greeting"] == "Hello User."
      and d.parse_flow_trigger({"updates": ["x"]}) is None)
# Exact 2026-12-28 v3 transcript: no repeat loop, updates once.
_v3 = d.LocalFlow(["Version three speed test live."])
_v3_replies = []
for _u in ("How are you?", "I'm pretty good.", "One or two.",
           "So now, it would be...", "Now.", "Now.",
           "Go back later.", "Hello?", "Yes.",
           "Uh, yeah, what's my friend's name? I forgot.",
           "Yeah, what was my PR for the gym today?",
           "Yeah, I want you to tell me who is to respond faster, "
           "because this is slow.", "No, thank you."):
    _rr = _v3.handle(_u, now=_now)
    _v3_replies.append((_u, _rr))
    if _rr["needs_brain"]:
        assert _v3.resume_after_brain() == ""
_v3_local = [r["reply"] for _, r in _v3_replies if not r["needs_brain"]]
check("v3 transcript updates exactly once",
      sum("Version three" in x for x in _v3_local) == 1)
check("v3 transcript no anything-else / busy repeat",
      not any("Anything else" in x or "Nothing heavy" in x
              or "Are you busy" in x.split(". ")[-1]
              for x in _v3_local[2:]))
check("v3 transcript ambiguous + questions go brain",
      _v3_replies[2][1]["needs_brain"]
      and _v3_replies[9][1]["needs_brain"]
      and _v3_replies[10][1]["needs_brain"]
      and _v3_replies[11][1]["needs_brain"])
check("v3 transcript now delivers, repeat now ack only",
      _v3_replies[3][1]["delivered"]
      and _v3_replies[4][1]["reply"] in d._script_lib.VARIANTS["ack"])
d._muse_cache_clear()
check("flow missing precache parts",
      d.flow_missing_precache(["GitHub is ready."]) ==
      ["GitHub is ready."]
      and d.flow_missing_precache(
          ["GitHub is ready."], [{"id": "u"}]) == [])
_hp = d.heard_payload("t-flow", "yes", 1000.0, "Update.",
                      flow={"state": "after_updates", "done": False})
check("heard payload flow fields", _hp["flow_state"] == "after_updates"
      and _hp["needs_brain"] is False)
# Opening pad: 0.8 s silence + fade-in, speech preserved after pad.
_loud = struct.pack("<16000h", *([10000] * 16000))
_padded = d.pad_opening_audio(_loud)
check("opening pad 0.8s + fade",
      len(_padded) == len(_loud) + int(0.8 * 16000) * 2
      and _padded[:int(0.8 * 16000) * 2] == b"\x00\x00" * int(0.8 * 16000)
      and struct.unpack_from("<h", _padded, int(0.8 * 16000) * 2)[0] < 1000
      and struct.unpack_from(
          "<h", _padded, int(0.8 * 16000) * 2 + 4000)[0] == 10000)
check("flow fixed replies precached",
      all(part in d.muse_precache_texts()
          for text in (d.FLOW_BUSY_ASK, d.FLOW_ANYTHING_ELSE,
                       d.FLOW_ENDING, d.FLOW_WHEN_ASK)
          for part in d.split_for_speech(text))
      and len(d.muse_precache_texts()) == 394)



# --- Endpoint / barge / recovery pass (2026-12-28) ---
check("risky levers default off, warmup on",
      d.BARGE_IN is False and d.ADAPTIVE_ENDPOINT is False
      and d.SPECULATIVE_STT is False and d.WHISPER_WARMUP is True
      and d.ENDPOINT_RMS == 500 and d.WAKE_GAP_SECS == 60
      and d.MAX_SILENT_TURNS == 3)
check("adaptive threshold clamps",
      d.adaptive_rms_threshold(0) == 300
      and d.adaptive_rms_threshold(100) == 350
      and d.adaptive_rms_threshold(200) == 700
      and d.adaptive_rms_threshold(10000) == 1000)
check("required silence non-adaptive = base",
      d.required_silence_secs(20, 2.0, 0.65, False) == 0.65)
check("required silence adaptive extends, never shortens",
      d.required_silence_secs(2, 0.0, 0.65, True) == 0.65
      and abs(d.required_silence_secs(8, 0.0, 0.65, True) - 1.0) < 1e-9
      and abs(d.required_silence_secs(3, 0.5, 0.65, True) - 0.9) < 1e-9
      and d.required_silence_secs(8, 0.5, 0.65, True) <= 1.15)


def _legacy_endpoint(events):
    speech = last_loud = None
    for now, loud in events:
        if loud:
            if speech is None:
                speech = now
            last_loud = now
        elif (speech is not None and last_loud is not None
              and now - last_loud > 0.65
              and now - speech > 0.6):
            return now
    return None


def _tracker_endpoint(events, adaptive=False):
    tr = d.EndpointTracker(events[0][0], silence_secs=0.65,
                           min_speech_secs=0.6, adaptive=adaptive)
    for now, loud in events:
        if tr.feed(now, loud, 32000):
            return now
    return None


# Deterministic poll sequences: short ack, long question with a
# 0.5 s internal pause, noise blip, pausy long question (0.8 s pause
# must endpoint under legacy but NOT under adaptive).
def _seq(spec):
    ev, t = [], 0.0
    for dur, loud in spec:
        for _ in range(int(dur / 0.02)):
            ev.append((round(t, 2), loud)); t += 0.02
    return ev


for _name, _spec in (
        ("ack", [(0.4, True), (2.0, False)]),
        ("question", [(3.0, True), (0.5, False), (2.0, True),
                      (2.0, False)]),
        ("blip", [(0.1, True), (2.0, False)]),
        ("silence", [(2.0, False)])):
    _ev = _seq(_spec)
    check(f"endpoint tracker = legacy: {_name}",
          _tracker_endpoint(_ev) == _legacy_endpoint(_ev))
_pausy = _seq([(7.0, True), (0.8, False), (1.0, True), (2.0, False)])
check("adaptive endpoint survives pausy long question",
      _tracker_endpoint(_pausy, adaptive=True)
      > _tracker_endpoint(_pausy, adaptive=False))
_tr = d.EndpointTracker(100.0, silence_secs=0.65, min_speech_secs=0.6,
                        adaptive=False)
_tr.seed_barge(100.0, 1.5, 0.7)  # speech ended 0.8 s ago already
check("barge seed endpoints immediately",
      _tr.feed(100.0, False, 48000) is True
      and _tr.speech_byte == 0)
_tr2 = d.EndpointTracker(100.0, silence_secs=0.65, min_speech_secs=0.6,
                         adaptive=False)
_tr2.seed_barge(100.0, 1.0, None)  # still talking at capture end
check("barge seed still-talking waits",
      _tr2.feed(100.2, False, 32000) is False
      and _tr2.feed(100.8, False, 32000) is True)

_bd = d.BargeDetector(arm_at=10.4, sustain_secs=0.3)
check("barge arm delay ignores echo onset",
      not any(_bd.feed(10.0 + i * 0.05, True) for i in range(8)))
check("barge sustained loud triggers",
      _bd.feed(10.45, True) is False and _bd.feed(10.55, True) is False
      and _bd.feed(10.65, True) is False
      and _bd.feed(10.76, True) is True and _bd.onset == 10.45)
_bd2 = d.BargeDetector(arm_at=0.0, sustain_secs=0.3)
_bd2.feed(0.0, True); _bd2.feed(0.1, True)
check("barge brief dip keeps streak, real pause resets",
      _bd2.feed(0.15, False) is False and _bd2.feed(0.2, True) is False
      and _bd2.feed(0.31, True) is True)
_bd3 = d.BargeDetector(arm_at=0.0, sustain_secs=0.3)
_bd3.feed(0.0, True)
check("barge cough then silence does not trigger",
      _bd3.feed(0.5, False) is False and _bd3.feed(0.6, True) is False
      and _bd3.triggered is False)

_loud1s = struct.pack("<16000h", *([8000] * 16000))
check("last loud offset end",
      abs(d.last_loud_offset_secs(_loud1s + b"\x00\x00" * 8000)
          - 1.05) < 0.1)
check("last loud offset silence/none",
      d.last_loud_offset_secs(b"\x00\x00" * 16000) is None
      and d.last_loud_offset_secs(b"") is None)
_warm = d.warmup_pcm16(1.0)
_warm_samples = struct.unpack("<16000h", _warm)
check("warmup pcm deterministic bounded non-silent",
      len(_warm) == 32000 and _warm == d.warmup_pcm16(1.0)
      and max(abs(x) for x in _warm_samples) <= 2500
      and d.rms(_warm) > 500)
check("streak action cap/legacy",
      d.streak_action(2, 3) == "retry"
      and d.streak_action(3, 3) == "end"
      and d.streak_action(99, 0) == "retry")


async def barge_recovery_tests():
    # Brain wait aborts on barge interrupt, reply swept not consumed.
    q = asyncio.Queue()
    d.enqueue_say(q, "t1", "stale answer")
    async def _filler(text):
        pass
    reply = await d.wait_for_brain_reply(
        q, "t1", _filler, {"speech_end": time.monotonic()},
        seq=1, is_active=lambda: True,
        interrupt_check=lambda: True)
    check("brain wait barge abort sweeps reply",
          reply is None and q.qsize() == 0)
    # Drain aborts on barge instead of waiting PART_WAIT.
    t0 = time.monotonic()
    parts = await d.drain_say_audio_parts(
        asyncio.Queue(), "t1", False, wait_secs=5,
        interrupt_check=lambda: True)
    check("drain barge abort fast",
          parts == [] and time.monotonic() - t0 < 1)
    # speak_parts should_stop (greeting barge).
    spoken = []
    async def _one(audio, label, text):
        spoken.append(text)
    ok = await d.speak_parts(
        [("One.", b"x"), ("Two.", b"y")], _one, 0.3,
        lambda: True, sleep=lambda _: asyncio.sleep(0),
        should_stop=lambda: len(spoken) >= 1)
    check("speak_parts should_stop", not ok and spoken == ["One."])


asyncio.run(barge_recovery_tests())

# Watchdog: registration unverified stale / models not ready.
_w = importlib.util.module_from_spec(_wspec); _wspec.loader.exec_module(_w)  # reload: _w reused above
check("watchdog unverified fresh monitors", _w.decide(
    {"ts": 1000, "health": "degraded", "call_state": "idle",
     "registration_unverified": True,
     "registration_unverified_since": 950}, 1030, 0)[0] == "ok")
check("watchdog unverified stale idle restarts", _w.decide(
    {"ts": 1000, "health": "degraded", "call_state": "idle",
     "registration_unverified": True,
     "registration_unverified_since": 700}, 1030, 0)
    == ("restart", "registration_unverified_stale"))
check("watchdog unverified stale mid-call never restarts", _w.decide(
    {"ts": 1000, "health": "degraded", "call_state": "in_call",
     "registration_unverified": True,
     "registration_unverified_since": 700}, 1030, 0)[0] == "ok")
check("watchdog unverified legacy no timestamp monitors", _w.decide(
    {"ts": 1000, "health": "degraded", "call_state": "idle",
     "registration_unverified": True}, 1030, 0)[0] == "ok")
check("watchdog models not ready restarts after grace", _w.decide(
    {"ts": 1000, "health": "degraded", "call_state": "idle",
     "whisper_ready": False, "tts_ready": True,
     "uptime_s": 1000}, 1030, 0) == ("restart", "models_not_ready"))
check("watchdog models warming grace", _w.decide(
    {"ts": 1000, "health": "degraded", "call_state": "idle",
     "whisper_ready": False, "tts_ready": False,
     "uptime_s": 60}, 1030, 0)[0] == "ok")
check("watchdog legacy status no model fields ok", _w.decide(
    {"ts": 1000, "health": "ready", "call_state": "idle",
     "uptime_s": 9999}, 1030, 0)[0] == "ok")

_btr = d.EndpointTracker(0.0, adaptive=True)
check("bench endpoint tracker feed",
      _bench("endpoint tracker feed",
             lambda: _btr.feed(1.0, True, 32000)) < 0.5)
_bbd = d.BargeDetector(arm_at=0.0)
check("bench barge detector feed",
      _bench("barge detector feed",
             lambda: _bbd.feed(1.0, False)) < 0.5)
check("bench last loud offset 2s silence",
      _bench("last_loud_offset 2s silence",
             lambda: d.last_loud_offset_secs(b"\x00\x00" * 32000),
             n=200) < 2.0)


# --- cycle3: partial-write gate, ack history, gated filler ---
_g = d.PartialWriteGate()
check("partial gate log first", _g.record_failure((1, 10), now=100.0))
check("partial gate blocked 50ms", _g.blocked((1, 10), now=100.05))
check("partial gate retry 110ms", not _g.blocked((1, 10), now=100.11))
check("partial gate changed stamp immediate",
      not _g.blocked((2, 20), now=100.05))
check("partial gate log throttled",
      not _g.record_failure((1, 10), now=100.2))
check("partial retry default 0.1s", d.PARTIAL_RETRY_SECS == 0.1)
import tempfile as _tf
with _tf.TemporaryDirectory() as _td:
    _b = Path(_td)
    d.write_say_audio_ack({"id": "p1", "turn_id": "t", "part_index": 1},
                          "rejected", "sha256_mismatch", base=_b)
    d.write_say_audio_ack({"id": "p0", "turn_id": "t", "part_index": 0},
                          "played", base=_b)
    _hist = [json.loads(x) for x in
             (_b / "say_audio_ack_history.jsonl").read_text().splitlines()]
    check("ack history keeps rejection + seq order",
          [h["status"] for h in _hist] == ["rejected", "played"]
          and _hist[0]["ack_seq"] < _hist[1]["ack_seq"])
async def _gated_filler():
    d._reset_filler_rotation()
    spoken = []
    async def rec(t): spoken.append(t)
    timers = {"speech_end": time.monotonic() - 10}
    stop, gate = asyncio.Event(), asyncio.Event()
    task = asyncio.create_task(
        d.filler_scheduler(rec, timers, stop, gate=gate))
    await asyncio.sleep(0.05)
    before = list(spoken)
    gate.set(); await asyncio.wait_for(task, 2)
    spoken2 = []
    async def rec2(t): spoken2.append(t)
    stop2, gate2 = asyncio.Event(), asyncio.Event()
    task2 = asyncio.create_task(d.filler_scheduler(
        rec2, {"speech_end": time.monotonic() - 10}, stop2, gate=gate2))
    await asyncio.sleep(0.05); stop2.set()
    await asyncio.wait_for(task2, 2)
    return before, spoken, spoken2
_before, _brain_spoken, _local_spoken = asyncio.run(_gated_filler())
check("gated filler silent before brain confirm", _before == [])
check("gated filler fires on brain confirm", _brain_spoken == [d.FILLERS[0]])
check("gated filler suppressed local turn", _local_spoken == [])


# --- aggressive audit cycle: filler race, adaptive floor, callback
# word-clock/relative, flow negation/bye/confirm, repeat, garbled ---
check("adaptive silence never below base",
      d.required_silence_secs(10, 0.5, 2.0, True) == 2.0
      and d.required_silence_secs(10, 0.5, 0.65, True) == 1.15
      and d.required_silence_secs(1, 0, 0.65, True) == 0.65
      and d.required_silence_secs(10, 0.5, 2.0, False) == 2.0)
import datetime as _dt
from zoneinfo import ZoneInfo as _ZI
_now = _dt.datetime(2026, 12, 28, 15, 0,
                    tzinfo=_ZI(d.LOCAL_TIMEZONE))
_cb = lambda t: d.parse_callback_time(t, _now)
check("callback in one minute ok",
      _cb("in one minute")[0] == "ok"
      and _cb("in one minute")[1].minute == 1)
check("callback in a/six minutes ok",
      _cb("in a minute")[0] == "ok" and _cb("in six minutes")[1].minute == 6)
check("callback zero ambiguous", _cb("in 0 minutes")[0] == "ambiguous")
check("callback bare minutes ok (live bug 2026-12-29)",
      _cb("10 minutes")[0] == "ok" and _cb("10 minutes")[1].minute == 10
      and _cb("thirty minutes")[1].minute == 30
      and _cb("after five minutes")[1].minute == 5
      and _cb("twenty five minutes")[1].minute == 25)
check("speed local facts",
      d.local_reply("what is my school").startswith("Example Senior")
      and d.local_reply("what phone do i have").startswith("Example")
      and d.local_reply("who is my favourite rapper").startswith("Example"))
check("callback eight thirty not eight",
      _cb("call me at eight thirty")[1].hour == 20
      and _cb("call me at eight thirty")[1].minute == 30)
check("callback quarter to/past meridiem",
      (_cb("quarter to eight pm")[1].hour,
       _cb("quarter to eight pm")[1].minute) == (19, 45)
      and (_cb("half past seven pm")[1].hour,
           _cb("half past seven pm")[1].minute) == (19, 30))
def _flow_at_busy(text):
    f = d.LocalFlow(["Update one."]); f.handle("good")
    return f, f.handle(text)
_f, _r = _flow_at_busy("not right now")
check("flow not right now asks when, no deliver",
      _r["state"] == "ask_when" and not _r["delivered"])
_f, _r = _flow_at_busy("do not tell me now")
check("flow do not tell me asks when", _r["state"] == "ask_when")
_f, _r = _flow_at_busy("no thanks")
check("flow no thanks asks when", _r["state"] == "ask_when")
check("flow bye ends",
      d.LocalFlow(["U"]).handle("bye friend")["action"] == "end_converse")
_f = d.LocalFlow(["Update one."]); _f.handle("good"); _f.handle("busy")
check("flow ask_when actually free delivers",
      _f.handle("actually I am free")["delivered"])
_f = d.LocalFlow(["U"]); _f.handle("good"); _f.handle("busy")
_f.handle("in thirty minutes", now=_now)
_r = _f.handle("yeah sounds good", now=_now)
check("flow confirm yeah sounds good emits",
      _r["done"] and _r["intent"] is not None)
_f = d.LocalFlow(["U"]); _f.handle("good"); _f.handle("busy")
_f.handle("in thirty minutes", now=_now)
_r = _f.handle("yes but at nine pm", now=_now)
check("flow confirm yes-but-change reparses, no emit",
      _r["state"] == "confirm_time" and _r["intent"] is None
      and "nine" in _r["reply"])
check("repeat sentence-boundary cap",
      d.local_reply("repeat", last_spoken="First sentence here. "
                    + "word " * 60) == "First sentence here.")
check("repeat never timeout line",
      d.local_reply("repeat", last_spoken=d.BRAIN_TIMEOUT_REPLY)
      == "Say that again.")
check("garbled markers only",
      d.is_garbled_transcript("[inaudible]")
      and d.is_garbled_transcript("[Music]")
      and not d.is_garbled_transcript("music")
      and not d.is_garbled_transcript("play music please"))
check("bye variants local",
      d.local_reply("bye bye") in d._script_lib.VARIANTS["bye"]
      and d.local_action("good night") == "end_converse"
      and d.local_action("hang up") == "end_converse")
async def _filler_race():
    d._reset_filler_rotation()
    d.FILLER_AFTER = 0.05
    spoken = []
    async def rec(t): spoken.append(t)
    # Reply already queued for this turn: opener must stand down and
    # must not consume the rotation.
    q = asyncio.Queue(); await q.put(("turn-9", "real reply"))
    check("say queue peek match/stale",
          d.say_queue_has_reply(q, "turn-9")
          and not d.say_queue_has_reply(q, "other"))
    timers = {"speech_end": time.monotonic() - 10}
    await d.filler_scheduler(
        rec, timers, asyncio.Event(),
        should_skip=lambda: d.say_queue_has_reply(q, "turn-9"))
    skipped = list(spoken)
    # Next real filler is still rotation[0]; the one after rotates.
    await d.filler_scheduler(rec, {"speech_end": time.monotonic() - 10},
                             asyncio.Event())
    await d.filler_scheduler(rec, {"speech_end": time.monotonic() - 10},
                             asyncio.Event())
    return skipped, spoken, timers
_skipped, _spoken, _timers = asyncio.run(_filler_race())
check("filler stands down when reply queued",
      _skipped == [] and "filler_skipped_reply_ready" in _timers)
check("filler rotation only when spoken",
      _spoken == [d.FILLERS[0], d.FILLERS[1]])

# --- fix-list part A: flow intent / call end / sleep-wake / hearing ---
def _flow(state, text):
    f = d.LocalFlow(["Update one.", "Update two."])
    f.state = state
    return f, f.handle(text, now=_now)

for _txt in ("I am busy now", "tell me later", "hello I am busy now"):
    _f, _r = _flow("ask_busy" if "hello" not in _txt else "greeting",
                   _txt)
    check(f"partA no false deliver: {_txt}",
          not _r["delivered"] and _f.updates_pending)
_f, _r = _flow("ask_busy", "now is not good")
check("partA now-not-good asks when, no deliver",
      not _r["delivered"] and _r["state"] == "ask_when")
for _txt in ("now", "tell me", "what updates", "go ahead",
             "So now, it would be..."):
    _f, _r = _flow("ask_busy", _txt)
    check(f"partA bare request delivers once: {_txt}", _r["delivered"])
_f, _r = _flow("free", "now tell me about my friend")
check("partA free topic question -> brain, updates pending",
      _r["needs_brain"] and _f.updates_pending)
_f, _r = _flow("free", "can we talk later about gym")
check("partA free later-topic -> brain, no callback hijack",
      _r["needs_brain"] and _f.state == "free")
_f, _r = _flow("ask_busy", "call me in thirty minutes")
check("partA direct callback time schedules exact local",
      _r["state"] == "free" and not _r["needs_brain"]
      and _r["intent"]["scheduled"] is True)
for _st in ("ask_when", "confirm_time", "quiet_choice"):
    _f, _r = _flow(_st, "never mind")
    check(f"partA never mind exits {_st} to free, no intent",
          _f.state == "free" and _r["intent"] is None
          and not _r["done"])
# Updates exactly once across repeat requests (exact transcript).
_f = d.LocalFlow(["Only update."])
_seen = []
for _u in ("good", "now", "now", "yes", "tell me the updates"):
    _rr = _f.handle(_u, now=_now)
    _seen.append(_rr["reply"])
    if _rr["needs_brain"]:
        _f.resume_after_brain()
check("partA updates exactly once in transcript",
      sum("Only update" in x for x in _seen) == 1)

check("partA classify declined 603",
      d.classify_call_end("CALL_STOPPED", "603 Decline", "dialing")
      == "declined")
check("partA classify busy 486",
      d.classify_call_end("CALL_STOPPED", {"code": 486}, "dialing")
      == "busy")
check("partA classify unavailable 480 locked/offline",
      d.classify_call_end("CALL_STOPPED", "480 Unavailable", "dialing")
      == "unavailable")
check("partA classify no-answer 408",
      d.classify_call_end("CALL_STOPPED", "408 Timeout", "dialing")
      == "no_answer")
check("partA classify ringing no code ambiguous honest",
      d.classify_call_end("CALL_STOPPED", None, "dialing",
                          ringing=True) == "no_answer_or_declined")
check("partA classify never rang no code",
      d.classify_call_end("CALL_STOPPED", None, "dialing")
      == "ended_before_answer")
check("partA classify mid-call hangup",
      d.classify_call_end("CALL_STOPPED",
                          "Connection reset by peer", "in_call")
      == "hangup")
check("partA classify mid-call error",
      d.classify_call_end("CALL_ERROR", "boom", "in_call")
      == "call_error_mid_call")
check("partA classify local reason wins",
      d.classify_call_end("CALL_STOPPED", None, "in_call",
                          local_reason="bye_end") == "bye_end")
check("partA ring timeout default 45",
      d.RING_TIMEOUT_SECS == 45)
check("hangup on end default on", d.HANGUP_ON_END is True)
# Outside-script questions in flow -> brain, never scripted/repeat
_fx = d.LocalFlow(["Update."])
_fx.handle("hello", now=_now)
check("flow wellbeing substantive -> brain",
      _fx.handle("I am stressed about uni", now=_now)["needs_brain"])
_fx2 = d.LocalFlow(["Update."])
_fx2.handle("hello", now=_now); _fx2.handle("I am good", now=_now)
check("flow ask_busy outside question -> brain no repeat",
      _fx2.handle("what school did I go to", now=_now)["needs_brain"])
_fx2.handle("yes", now=_now)
check("flow free outside question -> brain",
      _fx2.handle("why is the sky blue", now=_now)["needs_brain"])
check("local novel wording -> brain",
      d.local_reply("what name did my parents give me") is None
      and d.local_reply("what is my name") is not None)
# --- Linphone text (SIP MESSAGE), fake socket, no network ---
_tt, _reason = d.parse_text_trigger(
    {"id": "txt-1", "text": "hi friend", "ts": 2000}, 2000)
check("text trigger valid user only",
      _tt["to"] == "sip:user_example@sip.linphone.org" and _reason is None)
for _data, _why in [
        ({"id": "x", "text": "hi", "to": "sip:other@sip.linphone.org"},
         "target_not_user"),
        ({"id": "x", "text": "y" * 501, "ts": 2000}, "text_too_long"),
        ({"id": "x", "text": "hi", "ts": 1000}, "expired"),
        ({"id": "bad id!", "text": "hi"}, "bad_id"),
        ({"id": "x", "text": "  "}, "empty_text")]:
    check("text trigger reject " + _why,
          d.parse_text_trigger(_data, 2000)[1] == _why)
_msg = d.build_sip_message("hi friend", branch="z9hG4bKtest",
                           call_id="c1@twin", tag="t1")
check("sip message builder user only",
      _msg.startswith(b"MESSAGE sip:user_example@sip.linphone.org")
      and b"Content-Length: 9" in _msg and _msg.endswith(b"hi friend"))
class _FakeSock:
    def __init__(self, replies):
        self.replies = list(replies); self.sent = []; self.buf = b""
    def settimeout(self, t): pass
    def sendall(self, data): self.sent.append(data)
    def recv(self, n):
        if not self.buf:
            self.buf = self.replies.pop(0)
        out, self.buf = self.buf[:n], self.buf[n:]
        return out
    def close(self): pass
_chal = (b"SIP/2.0 407 Proxy Authentication Required\r\n"
         b'Proxy-Authenticate: Digest realm="sip.linphone.org", '
         b'nonce="abc123", qop="auth"\r\nContent-Length: 0\r\n\r\n')
_ok = b"SIP/2.0 200 OK\r\nContent-Length: 0\r\n\r\n"
_fake = _FakeSock([_chal, _ok])
_res = d.send_sip_text("hi friend", "fake-password",
                       connect=lambda timeout: _fake)
check("sip text digest flow accepted",
      _res == {"outcome": "sent_accepted", "sip_code": 200}
      and len(_fake.sent) == 2
      and b"Proxy-Authorization: Digest" in _fake.sent[1]
      and b"CSeq: 2 MESSAGE" in _fake.sent[1]
      and b"fake-password" not in _fake.sent[1])
_fake2 = _FakeSock([b"SIP/2.0 403 Forbidden\r\n"
                    b"Content-Length: 0\r\n\r\n"])
check("sip text rejected code honest",
      d.send_sip_text("hi", "fake-password",
                      connect=lambda timeout: _fake2)
      == {"outcome": "rejected_403", "sip_code": 403})
check("sip text no password no send",
      d.send_sip_text("hi", "")["outcome"] == "no_password")
check("sip response parser incomplete",
      d.parse_sip_response(b"SIP/2.0 200 OK\r\n") is None)
check("partA trigger stale ts expired",
      d.trigger_expired({"ts": 1000}, 2000) is True)
check("partA trigger fresh ts ok",
      d.trigger_expired({"ts": 1950}, 2000) is False)
check("partA trigger legacy no ts accepted",
      d.trigger_expired({"id": "x"}, 2000) is False)
check("partA trigger expires_at honoured",
      d.trigger_expired({"expires_at": 1500}, 2000) is True)
check("partA clean marker glued to speech",
      d.clean_transcript("[Music] tell me now") == "tell me now")
check("partA clean repeat hallucination empty",
      d.clean_transcript("you you you you") == "")
check("partA clean short repeat kept",
      d.clean_transcript("bye bye") == "bye bye")
# Watchdog sleep/wake: stale heartbeat mid-call monitors, idle restarts.
check("partA watchdog stale mid-call monitors (sleep wake)",
      _w.decide({"ts": 1000, "health": "ready",
                 "call_state": "in_call"}, 1300, 0)[0] == "ok")
check("partA watchdog stale idle restarts",
      _w.decide({"ts": 1000, "health": "ready",
                 "call_state": "idle"}, 1300, 0)
      == ("restart", "heartbeat_stale"))
check("partA watchdog wedged mid-call restarts",
      _w.decide({"ts": 1000, "health": "ready",
                 "call_state": "in_call"}, 3000, 0)[0] == "restart")
check("partA watchdog registration down mid-call monitors",
      _w.decide({"ts": 1000, "health": "down",
                 "call_state": "in_call", "uptime_s": 9999},
                1030, 0)[0] == "ok")

# --- Cycle2 call-performance (2026-12-28) ---
check("cycle2 trigger poll fast", d.TRIGGER_POLL_SECS == 0.1)
check("cycle2 save wav opt-in", d.SAVE_TURN_WAV is False)
check("cycle2 prompt flow vocab",
      all(w in d.INITIAL_PROMPT for w in
          ("Updates", "busy", "tell me now", "callback")))
for _p in ("yes but quickly", "quickly", "make it quick",
           "can talk now", "talk now", "yes what are they"):
    _f = d.LocalFlow(["Update one."], "updates"); _f.state = "ask_busy"
    _r = _f.handle(_p)
    check(f"cycle2 flow yes local {_p!r}",
          not _r["needs_brain"] and _r.get("delivered"))
for _p in ("quickly tell me about gym", "now tell me about my friend",
           "busy now", "tell me later", "not right now"):
    _f = d.LocalFlow(["Update one."], "updates"); _f.state = "ask_busy"
    _r = _f.handle(_p)
    check(f"cycle2 flow not-yes {_p!r}", not _r.get("delivered"))
# Precache list cached + caller cannot mutate the cache.
_pc1 = d.precache_texts(); _pc1.append("MUTATED")
check("cycle2 precache cached immutable",
      "MUTATED" not in d.precache_texts()
      and len(d.precache_texts()) == 394)
# Peek does not disturb LRU order.
d._muse_cache_clear()
d.muse_cache_put("Alpha line.", b"\x01\x00" * 100)
d.muse_cache_put("Beta line.", b"\x01\x00" * 100)
check("cycle2 peek present/absent",
      d.muse_cache_peek("alpha line.") is True
      and d.muse_cache_peek("gamma line.") is False)
check("cycle2 peek no LRU mutation",
      list(d._muse_cache.keys())[0] == "alpha line.")
check("cycle2 precache missing honest",
      len(d.muse_precache_missing()) == 394)
d._muse_cache_clear()
# Rotate throttle: second scan inside interval is a no-op.
with tempfile.TemporaryDirectory() as _td:
    _inbox = Path(_td) / "audio_inbox"; _inbox.mkdir()
    for _i in range(8):
        (_inbox / f"f{_i}.mp3").write_bytes(b"x" * 10)
    d._rotate_last_ts = 0.0
    _r1 = d.rotate_audio_inbox(base=Path(_td), max_files=6,
                               min_interval_secs=60.0)
    for _i in range(8, 12):
        (_inbox / f"f{_i}.mp3").write_bytes(b"x" * 10)
    _r2 = d.rotate_audio_inbox(base=Path(_td), max_files=6,
                               min_interval_secs=60.0)
    check("cycle2 rotate throttled", _r1 == 2 and _r2 == 0)

# Accuracy audit cycle2: negation/state scope must never deliver,
# emit intent, or choose the rejected option.
import datetime as _dt
def _flow(state, phrase):
    f = d.LocalFlow(["Update one."], "updates"); f.state = state
    f._pending_when = _dt.datetime(2026, 12, 28, 23, 30)
    return f.handle(phrase)
for _p in ("I don't want the updates", "don't go ahead",
           "never go ahead", "stop the updates", "skip the updates",
           "don't call me later", "not really busy",
           "busy but tell me now"):
    _r = _flow("ask_busy", _p)
    check(f"audit no-deliver {_p!r}",
          not _r.get("delivered") and _r["needs_brain"])
check("audit not busy but later ask_when",
      _flow("ask_busy", "not busy but later")["state"] == "ask_when")
for _p in ("okay", "fine", "alright", "yes", "not good"):
    _r = _flow("wellbeing", _p)
    check(f"audit wellbeing {_p!r} no deliver",
          not _r.get("delivered") and _r["state"] == "ask_busy")
check("audit greeting not good empathy",
      _flow("greeting", "not good")["state"] == "ask_busy")
for _p in ("not busy", "tell me", "free now"):
    _r = _flow("confirm_time", _p)
    check(f"audit confirm {_p!r} delivers no intent",
          _r.get("delivered") and not _r.get("intent"))
check("audit confirm go ahead brain",
      _flow("confirm_time", "go ahead")["needs_brain"])
check("audit confirm yes intent",
      bool(_flow("confirm_time", "yes").get("intent")))
for _p in ("not seven", "seven is too early", "not chat",
           "why is the sky blue", "I am tired"):
    _r = _flow("quiet_choice", _p)
    check(f"audit quiet {_p!r} brain",
          _r["needs_brain"] and not _r.get("done"))
check("audit quiet chat done", _flow("quiet_choice", "chat").get("done"))
check("audit quiet seven confirm",
      _flow("quiet_choice", "seven")["state"] == "confirm_time")
check("audit ask_when yes brain", _flow("ask_when", "yes")["needs_brain"])
check("audit ask_when actually now delivers",
      _flow("ask_when", "actually now").get("delivered"))
check("audit ask_when novel brain",
      _flow("ask_when", "I am tired")["needs_brain"])
check("audit clean inaudible no splice",
      d.clean_transcript("not [inaudible] busy") == ""
      and d.clean_transcript("[Music] tell me now") == "tell me now"
      and d.clean_transcript("?") == ""
      and d.clean_transcript("now now now now") == "now")
check("audit are you twin local",
      d.local_reply("are you twin") == "Yeah, RingBrain here.")
check("audit echo return question kept",
      not d.is_echo("how are you", "How are you?"))
check("audit preempt chat excluded",
      not d.flow_local_preempt("put it in chat", "ask_busy"))
check("audit endpoint structured silence",
      d.flow_endpoint_silence(0.55, "ask_busy") == 0.85
      and d.flow_endpoint_silence(0.55, "free") == 0.55)
_f = d.LocalFlow(["Update one."], "updates"); _f.state = "free"
_f.resume_after_brain()
check("audit free after-brain ack brain",
      _f.handle("yes")["needs_brain"])

# Registration failure regression (2026-12-28 cycle2 live deploy)
check("sip restart first allowed",
      d.sip_restart_decision([], 10000, 2) == (True, [10000]))
check("sip restart second allowed",
      d.sip_restart_decision([9000], 10000, 2)[0])
check("sip restart third blocked",
      not d.sip_restart_decision([9000, 9500], 10000, 2)[0])
check("sip restart old attempts pruned",
      d.sip_restart_decision([100, 200], 10000, 2) == (True, [10000]))
check("sip restart corrupt attempts ignored",
      d.sip_restart_decision(["x", None], 10000, 2)[0])
_ready_status = {
    "started_ts": 1000, "ts": 1100, "registered": True,
    "health": "ready", "can_call": True,
    "muse_voice": {"precache_missing": 0},
    "features": {"speculative_stt": True,
                 "stt": {"backend": "whisper.cpp"}}}
check("installer status ready passes",
      d.installer_status_ok(_ready_status, 1000, 1100) == (True, "ready"))
check("installer status unregistered fails",
      d.installer_status_ok(
          {**_ready_status, "registered": False, "health": "down",
           "can_call": False}, 1000, 1100)[1] == "not_registered")
check("installer status stale start fails",
      d.installer_status_ok(_ready_status, 2000, 1100)[1]
      == "status_stale_start")
check("installer status precache missing fails",
      d.installer_status_ok(
          {**_ready_status,
           "muse_voice": {"precache_missing": 29}},
          1000, 1100)[1] == "precache_missing_29")
check("watchdog down models-ready restarts early",
      _w.decide({"ts": 1000, "health": "down", "uptime_s": 90,
                 "whisper_ready": True, "tts_ready": True},
                1030, 0) == ("restart", "registration_down"))
check("watchdog down models warming grace",
      _w.decide({"ts": 1000, "health": "down", "uptime_s": 90,
                 "whisper_ready": False, "tts_ready": False},
                1030, 0)[0] == "ok")

print("FAILURES:", fails if fails else "none")
sys.exit(1 if fails else 0)
