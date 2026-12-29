#!/bin/bash
# Twin caller v3: BOTH speculative STT + whisper.cpp (pywhispercpp).
# Run ONLY when User agrees. One command; no call placed.
#   /bin/bash ~/Desktop/twin-caller/install_v3_whispercpp.sh
# Optional CoreML/ANE phase (source build, slower, needs Xcode CLT):
#   /bin/bash ~/Desktop/twin-caller/install_v3_whispercpp.sh --coreml
# Default: prebuilt wheel (ggml Metal on Apple Silicon, CPU/Accelerate
# on Intel) + ggml model. faster-whisper stays installed as fallback.
set -e
DIR=/Users/YOUR_USERNAME/Desktop/twin-caller
PY=$DIR/.venv/bin/python
PLIST=/Users/YOUR_USERNAME/Library/LaunchAgents/com.twin.caller.plist
MODEL=${TWIN_STT_MODEL:-base.en}   # small.en on 16GB+ (set env first)
case "$MODEL" in tiny.en|base.en|small.en) ;;
  *) echo "MODEL not allowed on 8GB M1: $MODEL"; exit 1;; esac
MODELS=$DIR/models
STAMP=$(/bin/date +%Y%m%d-%H%M%S)
UID_NUM=$(/usr/bin/id -u)
COREML=0; [ "$1" = "--coreml" ] && COREML=1

[ -x "$PY" ] || { echo "FAIL no venv python"; exit 1; }
[ -s "$DIR/stt_backend.py" ] || { echo "FAIL stt_backend.py not copied"; exit 1; }
"$PY" -m py_compile "$DIR/daemon.py" "$DIR/stt_backend.py" "$DIR/script_library.py"
# Precache bundle (Muse-voice lines): unzip into audio_inbox if present.
if [ -s "$DIR/muse_precache.zip" ]; then
  /bin/mkdir -p "$DIR/audio_inbox"
  /usr/bin/unzip -o -q "$DIR/muse_precache.zip" -d "$DIR/audio_inbox"
  echo "PRECACHE_UNZIPPED $(/bin/ls "$DIR/audio_inbox"/*.precache.json 2>/dev/null | /usr/bin/wc -l | /usr/bin/tr -d ' ') manifests"
fi
echo "PREFLIGHT_OK model=$MODEL coreml=$COREML"

# 1) Install pywhispercpp into existing venv (MIT). Wheel first.
# Skip pip entirely when already importable: every redeploy paid
# ensurepip + pip resolve/network check for zero change.
if [ "$COREML" = "1" ]; then
  "$PY" -m ensurepip --upgrade || true
  WHISPER_COREML=1 "$PY" -m pip install --force-reinstall --no-cache-dir \
    "git+https://github.com/absadiki/pywhispercpp"
elif "$PY" -c "import pywhispercpp" 2>/dev/null; then
  echo "PYWHISPERCPP already installed, skipping pip"
else
  "$PY" -m ensurepip --upgrade || true
  "$PY" -m pip install pywhispercpp
fi

# 2) Model file (one-time download; inference offline after).
/bin/mkdir -p "$MODELS"
if [ ! -s "$MODELS/ggml-$MODEL.bin" ]; then
  /usr/bin/curl -L --fail -o "$MODELS/ggml-$MODEL.bin.part" \
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-$MODEL.bin"
  /bin/mv "$MODELS/ggml-$MODEL.bin.part" "$MODELS/ggml-$MODEL.bin"
fi
# CoreML encoder (optional): generate once; heavy deps, Apple Silicon.
if [ "$COREML" = "1" ] && [ ! -d "$MODELS/ggml-$MODEL-encoder.mlmodelc" ]; then
  echo "COREML_ENCODER missing: generate per whisper.cpp README"
  echo "  pip install ane_transformers openai-whisper coremltools"
  echo "  ./models/generate-coreml-model.sh $MODEL  (in whisper.cpp clone)"
  echo "Continuing Metal-only; daemon reports coreml_encoder=false."
fi

# 3) Smoke test BEFORE touching LaunchAgent: load + 1s silence decode.
"$PY" - <<PYEOF
import sys; sys.path.insert(0, "$DIR")
import stt_backend
cfg = stt_backend.STTConfig(backend="whispercpp", model="$MODEL",
                            model_dir="$MODELS")
eng = stt_backend.STTEngine(cfg)
print("SMOKE", eng.info)
print("SMOKE_TEXT", repr(eng.transcribe_pcm16(b"\\x00\\x00" * 16000)))
assert eng.backend.name == "whisper.cpp", eng.info
PYEOF

