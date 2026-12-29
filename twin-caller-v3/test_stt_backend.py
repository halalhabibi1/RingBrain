"""Fake-backend tests: no model, no network, no Mac."""
import sys, threading, time

try:
    import numpy  # noqa: F401
except ImportError as exc:
    raise SystemExit(
        "test_stt_backend.py requires NumPy; install it with "
        "`python3 -m pip install numpy`") from exc

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from stt_backend import (STTConfig, STTEngine, detect_profile,
                         clean_text, PROFILES)

class Seg:
    def __init__(self, t): self.text = t
class FakeCpp:
    def __init__(self, target, **kw): self.target, self.kw = target, kw
    def system_info(self): return "COREML = 1 | METAL = 1"
    def transcribe(self, data, **kw):
        assert data.dtype.name == "float32" and len(data) == 1600
        return [Seg(" what's my "), Seg("school? ")]
class FakeCppBoom(FakeCpp):
    def transcribe(self, data, **kw): raise RuntimeError("metal boom")
class FakeFaster:
    def __init__(self, model, **kw): self.model = model
    def transcribe(self, data, **kw):
        assert kw["temperature"] == 0.0 and kw["beam_size"] == 1
        return [Seg("fallback answer")], None

pcm = b"\x01\x00" * 1600
fails = []
def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond: fails.append(name)

# profiles: any Mac
check("slow <8GB", detect_profile(4, False)[0] == "slow")
check("balanced M1 8GB base.en+spec",
      detect_profile(8, True) == ("balanced", PROFILES["balanced"])
      and PROFILES["balanced"]["model"] == "base.en"
      and PROFILES["balanced"]["speculative"])
check("fast 16GB small.en", detect_profile(16, True)[0] == "fast"
      and PROFILES["fast"]["model"] == "small.en")
check("intel 16GB not fast", detect_profile(16, False)[0] == "balanced")

cfg = STTConfig.from_env({"TWIN_MAC_PROFILE": "balanced"})
check("env balanced speculative 0.30",
      cfg.speculative and cfg.speculative_after == 0.30
      and cfg.silence_secs == 0.55)

# whisper.cpp preferred, speculative path = same call
eng = STTEngine(cfg, cpp_factory=FakeCpp, faster_factory=FakeFaster,
                log=lambda *a: None)
check("cpp preferred", eng.backend.name == "whisper.cpp")
check("cpp transcribe+clean",
      eng.transcribe_pcm16(pcm) == "what's my school?")
check("info coreml/system", "COREML" in eng.info["system_info"])

# missing pywhispercpp/model -> faster fallback at load
def missing(*a, **k): raise ImportError("no pywhispercpp")
eng2 = STTEngine(cfg, cpp_factory=missing, faster_factory=FakeFaster,
                 log=lambda *a: None)
check("load fallback", eng2.backend.name == "faster-whisper"
      and "no pywhispercpp" in eng2.fallback_reason
      and eng2.transcribe_pcm16(pcm) == "fallback answer")

# runtime cpp failure -> swap once, retry same turn
eng3 = STTEngine(cfg, cpp_factory=FakeCppBoom,
                 faster_factory=FakeFaster, log=lambda *a: None)
check("runtime fallback retries turn",
      eng3.transcribe_pcm16(pcm) == "fallback answer"
      and eng3.backend.name == "faster-whisper")

# backend=faster skips cpp entirely
cfg_f = STTConfig(backend="faster")
eng4 = STTEngine(cfg_f, cpp_factory=FakeCpp, faster_factory=FakeFaster,
                 log=lambda *a: None)
check("forced faster", eng4.backend.name == "faster-whisper")

# serialisation: speculative + real never overlap
class SlowCpp(FakeCpp):
    active = peak = 0
    def transcribe(self, data, **kw):
        SlowCpp.active += 1
        SlowCpp.peak = max(SlowCpp.peak, SlowCpp.active)
        time.sleep(0.05); SlowCpp.active -= 1
        return [Seg("ok")]
