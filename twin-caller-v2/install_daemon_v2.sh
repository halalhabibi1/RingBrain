#!/bin/bash
# Deploy twin caller daemon v2. DO NOT RUN until User agrees to resume
# twin-caller work and a test call is planned. Swaps daemon.py and restarts
# the LaunchAgent; places no call by itself. Safe to inspect, not to run early.
# Safety: preflight BEFORE touching v1, timestamped no-overwrite backups,
# full paths everywhere (the owner's Terminal PATH is sometimes broken),
# post-install log verification with automatic rollback on failure.
set -e
DIR=/Users/YOUR_USERNAME/Desktop/twin-caller
PY=$DIR/.venv/bin/python
PLIST=/Users/YOUR_USERNAME/Library/LaunchAgents/com.twin.caller.plist
STAMP=$(/bin/date +%Y%m%d-%H%M%S)
UID_NUM=$(/usr/bin/id -u)
LOG="$DIR/daemon.log"
LOG_OFFSET=0
if [ -f "$LOG" ]; then LOG_OFFSET=$(/usr/bin/stat -f%z "$LOG"); fi

# --- Preflight: all files present, venv python, syntax, Pipecat kwargs ---
for f in daemon.py daemon_v2.py brain_say.py; do
  if [ ! -s "$DIR/$f" ]; then echo "PREFLIGHT_FAIL missing/empty $f"; exit 1; fi
done
if [ ! -x "$PY" ]; then echo "PREFLIGHT_FAIL no venv python"; exit 1; fi
"$PY" -m py_compile "$DIR/daemon_v2.py" "$DIR/brain_say.py"
# instance_id/reg_interval/extra_config must be accepted by Pipecat SIPConnection,
# otherwise v2 would crash at startup. Check BEFORE swapping anything.
"$PY" - <<'PYEOF'
import inspect, sys
from pipecat.transports.sip.connection import SIPConnection
params = inspect.signature(SIPConnection).parameters
has_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
if "expose_headers" not in params:
    print("PREFLIGHT_FAIL SIPConnection cannot expose trusted caller identity")
    sys.exit(1)
missing = [k for k in ("instance_id", "reg_interval", "extra_config",
                       "extra_params", "audio_codecs") if k not in params]
if missing and not has_kwargs:
    print("PREFLIGHT_FAIL SIPConnection rejects:", missing); sys.exit(1)
print("PREFLIGHT_OK SIPConnection params:", sorted(params))
PYEOF
/bin/ls -l "$DIR/daemon.py" "$DIR/daemon_v2.py" "$DIR/brain_say.py"

# --- Backups: timestamped, never overwritten. daemon_v1_backup.py is only
# created once (first deploy) so a rerun can never destroy the v1 rollback. ---
BACKUP="$DIR/daemon_backup_$STAMP.py"
/bin/cp -n "$DIR/daemon.py" "$BACKUP" || true
/bin/cp -n "$DIR/daemon.py" "$DIR/daemon_v1_backup.py" || true
PLIST_BACKUP=""
if [ -f "$PLIST" ]; then
  PLIST_BACKUP="$DIR/com.twin.caller.plist.bak_$STAMP"
  /bin/cp -n "$PLIST" "$PLIST_BACKUP" || true
fi
if [ ! -s "$BACKUP" ]; then echo "PREFLIGHT_FAIL backup not created"; exit 1; fi
echo "BACKUP $BACKUP"

# Restart the LaunchAgent robustly. 2026-12-17 failure: bootstrap right
# after bootout returned "Bootstrap failed: 5: Input/output error" because
# bootout is asynchronous -- the old job was still loaded/unloading, and
# launchd rejects bootstrapping a label that already exists with error 5.
# Fix: wait until the job is actually gone, then bootstrap with retries;
# if the job turns out loaded anyway, kickstart -k it instead.
restart_agent() {
  /bin/launchctl bootout "gui/$UID_NUM/com.twin.caller" 2>/dev/null || true
  for i in $(/usr/bin/seq 1 30); do
    if ! /bin/launchctl print "gui/$UID_NUM/com.twin.caller" >/dev/null 2>&1; then
      break
    fi
    /bin/sleep 1
  done
  for i in $(/usr/bin/seq 1 10); do
    if /bin/launchctl bootstrap "gui/$UID_NUM" "$PLIST"; then
      return 0
    fi
    echo "BOOTSTRAP_RETRY $i (error 5 usually means old job still unloading)"
    if /bin/launchctl print "gui/$UID_NUM/com.twin.caller" >/dev/null 2>&1; then
      # Job is loaded despite the error: restart it in place.
      if /bin/launchctl kickstart -k "gui/$UID_NUM/com.twin.caller"; then
        return 0
      fi
    fi
    /bin/sleep 2
  done
  echo "BOOTSTRAP_FAIL after retries"
  return 1
}