# 4) Backup plist, set v3 env (both levers), restart, verify, rollback.
[ -f "$PLIST" ] && /bin/cp -n "$PLIST" "$PLIST.bak_$STAMP" || true
set_env() { /usr/libexec/PlistBuddy -c "Set :EnvironmentVariables:$1 $2" \
  "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy \
  -c "Add :EnvironmentVariables:$1 string $2" "$PLIST"; }
set_env TWIN_MUSE_VOICE_ONLY 1
set_env TWIN_CAFFEINATE 1
set_env TWIN_STT_BACKEND auto
set_env TWIN_STT_MODEL "$MODEL"
set_env TWIN_STT_MODEL_DIR "$MODELS"
set_env TWIN_SPECULATIVE_STT 1
set_env TWIN_SPECULATIVE_AFTER 0.30
set_env TWIN_SILENCE_SECS 0.55
set_env TWIN_FILLER_AFTER 1.0
set_env TWIN_RING_TIMEOUT_SECS 45
# Cycle2 latency tuning (env-revertible, no code change to undo):
# greeting silence was gate 2.8 + quiet 1.2 + pad 0.8 = up to ~4.8 s
# after answer before "Hello" was audible. 2.2/1.0/0.6 keeps the
# media-settle protection + repeat-on-media-event, saves ~0.8 s.
set_env TWIN_GREETING_GATE_SECS 2.2
set_env TWIN_MEDIA_QUIET_SECS 1.0
set_env TWIN_OPENING_PAD_SECS 0.6
set_env TWIN_LISTEN_SETTLE_SECS 0.08
# Speak tail 0.3 -> 0.2: paid after every sentence/part before the
# next turn can start; queue playback is sequential in Pipecat.
set_env TWIN_SPEAK_TAIL_SECS 0.2
# 250 precache parts decode to ~19 MB PCM; old 16 MiB cap evicted 29.
set_env TWIN_MUSE_CACHE_MAX 384
set_env TWIN_MUSE_CACHE_MAX_BYTES 33554432
/usr/bin/plutil -lint "$PLIST"
# Verify gate = daemon_status.json from THIS start, never log grep:
# old REGISTERED lines once passed a daemon that never registered
# (2026-12-28 cycle2: precache 250/0, registered=false, health down).
verify_status() {  # $1=restart_epoch $2=seconds -> 0 ready
  "$PY" - "$DIR/daemon_status.json" "$1" "$2" <<'PYEOF'
import json, sys, time
path, epoch, secs = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
deadline = time.time() + secs
reason = "status_missing"
while time.time() < deadline:
    try:
        s = json.load(open(path))
    except Exception:
        s = None
    if isinstance(s, dict):
        now = time.time()
        muse = s.get("muse_voice") or {}
        feats = s.get("features") or {}
        checks = [
            (float(s.get("started_ts") or 0) >= epoch - 2,
             "status_stale_start"),
            (now - float(s.get("ts") or 0) <= 30, "status_stale_ts"),
            (s.get("registered") is True, "not_registered"),
            (s.get("health") == "ready", f"health_{s.get('health')}"),
            (s.get("can_call") is True, "cannot_call"),
            (muse.get("precache_missing") == 0,
             f"precache_missing_{muse.get('precache_missing')}"),
            (feats.get("speculative_stt") is True, "speculative_off"),
            ((feats.get("stt") or {}).get("backend") == "whisper.cpp",
             "stt_not_whispercpp"),
        ]
        reason = next((r for ok, r in checks if not ok), "ready")
        if reason == "ready":
            print("VERIFY_OK registered health=ready can_call=true "
                  "precache_missing=0 speculative=true whisper.cpp")
            sys.exit(0)
    time.sleep(2)
print(f"VERIFY_FAIL {reason}")
sys.exit(1)
PYEOF
}
restart_daemon() {
  RESTART_EPOCH=$("$PY" -c "import time; print(time.time())")
  /bin/launchctl kickstart -k "gui/$UID_NUM/com.twin.caller" || {
    /bin/launchctl bootout "gui/$UID_NUM/com.twin.caller" 2>/dev/null || true
    /bin/sleep 2; /bin/launchctl bootstrap "gui/$UID_NUM" "$PLIST"; }
}
restart_daemon
if ! verify_status "$RESTART_EPOCH" 180; then
  echo "VERIFY retry: one more restart (SIP startup can lose once)"
  restart_daemon
  if ! verify_status "$RESTART_EPOCH" 180; then
    echo "VERIFY_FAIL rolling back STT env to faster-whisper"
    set_env TWIN_STT_BACKEND faster
    restart_daemon
    verify_status "$RESTART_EPOCH" 120 || true
    echo "INSTALL_NOT_VERIFIED check daemon_status.json + log tail"
    /bin/cat "$DIR/daemon_status.json" 2>/dev/null; echo
    /usr/bin/tail -30 "$DIR/daemon.log"; exit 1
  fi
fi
echo "V3_INSTALLED_VERIFIED whisper.cpp+$MODEL speculative=0.30 silence=0.55"
echo "Next: User says test; measure speech-end to first word."