eng5 = STTEngine(cfg, cpp_factory=SlowCpp, faster_factory=FakeFaster,
                 log=lambda *a: None)
ts = [threading.Thread(target=eng5.transcribe_pcm16, args=(pcm,))
      for _ in range(4)]
[t.start() for t in ts]; [t.join() for t in ts]
check("speculative/real serialised", SlowCpp.peak == 1)

check("blank audio cleaned", clean_text("[BLANK_AUDIO]") == "")
cfg_off = STTConfig.from_env({"TWIN_SPECULATIVE_STT": "0",
                              "TWIN_MAC_PROFILE": "balanced"})
check("env speculative off wins over profile", not cfg_off.speculative)
cfg_on = STTConfig.from_env({"TWIN_SPECULATIVE_STT": "1",
                             "TWIN_SPECULATIVE_AFTER": "0.30",
                             "TWIN_MAC_PROFILE": "slow"})
check("env speculative on wins over slow profile",
      cfg_on.speculative and cfg_on.speculative_after == 0.30)
print("SPECULATIVE_TRUTH PASS")

# --- fix-list part A: env safety / hearing cleanup / kwargs ladder ---
cfg_bad = STTConfig.from_env({
    "TWIN_MAC_PROFILE": "balanced", "TWIN_STT_THREADS": "lots",
    "TWIN_WHISPER_BEAM": "x", "TWIN_SPECULATIVE_AFTER": "soon",
    "TWIN_SILENCE_SECS": "nan", "TWIN_STT_BACKEND": "bogus",
    "TWIN_WHISPER_VAD": "yes"})
check("partA garbage env falls back, never crashes",
      cfg_bad.threads == 4 and cfg_bad.beam == 1
      and cfg_bad.speculative_after == 0.30
      and cfg_bad.silence_secs == 0.55
      and cfg_bad.backend == "auto" and cfg_bad.vad is True)
cfg_clamp = STTConfig.from_env({
    "TWIN_MAC_PROFILE": "balanced", "TWIN_STT_THREADS": "99",
    "TWIN_SILENCE_SECS": "0.01", "TWIN_SPECULATIVE_AFTER": "9"})
check("partA env clamped",
      cfg_clamp.threads == 16 and cfg_clamp.silence_secs == 0.35
      and abs(cfg_clamp.speculative_after - 0.2) < 1e-9)  # < silence
check("partA clean marker glued",
      clean_text("[Music] tell me now") == "tell me now")
check("partA clean blank marker empty",
      clean_text("[BLANK_AUDIO]") == "")
check("partA clean repeat hallucination empty",
      clean_text("you you you you") == "")

class SegConf:
    def __init__(self, t, ns, lp):
        self.text, self.no_speech_prob, self.avg_logprob = t, ns, lp
class FakeFasterConf(FakeFaster):
    def transcribe(self, data, **kw):
        return [SegConf("real words", 0.1, -0.3),
                SegConf("hallucinated", 0.9, -2.0)], None
eng_conf = STTEngine(cfg, cpp_factory=missing,
                     faster_factory=FakeFasterConf,
                     log=lambda *a: None)
check("partA low-confidence segment dropped",
      eng_conf.transcribe_pcm16(pcm) == "real words")

class FakeCppOld(FakeCpp):
    # Old pywhispercpp: rejects temperature, accepts language+prompt.
    def transcribe(self, data, **kw):
        if "temperature" in kw:
            raise TypeError("unknown param temperature")
        self.seen_kw = kw
        return [Seg("ladder ok")]
eng_old = STTEngine(cfg, cpp_factory=FakeCppOld,
                    faster_factory=FakeFaster, log=lambda *a: None)
check("partA cpp kwargs ladder keeps language",
      eng_old.transcribe_pcm16(pcm) == "ladder ok"
      and eng_old.backend.model.seen_kw.get("language") == "en")

print("FAILURES", fails or "none")
sys.exit(1 if fails else 0)