# Verify gate = daemon_status.json from THIS start (mirror of
# daemon.installer_status_ok / v3 installer), never log grep alone:
# REGISTERED log line can be delayed/absent while status already shows
# registered+ready, and old REGISTERED lines once passed a daemon that
# never registered. Fresh started_ts proves it is this restart.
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

rollback() {
  trap - ERR
  set +e
  echo "ROLLBACK restoring $BACKUP"
  /bin/cp "$BACKUP" "$DIR/daemon.py"
  if [ -n "$PLIST_BACKUP" ] && [ -f "$PLIST_BACKUP" ]; then
    /bin/cp "$PLIST_BACKUP" "$PLIST"
  fi
  # Fresh offset: v2's own REGISTERED line must not satisfy this check;
  # only lines written after rollback bootstrap count. Fresh status
  # (started after rollback restart) is equally valid proof.
  RB_OFFSET=0
  if [ -f "$LOG" ]; then RB_OFFSET=$(/usr/bin/stat -f%z "$LOG"); fi
  RB_EPOCH=$("$PY" -c "import time; print(time.time())")
  restart_agent || true
  for i in $(/usr/bin/seq 1 12); do
    /bin/sleep 5
    if /usr/bin/tail -c "+$((RB_OFFSET + 1))" "$LOG" 2>/dev/null | /usr/bin/grep -q REGISTERED; then
      echo "ROLLED_BACK_AND_REGISTERED"; return 0
    fi
    if verify_status "$RB_EPOCH" 1 >/dev/null 2>&1; then
      echo "ROLLED_BACK_AND_REGISTERED"; return 0
    fi
  done
  echo "ROLLED_BACK_BUT_NOT_REGISTERED check daemon.log manually"
}

# --- Swap + hardened LaunchAgent ---
trap 'echo "INSTALL_ERROR rolling back"; rollback; exit 1' ERR
/bin/cp "$DIR/daemon_v2.py" "$DIR/daemon.py"
/bin/mkdir -p /Users/YOUR_USERNAME/Library/LaunchAgents "$DIR/audio_inbox"
if [ -s "$DIR/muse_precache_full.zip" ]; then
  # RingBrain wording: purge old precache so closest-line can never
  # speak a stale friend/twin line left by unzip overlay.
  /bin/rm -f "$DIR"/audio_inbox/muse-precache-*.precache.json "$DIR"/audio_inbox/muse-precache-*.mp3
  /usr/bin/unzip -oq "$DIR/muse_precache_full.zip" -d "$DIR/audio_inbox"
  echo "MUSE_PRECACHE_EXTRACTED"
fi
/bin/cat > "$PLIST" <<'PLISTEOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.twin.caller</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/YOUR_USERNAME/Desktop/twin-caller/.venv/bin/python</string>
    <string>/Users/YOUR_USERNAME/Desktop/twin-caller/daemon.py</string>
  </array>
  <key>WorkingDirectory</key><string>/Users/YOUR_USERNAME/Desktop/twin-caller</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>HOME</key><string>/Users/YOUR_USERNAME</string>
    <key>TWIN_TIMEZONE</key><string>UTC</string>
    <key>TWIN_MUSE_VOICE</key><string>1</string>
    <key>TWIN_MUSE_VOICE_ONLY</key><string>1</string>
    <key>TWIN_BRAIN_TIMEOUT</key><string>25</string>
    <key>TWIN_FILLER_AFTER</key><string>0.5</string>
    <key>TWIN_OPENING_PAD_SECS</key><string>0.8</string>
    <key>TWIN_OPENING_FADE_MS</key><string>80</string>
    <key>TWIN_SPECULATIVE_STT</key><string>1</string>
    <key>TWIN_SPECULATIVE_AFTER</key><string>0.20</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key>
  <dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>/Users/YOUR_USERNAME/Desktop/twin-caller/daemon.log</string>
  <key>StandardErrorPath</key><string>/Users/YOUR_USERNAME/Desktop/twin-caller/daemon.log</string>
