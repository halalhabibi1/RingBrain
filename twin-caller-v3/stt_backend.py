"""Twin caller v3 STT backend abstraction (original code).

Both speed levers together:
- speculative STT stays in daemon endpoint loop (starts decode at
  0.30 s silence, discards if speech resumes); it calls the same
  transcribe_pcm16() whatever backend is active, so it is
  backend-agnostic.
- whisper.cpp via pywhispercpp (MIT) preferred on Mac: Metal on
  Apple Silicon by default in ggml builds, CoreML/ANE encoder when
  built WHISPER_COREML=1 and ggml-<model>-encoder.mlmodelc sits
  beside ggml-<model>.bin. Intel Macs: CPU/Accelerate path.
- faster-whisper (MIT) proven fallback if pywhispercpp missing,
  model missing, load fails, or first decode errors.

No network at inference. Model download is installer-only.
"""
from __future__ import annotations
import os, platform, subprocess, threading
from dataclasses import dataclass, field
from pathlib import Path

@dataclass
class STTConfig:
    backend: str = "auto"          # auto|whispercpp|faster
    model: str = "base.en"         # tiny.en|base.en|small.en
    model_dir: str = ""            # dir holding ggml-<model>.bin
    threads: int = 4
    beam: int = 1
    language: str = "en"
    initial_prompt: str = ""
    vad: bool = True               # faster-whisper only; cpp relies on trim
    profile: str = "balanced"
    speculative: bool = True
    speculative_after: float = 0.30
    silence_secs: float = 0.55

    @classmethod
    def from_env(cls, env=None):
        # Safe parse + clamp everything: a garbage plist env value
        # must never crash prewarm into the slow fallback path
        # (part A: int()/float() here raised on any typo).
        e = os.environ if env is None else env
        prof = str(e.get("TWIN_MAC_PROFILE", "")).strip().lower()
        if prof not in ("slow", "balanced", "fast"):
            prof, auto = detect_profile()
        else:
            auto = PROFILES[prof]
        backend = str(e.get("TWIN_STT_BACKEND", "auto")).strip().lower()
        if backend not in ("auto", "whispercpp", "faster"):
            backend = "auto"
        model = str(e.get("TWIN_STT_MODEL", auto["model"])).strip() \
            or auto["model"]
        cfg = cls(
            backend=backend,
            model=model,
            model_dir=str(e.get("TWIN_STT_MODEL_DIR", "")),
            threads=_env_int(e, "TWIN_STT_THREADS", auto["threads"],
                             1, 16),
            beam=_env_int(e, "TWIN_WHISPER_BEAM", 1, 1, 5),
            vad=_env_bool(e, "TWIN_WHISPER_VAD", True),
            profile=prof,
            speculative=_env_bool(e, "TWIN_SPECULATIVE_STT",
                                  auto["speculative"]),
            speculative_after=_env_float(
                e, "TWIN_SPECULATIVE_AFTER",
                auto["speculative_after"], 0.15, 2.0),
            silence_secs=_env_float(e, "TWIN_SILENCE_SECS",
                                    auto["silence"], 0.35, 1.0),
        )
        # speculative_after >= silence silently disables speculative
        # while status says True: clamp below silence.
        if cfg.speculative_after >= cfg.silence_secs:
            object.__setattr__(cfg, "speculative_after",
                               max(0.15, cfg.silence_secs - 0.15))
        return cfg

def _env_int(e, name, default, lo, hi):
    try:
        return min(max(int(str(e.get(name, default)).strip()), lo), hi)
    except (TypeError, ValueError):
        return default

def _env_float(e, name, default, lo, hi):
    try:
        v = float(str(e.get(name, default)).strip())
    except (TypeError, ValueError):
        return default
    if v != v or v in (float("inf"), float("-inf")):
        return default
    return min(max(v, lo), hi)

def _env_bool(e, name, default):
    raw = e.get(name)
    if raw is None or not str(raw).strip():
        return default
    v = str(raw).strip().lower()
    if v in ("1", "yes", "true", "on"):
        return True
    if v in ("0", "no", "false", "off"):
        return False
    return default

