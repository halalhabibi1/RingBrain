#!/usr/bin/env python3
"""Offline voice check: synth the greeting through the v2 Kokoro +
anti-aliased resample path and write voice_sample.wav (16 kHz mono).
No SIP, no call. Run on the owner's Mac in twin-caller folder:
  .venv/bin/python make_voice_sample.py
Then play voice_sample.wav and listen: garbled/harsh = fix before any call.
"""
import importlib.util
import math
import struct
import wave
from pathlib import Path

HERE = Path(__file__).parent
# Before deploy v2 sits beside v1 as daemon_v2.py; prefer it so the sample
# really tests the new resample path, not the running v1 daemon.py.
_src = HERE / "daemon_v2.py"
if not _src.exists():
    _src = HERE / "daemon.py"
print("VOICE_SAMPLE source:", _src.name)
spec = importlib.util.spec_from_file_location("daemon_v2", _src)
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)

TEXT = "Yo, RingBrain here. I fixed my voice. Ask me something."
audio = d._kokoro_pcm16(d.pronounce(TEXT))  # Kokoro only, no Daniel fallback
out = HERE / "voice_sample.wav"
with wave.open(str(out), "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(d.SR)
    w.writeframes(audio)
samples = struct.unpack("<%dh" % (len(audio) // 2), audio)
rms = math.sqrt(sum(x * x for x in samples) / max(len(samples), 1))
print(f"VOICE_SAMPLE {out} {len(audio)/2/d.SR:.2f}s rms={rms:.0f} "
      f"peak={max(abs(x) for x in samples)}")