</dict>
</plist>
PLISTEOF
/bin/chmod 644 "$PLIST"
# Re-apply live v3 tuning env the plist rewrite would otherwise drop
# (whisper.cpp model, caffeinate, greeting/cache tuning from
# install_v3_whispercpp.sh). Trusted PAI stays unset: fail-closed.
set_env() { /usr/libexec/PlistBuddy -c "Set :EnvironmentVariables:$1 $2" \
  "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy \
  -c "Add :EnvironmentVariables:$1 string $2" "$PLIST"; }
set_env TWIN_CAFFEINATE 1
set_env TWIN_STT_BACKEND auto
set_env TWIN_STT_MODEL base.en
set_env TWIN_STT_MODEL_DIR "$DIR/models"
set_env TWIN_SILENCE_SECS 0.45
set_env TWIN_FILLER_AFTER 0.5
set_env TWIN_RING_TIMEOUT_SECS 45
set_env TWIN_GREETING_GATE_SECS 2.2
set_env TWIN_MEDIA_QUIET_SECS 1.0
set_env TWIN_OPENING_PAD_SECS 0.6
set_env TWIN_LISTEN_SETTLE_SECS 0.05
set_env TWIN_SPEAK_TAIL_SECS 0.12
set_env TWIN_SPECULATIVE_AFTER 0.20
set_env TWIN_MUSE_CACHE_MAX 512
set_env TWIN_MUSE_CACHE_MAX_BYTES 50331648
set_env TWIN_WAKE_NTFY_URL https://ntfy.example.com
set_env TWIN_WAKE_NTFY_TOPIC YOUR_RANDOM_TOPIC
# Validate the plist BEFORE unloading the working v1 job; an invalid
# plist also surfaces as bootstrap error 5. On failure the ERR trap
# rolls back to the backed-up plist + daemon.
/usr/bin/plutil -lint "$PLIST"
RESTART_EPOCH=$("$PY" -c "import time; print(time.time())")
restart_agent

# --- Verify: fresh daemon_status.json is the gate (registered, health
# ready, can_call, precache_missing=0, speculative whisper.cpp, started
# at this restart) AND new log lines show WHISPER_READY + TTS_READY
# with >=1 filler cached (daemon caches len(FILLERS)=2: "Got it,
# friend."/"Okay, friend."; health ready already implies tts_ready,
# which requires the full filler set) + precache coverage missing: 0,
# with no PREWARM_ERROR/Traceback. REGISTERED log line alone is NOT
# required: it can lag status; status registered=true is the proof.
# One restart retry before rollback (SIP startup can lose once, as in
# v3 installer); a second failure rolls back. ---
verify_install() {
  # Poll new log lines up to ~120s for model readiness, then gate on
  # fresh status (registration may land after models are ready).
  for i in $(/usr/bin/seq 1 60); do
    NEW=$(/usr/bin/tail -c "+$((LOG_OFFSET + 1))" "$LOG" 2>/dev/null || true)
    case "$NEW" in *PREWARM_ERROR*|*Traceback*|*KOKORO_PREWARM_ERROR*)
      echo "VERIFY_FAIL error in new log lines"; return 1;; esac
    LOG_OK=1
    case "$NEW" in *WHISPER_READY*) ;; *) LOG_OK=0;; esac
    if ! printf '%s' "$NEW" | /usr/bin/grep -Eq \
        'TTS_READY fillers cached: [1-9][0-9]* '; then LOG_OK=0; fi
    case "$NEW" in *"MUSE_PRECACHE_COVERAGE cached:"*" missing: 0 "*) ;; *)
      LOG_OK=0;; esac
    if [ "$LOG_OK" = "1" ]; then
      verify_status "$RESTART_EPOCH" 120
      return $?
    fi
    /bin/sleep 2
  done
  echo "VERIFY_FAIL model-ready log lines not seen within ~2min"
  return 1
}
if ! verify_install; then
  echo "VERIFY retry: one more restart (SIP startup can lose once)"
  # Fresh offset so first attempt's lines/errors cannot pass or fail
  # the retry; fresh status epoch gates registration either way.
  if [ -f "$LOG" ]; then LOG_OFFSET=$(/usr/bin/stat -f%z "$LOG"); fi
  RESTART_EPOCH=$("$PY" -c "import time; print(time.time())")
  restart_agent
  if ! verify_install; then
    echo "VERIFY_FAIL not ready after retry; new log tail:"
    /usr/bin/tail -c "+$((LOG_OFFSET + 1))" "$LOG" 2>/dev/null | /usr/bin/tail -30 || true
    rollback
    exit 1
  fi
fi
/bin/launchctl print "gui/$UID_NUM/com.twin.caller" | /usr/bin/head -20
trap - ERR
echo "DAEMON_V2_INSTALLED_AND_VERIFIED backup=$BACKUP"
