#!/usr/bin/env python3
"""Twin caller watchdog: catches alive-but-useless daemon.

Run every 60s by a separate LaunchAgent (StartInterval). Reads
daemon_status.json heartbeat; restarts daemon via launchctl kickstart
when heartbeat stale >90s, registration down >300s, registration
unverified after wake >180s (restart forces a fresh SIP REGISTER;
idle only, never mid-call), or models not ready >300s (prewarm
failure would otherwise degrade forever). Circuit breaker: max 6
restarts/hour, then stop and
write watchdog_alert.json for parent (fail safe, not fail hot).
No SIP, no secrets, never rings anyone.
"""
import json
import os
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).parent
STATUS = HERE / "daemon_status.json"
STATE = HERE / "watchdog_state.json"
ALERT = HERE / "watchdog_alert.json"
LABEL = "com.twin.caller"
STALE_SECS = 90
UNREGISTERED_SECS = 300
UNVERIFIED_SECS = 180
MODELS_NOT_READY_SECS = 900
MAX_RESTARTS_PER_HOUR = 6


WEDGED_SECS = 900  # stale heartbeat this long = wedged even mid-call


def decide(status, now, restarts_last_hour):
    """Pure decision: returns (action, reason).
    action: ok | restart | alert_only"""
    if restarts_last_hour >= MAX_RESTARTS_PER_HOUR:
        return "alert_only", "restart_circuit_breaker"
    if not isinstance(status, dict):
        return "restart", "heartbeat_missing_or_corrupt"
    idle = status.get("call_state", "idle") == "idle"
    ts = status.get("ts")
    # Stale heartbeat: restart when idle. Mid-call/dialing, a stale
    # ts is usually Mac sleep (watchdog and daemon both froze; the
    # daemon heartbeat ticks within 10 s of wake) -- restarting
    # then kills a possibly-recoverable call. Only a truly wedged
    # daemon (stale > WEDGED_SECS) is restarted mid-call.
    if not isinstance(ts, (int, float)):
        return ("restart", "heartbeat_stale") if idle else \
            ("ok", "heartbeat_missing_midcall_monitor")
    age = now - float(ts)
    if age > STALE_SECS or age < -300:  # stale, or clock jumped back
        if idle or age > WEDGED_SECS:
            return "restart", "heartbeat_stale"
        return "ok", "heartbeat_stale_midcall_monitor"
    if status.get("health") == "down" and idle:
        # Down with no registration: startup grace, but once models
        # are ready the SIP thread is proven dead (2026-12-28:
        # models ready, never registered, 5 min grace hid it).
        # Daemon self-restarts first; this is the backstop.
        uptime = status.get("uptime_s") or 0
        if isinstance(uptime, (int, float)) and (
                uptime > UNREGISTERED_SECS
                or (uptime > 75
                    and status.get("whisper_ready") is True
                    and status.get("tts_ready") is True)):
            return "restart", "registration_down"
    if status.get("registration_unverified"):
        since = status.get("registration_unverified_since")
        # Mac slept, registration may have expired, and baresip never
        # re-fired on_dialin_ready: only a restart proves registration
        # again. Never restart mid-call; legacy status without the
        # timestamp keeps the old monitor-only behaviour.
        if (idle and isinstance(since, (int, float))
                and now - float(since) > UNVERIFIED_SECS):
            return "restart", "registration_unverified_stale"
        # Monitor, but still fall through to the models check below
        # instead of masking a prewarm failure forever.
        if not idle:
            return "ok", "registration_unverified_after_wake_monitor"
    if idle and (status.get("whisper_ready") is False
                 or status.get("tts_ready") is False):
        # Explicit False only: legacy status without the fields must
        # not restart-loop. Startup grace via uptime.
        if (status.get("uptime_s") or 0) > MODELS_NOT_READY_SECS:
            return "restart", "models_not_ready"
    return "ok", "healthy"


def main():
    now = time.time()
    try:
        status = json.loads(STATUS.read_text())
    except Exception:
        status = None
    try:
        state = json.loads(STATE.read_text())
        # Corrupt entries must not crash the watchdog itself.
        restarts = [float(t) for t in state.get("restarts", [])
                    if isinstance(t, (int, float))
                    and now - float(t) < 3600]
    except Exception:
        restarts = []
    if status is None:
        try:
            _age = now - STATUS.stat().st_mtime
        except Exception:
            _age = 9999
        if _age < 90:
            print("WATCHDOG ok status_corrupt_recent_monitor")
            return
    action, reason = decide(status, now, len(restarts))
    print(f"WATCHDOG {action} {reason}")
    if action == "restart":
        uid = os.getuid()
        _r = subprocess.run(["/bin/launchctl", "kickstart", "-k",
                        f"gui/{uid}/{LABEL}"], check=False, timeout=10,
                       stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        if _r.returncode == 0:
            restarts.append(now)
        tmp = STATE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"restarts": restarts,
                                   "last_reason": reason}))
        tmp.replace(STATE)
    elif action == "alert_only":
        ALERT.write_text(json.dumps(
            {"ts": now, "reason": reason,
             "note": "daemon restart loop; parent must tell User"}))
    else:
        # Healthy again: a stale alert must not keep alarming the
        # parent after recovery.
        try:
            ALERT.unlink()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