PROFILES = {
    # any Mac: <8GB or old Intel
    "slow":     dict(model="tiny.en", threads=2, speculative=False,
                     speculative_after=0.35, silence=0.75),
    # User: M1 8GB
    "balanced": dict(model="base.en", threads=4, speculative=True,
                     speculative_after=0.30, silence=0.55),
    # 16GB+ Apple Silicon: accuracy headroom, still beam1
    "fast":     dict(model="small.en", threads=6, speculative=True,
                     speculative_after=0.25, silence=0.45),
}

def detect_profile(ram_gb=None, apple_silicon=None):
    if apple_silicon is None:
        apple_silicon = platform.machine() in ("arm64", "aarch64")
    if ram_gb is None:
        ram_gb = 8
        try:  # macOS only; harmless elsewhere
            out = subprocess.check_output(
                ["sysctl", "-n", "hw.memsize"], text=True, timeout=2)
            ram_gb = int(out.strip()) / 2**30
        except Exception:
            pass
    if apple_silicon and ram_gb >= 16:
        name = "fast"
    elif ram_gb >= 8:
        name = "balanced"
    else:
        name = "slow"
    return name, PROFILES[name]

def pcm16_to_float32(audio: bytes):
    import numpy as np
    return (np.frombuffer(audio[:len(audio)//2*2], dtype=np.int16)
            .astype(np.float32) / 32768.0)

import re as _re
_MARKER = _re.compile(r"[\[(][^\])]{1,40}[\])]")

def clean_text(text: str) -> str:
    # Markers anywhere ("[Music] tell me now"), not only whole-text:
    # glued markers used to reach flow classification verbatim.
    t = " ".join(_MARKER.sub(" ", text or "").split()).strip()
    if t.upper() in ("BLANK_AUDIO", "SILENCE", "MUSIC", "INAUDIBLE"):
        return ""
    words = t.lower().strip(".").split()
    if len(words) >= 4 and len(set(words)) == 1:
        return ""  # repeat hallucination on noise, not speech
    return t

def _segment_ok(seg) -> bool:
    """Drop likely-hallucinated segments using faster-whisper
    metadata when present (standard Whisper thresholds). Segments
    without metadata (whisper.cpp, fakes) always pass."""
    no_speech = getattr(seg, "no_speech_prob", None)
    logprob = getattr(seg, "avg_logprob", None)
    if isinstance(no_speech, (int, float)) \
            and isinstance(logprob, (int, float)):
        return not (no_speech > 0.6 and logprob < -1.0)
    return True

class FasterWhisperBackend:
    name = "faster-whisper"
    def __init__(self, cfg: STTConfig, model_factory=None):
        self.cfg = cfg
        if model_factory is None:
            from faster_whisper import WhisperModel as model_factory
        # faster-whisper names: base.en ok; strip nothing
        try:
            self.model = model_factory(
                cfg.model, device="cpu", compute_type="int8",
                cpu_threads=cfg.threads, num_workers=1)
        except TypeError:
            self.model = model_factory(cfg.model, device="cpu",
                                       compute_type="int8")
        self.info = {"backend": self.name, "model": cfg.model,
                     "device": "cpu-int8"}
    def transcribe_pcm16(self, audio: bytes, vad_filter=None) -> str:
        data = pcm16_to_float32(audio)
        segs, _ = self.model.transcribe(
            data, language=self.cfg.language,
            vad_filter=self.cfg.vad if vad_filter is None else vad_filter,
            initial_prompt=self.cfg.initial_prompt or None,
            beam_size=self.cfg.beam, best_of=1, temperature=0.0,
            condition_on_previous_text=False, without_timestamps=True)
        return clean_text(" ".join(s.text.strip() for s in segs
                                   if _segment_ok(s)))

class WhisperCppBackend:
    name = "whisper.cpp"
    def __init__(self, cfg: STTConfig, model_factory=None):
        self.cfg = cfg
        target = cfg.model
        coreml = False
        if cfg.model_dir:
            p = Path(cfg.model_dir) / f"ggml-{cfg.model}.bin"
            if not p.is_file():
                raise FileNotFoundError(f"missing {p}")
            target = str(p)
            coreml = (Path(cfg.model_dir) /
                      f"ggml-{cfg.model}-encoder.mlmodelc").is_dir()
        if model_factory is None:
            from pywhispercpp.model import Model as model_factory
        self.model = model_factory(
            target, n_threads=cfg.threads,
            print_realtime=False, print_progress=False)
        sysinfo = ""
        try:
            sysinfo = str(self.model.system_info())
        except Exception:
            pass
        self.info = {"backend": self.name, "model": cfg.model,
                     "threads": cfg.threads, "coreml_encoder": coreml,
                     "system_info": sysinfo[:300]}
    def transcribe_pcm16(self, audio: bytes, vad_filter=None) -> str:
        data = pcm16_to_float32(audio)
        # temperature=0 pinned like faster-whisper: sampling decode
        # is slower and less accurate on short call utterances.
        # Kwarg ladder: an older pywhispercpp rejecting one param
        # must not lose language+prompt all at once (old code fell
        # straight to bare transcribe(data)).
        full = {"language": self.cfg.language, "temperature": 0.0}
        if self.cfg.initial_prompt:
            full["initial_prompt"] = self.cfg.initial_prompt
        ladder = [full,
                  {k: v for k, v in full.items()
                   if k != "temperature"},
                  {"language": self.cfg.language},
                  {}]
        segs = None
        for kwargs in ladder:
            try:
                segs = self.model.transcribe(data, **kwargs)
                break
            except TypeError:
                continue
        if segs is None:
            raise TypeError("whisper.cpp transcribe rejected all kwargs")
        return clean_text(" ".join(s.text.strip() for s in segs
                                   if _segment_ok(s)))

class STTEngine:
    """Serialised engine with one-time runtime fallback.

    Speculative decode + real decode share the lock: a discarded
    speculative thread can never race the real one (same invariant
    as v2 daemon _stt_lock). If whisper.cpp errors on first real
    decode, swap to faster-whisper once and retry that turn.
    """
    def __init__(self, cfg: STTConfig, cpp_factory=None,
                 faster_factory=None, log=print):
        self.cfg, self.log = cfg, log
        self.lock = threading.Lock()
        self.backend, self.fallback_reason = None, ""
        self._cpp_factory, self._faster_factory = cpp_factory, faster_factory
        order = (["whispercpp", "faster"] if cfg.backend in ("auto", "whispercpp")
                 else ["faster"])
        errors = []
        for kind in order:
            try:
                self.backend = (WhisperCppBackend(cfg, cpp_factory)
                                if kind == "whispercpp"
                                else FasterWhisperBackend(cfg, faster_factory))
                break
            except Exception as e:
                errors.append(f"{kind}: {e!r}")
        if self.backend is None:
            raise RuntimeError("no STT backend: " + "; ".join(errors))
        if errors:
            self.fallback_reason = "; ".join(errors)
            log("STT_FALLBACK", self.fallback_reason,
                "using", self.backend.name)
        log("STT_READY", self.backend.info,
            "speculative", cfg.speculative, cfg.speculative_after)
    @property
    def info(self):
        return {**self.backend.info, "profile": self.cfg.profile,
                "speculative": self.cfg.speculative,
                "fallback_reason": self.fallback_reason}
    def transcribe_pcm16(self, audio: bytes, vad_filter=None) -> str:
        with self.lock:
            try:
                return self.backend.transcribe_pcm16(audio, vad_filter)
            except Exception as e:
                if self.backend.name != "whisper.cpp":
                    raise
                self.log("STT_RUNTIME_FALLBACK", repr(e))
                self.fallback_reason = f"runtime: {e!r}"
                self.backend = FasterWhisperBackend(
                    self.cfg, self._faster_factory)
                return self.backend.transcribe_pcm16(audio, vad_filter)
