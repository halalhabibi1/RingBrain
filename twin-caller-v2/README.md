# Twin caller daemon v2 (offline prep, 2026-12-17)

Built from the live Mac `daemon.py` (read-only copy taken 2026-12-17) plus
`../IMPROVEMENT_PLAN.md` Phase 0/1/2 items and the deep-research report.
**Not deployed, not call-tested.** The running daemon on the owner's Mac is
still v1. No trigger was written and no call was placed during this work.

> **Current state = the last section** ("Fast back-and-forth fix").
> Earlier sections are history: filler texts,
> opening-gap meaning, test counts and deploy steps there are
> **superseded** where the evening/round-2 section differs.

## Files
- `daemon.py` — v2 daemon (deploy as `daemon_v2.py` on the Mac).
- `test_daemon_v2.py` — offline tests, 31 checks, all passing in the VM
  2026-12-17 (numpy resample checks skip if numpy absent): sentence split,
  glossary, echo guard, RMS, atomic JSON, exact-URI allowlist incl. spoof
  cases, anti-aliased resample (1 kHz passes, 10 kHz stopped), empty-reply
  drop, filler clock from speech_end, filler-then-reply, stale-turn drop,
  legacy reply, brain timeout, fake brain.
- `brain_say.py` — brain-side atomic say.json writer carrying turn_id.
- `make_voice_sample.py` — offline Kokoro greeting synth to
  `voice_sample.wav` for listening before any call (Mac only; Kokoro is
  not installed in the VM, so the sample has NOT been heard yet).
- `install_daemon_v2.sh` — deploy script for later: preflight (files,
  venv, syntax, `inspect.signature(SIPConnection)` for
  instance_id/reg_interval) BEFORE touching v1, timestamped no-overwrite
  backups (`daemon_v1_backup.py` created once only), full paths, swap,
  hardened LaunchAgent, then verifies REGISTERED + WHISPER_READY +
  TTS_READY in new log lines only, auto-rollback on failure. No call.

## What v2 changes — SUPERSEDED, see evening section below
1. Filler ack: pre-generated "One sec, friend" at 1.2 s if brain silent,
   "Still thinking, friend" at 6 s, echo fallback still at 20 s.
2. Per-turn `TURN_TIMING {...}` log (speech_end=0, stt_done, brain_sent,
   filler, brain_reply, tts_first_audio) — measure before more tuning.
3. Sentence-chunked TTS; Kokoro 24k→16k resample in numpy, no afconvert.
4. Endpointing silence 1.6 s → 0.8 s (env `TWIN_SILENCE_SECS`), 50 ms poll,
   0.3 s settle + buffer clear after twin speaks, echo-duplicate guard.
5. Atomic heard.json + turn_id correlation; stale say replies dropped;
   say queue cleared at call start; greeting once-guard on double events.
6. Prewarm Whisper+Kokoro+filler cache in background; registration not
   blocked, triggers wait for preflight (no cold-model dialling).
7. Whisper initial_prompt (names) + glossary fixes (Adam Example→User…).
8. reg_interval 120, stable instance_id (`instance_id.txt`), heartbeat
   `daemon_status.json` every 30 s (+ legacy txt), rotating
   `daemon_v2.log` (5 MB × 3), lockfile, SIGTERM clean shutdown.
9. `TWIN_FAKE_BRAIN=1 TWIN_FAKE_DELAY=0.5` loop-proof mode.

Preserved proven paths: greeting pre-generated pre-dial, queued as one
frame on answer (+0.4 s media settle); one frame per spoken sentence;
TLS+SRTP, opus/PCMU, medianat=ice, allowlist User only, Keychain password.

## HQ must-fixes applied offline 2026-12-17 (Coder mission, no call/deploy) — SUPERSEDED, see evening section below
1. Install safety: preflight incl. SIPConnection signature, timestamped
   no-overwrite backup, full paths, post-install log gate + auto-rollback,
   brain_say.py presence verified. (Chief still places files on Mac and
   verifies sizes before User runs anything.)
2. No wedge: converse() try/except/finally always releases the active
   call; empty text/reply guards; subprocess timeouts on say/afconvert.
3. Honest prewarm: whisper_ready/tts_ready/kokoro_ok/prewarm_error in
   status; Kokoro verified directly (not via Daniel fallback); trigger
   gates on models ready AND Kokoro OK AND registered (Daniel fallback
   is not acceptable on a real call); inbound rejects if models not
   ready; empty transcript never writes heard.json.
4. State machine idle→dialing→in_call→idle with active_seq; inbound
   exact SIP URI match (spoof suffix/prefix tested).
5. Voice: anti-aliased resample (windowed-sinc low-pass, sine-tested),
   codec/close-reason logging on answered/ended, filler clock starts at
   speech_end. `make_voice_sample.py` ready for Mac listening check.

## Risks / unverified (needs Mac check + the one agreed test call) — SUPERSEDED, see evening section below
- `instance_id` kwarg: installer preflight now catches rejection before
  swapping, but it has not run on the Mac yet.
- Kokoro voice through new resample has not been heard (no Kokoro in VM).
  Run make_voice_sample.py on Mac and listen before deploying.
- 0.8 s endpointing (effectively ~0.95–1.1 s with RMS window) may cut off
  thinking pauses; tune via TURN_TIMING + the owner's feel, env var.
- Filler blocks a ready reply until filler finishes speaking (reply is
  queued, not dropped); heartbeat `registered` never clears on disconnect
  (registered_ts added so staleness is visible).
- Still serial core: no Silero/Smart Turn, barge-in, MLX STT, or socket
  streaming. Filler ack now timed from speech_end.

## Next session (when User resumes, one agreed call) — SUPERSEDED, see evening section below
1. Chief places daemon_v2.py + brain_say.py + installer + voice sample
   script on Mac, verifies sizes; run make_voice_sample.py, listen.
2. Deploy via install script (it self-verifies/rolls back), confirm
   heartbeat fresh, kokoro_ok true.
3. One real-brain test call (fake brain only to isolate a failure).
4. Poll heard.json ~0.25 s, reply via brain_say.py, short first sentence.
5. Read TURN_TIMING lines; tune silence/filler from real numbers.

## Bootstrap error 5 fix 2026-12-17
First deploy attempt: preflight OK, backup made, then `Bootstrap failed: 5:
Input/output error`, rollback restored v1 and re-registered. Cause: bootout
is asynchronous; bootstrapping while old job still loaded/unloading = error 5.
Installer now waits until job gone, retries bootstrap x10, kickstart -k if
loaded anyway, plutil -lint + chmod 644 plist before unloading v1, rollback
uses same restart path. Patched installer (6821 bytes) placed on Mac, not run.
User runs: /bin/bash ~/Desktop/twin-caller/install_daemon_v2.sh

## Greeting cutoff + latency fix 2026-12-17 evening (offline, no call/deploy)
Test calls 18:25-18:26 AWST: greeting queued ~1 s after ANSWERED, ICE
re-INVITE/SRTP cipher change, decrypt failures, User heard "Friend, this
is twin" then cutoff; opening was one 5.6-7.9 s frame. TURN_TIMING call 1:
STT 2.15 s, filler 2.17 s, still-thinking 6 s, brain reply 10.21 s, first
reply audio 14.89 s (TTS first sentence 4.68 s after brain reply); fillers
2.52/2.73 s long and blocked the reply. Fixes in VM source (52 offline
tests then; 78 after round 2, py_compile OK):
1. Media-stable greeting gate: wait `TWIN_GREETING_GATE_SECS` (default
   2.8 s) after ANSWERED before greeting; abort if call ended; logs
   GREETING_GATE / GREETING_START / GREETING_END with since-answered.
2. Opening split per sentence (long sentences clause-chunked, first chunk
   <=60 chars, nothing truncated), pre-generated per sentence pre-dial,
   queued as separate frames — losing frame 1 no longer loses the rest.
   `TWIN_OPENING_GAP_SECS` (default 0.3 s) is the **total** pause between
   parts including speak_audio's 0.3 s tail (round 2: was tail+gap
   ~0.6 s; speak_parts now sleeps only the remainder past the tail, and
   the tail is the no-overlap minimum).
3. Fillers shortened to "One sec." / "Got it." / "Still here." (<1 s
   target; prewarm logs FILLER_AUDIO durations + WARN if >1 s). First
   filler **rotates** "One sec."/"Got it." per turn (round 2). Filler
   scheduler task starts at speech end (before STT), first at ~1.2 s,
   second ~6 s, cancelled/skipped if reply ready or speaking; runs
   concurrently so a ready reply is never blocked behind a filler.
4. Bounded TTS cache (`TWIN_TTS_CACHE_MAX`=64, texts <=80 chars,
   normalized key): fillers + common short replies pre-synthesised at
   prewarm; repeats instant.
5. `TTS_TIMING {chars, ms, cache, audio_s, text}` log per sentence synth;
   TURN_TIMING gains tts_first_chars + reply_spoken_end.
Preserved: greeting pre-generated pre-dial, TLS+SRTP, exact-URI allowlist,
Keychain password, no-wedge try/finally, stale-reply drop, honest prewarm.
Known tradeoffs: greeting now starts ~2.8 s after answer (silence first —
by design, media must settle); filler may fire during STT before echo/
empty is known (stopped as soon as transcript is rejected, but an ack may
already have played); filler stops when brain reply arrives, so TTS synth
silence after that relies on cache + short first chunk.
Next deploy step (Chief/User, agreed test call only): patched files are
staged on the Mac as `daemon_v2.py` / `test_daemon_v2.py` / `README_v2.md`
(live `daemon.py` untouched, installer not run). Deploy = run
install_daemon_v2.sh as before (it swaps daemon_v2.py in, verifies,
auto-rolls-back), confirm FILLER_AUDIO <1 s + kokoro_ok, then one agreed
call; check GREETING_GATE/START/END + TURN_TIMING + TTS_TIMING in log.

### Reviewer round 2 fixes 2026-12-17 evening (offline, no call/deploy)
Reviewer APPROVE-WITH-CONDITIONS on the evening fix; all six conditions
fixed in VM source, 78/78 offline tests passing (run twice), py_compile
OK. Staged on Mac as `daemon_v2.py` / `test_daemon_v2.py` /
`README_v2.md`; live Mac `daemon.py` untouched, installer not run, no
trigger/call/restart.
1. Cross-call race: `speak()`/`speak_filler()`/`speak_audio()` take
   `seq` and check `active_seq == seq` (not just `in_call`) before and
   during speaking; `wait_for_brain_reply(seq, is_active)` polls and
   aborts when the seq changes, requeueing another turn's reply instead
   of consuming it and dropping own/legacy replies so the next call
   cannot inherit them. All converse callers pass seq.
2. Env parsing: `_env_float`/`_env_int` — invalid/empty/nan/inf values
   fall back to defaults with an `ENV_WARN` line, never crash import;
   clamps: greeting gate 0-5 (default 2.8), opening gap 0-1, TTS cache
   1-256, filler 0-10, still 0-30 with still forced > filler, plus
   sensible ranges for silence/listen/brain-timeout/fake-delay.
3. Filler scheduler exception guard: a filler that raises logs
   `FILLER_ERROR` and "Still here." still fires; scheduler also aborts
   if its call seq is no longer active.
4. Opening gap total ~0.3 s (see item 2 above).
5. Daniel fallback audio is never put in the TTS cache
   (`cache: fallback_uncached`, `source: daniel_fallback` in
   TTS_TIMING), so a later hit cannot serve the wrong voice after
   Kokoro recovers.
6. "Got it." rotates as the second first-filler variant (see item 3).
New tests: seq abort + reply requeue/drop, env invalid/clamp incl.
subprocess import with garbage env, filler exception, rotation,
fallback-not-cached, total-gap semantics.
Updated 2026-12-17 (reviewer round 2): `install_daemon_v2.sh` verifies
`TTS_READY fillers cached: 4 ` (strict, trailing space), matching the
4 unique fillers ("One sec."/"Got it."/"Still here."/"Still thinking.")
the daemon logs (`TTS_READY fillers cached: 4 tts_cache: … kokoro_ok:
…`). It briefly expected 3 after `LATE_FILLER` ("Still thinking.") was
added and would have rolled back a healthy deploy. Installer staged on
the Mac only — not run.

### Silent greeting 18:39 fix 2026-12-17 (offline, staged only, NO call/deploy)
Test 18:39 AWST: phone answered 18:39:24, Pipecat ANSWERED 18:39:29
(after ICE), greeting queued after the 2.8 s gate but inaudible, fillers
inaudible, inbound STT worked. Log: phone re-INVITE + `stream: update`
every ~2 s for the whole 33 s call (normal calls that evening: ONE
re-INVITE then stable), SRTP suite AES_CM_128_HMAC_SHA1_80 ->
AEAD_AES_128_GCM, ~15 decrypt failures, INVITE SDP audio-video
sendrecv-inactive, RTP sent PS=1296/PR=1275. Media never stabilised, so
a longer fixed gate alone cannot fix it. Fillers measured 1.6/1.2/1.6 s
raw despite short text (Kokoro silence padding).
Research (installed Pipecat 1.18 / baresip-python 0.7.1 source + native
strings, read-only): SIPConnection has no typed medianat/rtcp-mux/
video-codec/SRTP-suite fields. Raw baresip account params via
`extra_params` (medianat, stunserver, stunuser/stunpass, rtcp_mux,
video_codecs) and config lines via `extra_config` (ice_policy,
opus_inbandfec, opus_packet_loss) are the escape hatches. No SRTP-suite
restriction key exists. Video m-line comes from the phone; our
dial/answer default video off. Hooks exist: connection `renegotiated`
(payload sdp=offer/answer only, no SDP body), `media_restarted`,
`audio_warning`, `audio_info()`, transport `on_call_quality_stats`
(CallStats tx/rx packets/bytes/loss/rtt).
Changes (95/95 offline tests, py_compile + bash -n OK):
1. Stage-1 media config default `medianat=stun` + `rtcp_mux=yes`
   (was medianat=ice, no rtcp_mux; RTCP candidate-pair warnings seen on
   earlier calls). Rationale: local Mac plan's documented next lever
   after ICE media failure is stun, then none, one change at a time;
   stun advertises srflx with no ICE candidates/re-INVITE loop.
   Env: `TWIN_MEDIANAT=ice` reverts, `=none` same-LAN diagnostic only,
   `=turn` needs explicit TWIN_TURN_SERVER/USER/PASS (stage-2, summary
   log never contains credentials), `TWIN_RTCP_MUX=no`,
   `TWIN_AUDIO_CODECS` allowlisted (default opus/48000/2,PCMU/8000/1;
   opus/48000/1 mono toggle), `TWIN_VIDEO_CODECS=none` stage-2 unproven
   (default unset), `TWIN_ICE_POLICY=relay`, `TWIN_OPUS_FEC=1`.
   Startup logs secret-free `SIP_CONFIG {...}`.
2. Adaptive media-quiet greeting gate: min 2.8 s after ANSWERED, then
   no renegotiated/media_restarted event for 1.2 s
   (`TWIN_MEDIA_QUIET_SECS`), bounded at 6 s (`TWIN_GREETING_GATE_MAX_SECS`)
   so a re-INVITE loop cannot block the greeting forever. If a media
   event lands during the greeting, repeat it once after a bounded
   quiet wait (`TWIN_GREETING_REPEAT`, default on).
3. Filler audio silence-trimmed + capped at 0.95 s
   (`TWIN_FILLER_MAX_SECS`); prewarm logs trimmed vs raw duration.
4. Logging: MEDIA_EVENT count/since-answered, MEDIA_INFO, outbound
   frame/byte/audio-s counters on SPEAKING/GREETING_END/call end,
   CALL_STATS at close, BRAIN_WAIT_S per turn; say.json poll 0.25->0.1 s
   (`TWIN_SAY_POLL_SECS`). Brain heard.json polling latency is parent-side;
   daemon side now logs the wait so it is measurable.
5. Installer preflight also checks extra_config/extra_params/audio_codecs
   kwargs. Installer NOT run.
Risks: medianat=stun is unproven with Linphone app — phone RTP to the
srflx address may fail hairpin/symmetric NAT (inbound could break while
TX works, or vice versa); rtcp_mux=yes unproven in this stack (spelling
verified in native strings, sipcall used rtcp-mux); greeting repeat can
add ~7 s if renegotiation lands during it; filler time-compression only
kicks in if trimming alone leaves >0.95 s.
Next deploy/test (only with the owner's fresh agreement, exactly one call):
deploy staged daemon_v2.py via installer (verifies/rolls back), confirm
SIP_CONFIG medianat=stun rtcp_mux=yes + FILLER_AUDIO <1 s + REGISTERED +
kokoro_ok, User foreground, volume up, same Wi-Fi first. One outbound
call; success = greeting heard first time, no MEDIA_EVENT loop, fillers
audible, STT reply heard. Read SIP_CONFIG/MEDIA_EVENT/GREETING_*/
CALL_STATS + native stream/srtp lines. If TX heard but inbound dead:
hairpin/symmetric NAT — next stage TWIN_MEDIANAT=turn (Linphone TURN)
or revert ice. If still silent with re-INVITE loop: stock baresip ICE/
stream-address bug (sipcall patch territory) — do not keep tuning gate.

## Fast back-and-forth fix 2026-12-17 evening (offline, staged only, no call/deploy)

Symptom: greeting heard, STT worked, but "what's my name" got no answer
and replies were late. Root cause was parent-side, not daemon-side:
heard.json was polled with 20–25 s sleeps, past BRAIN_TIMEOUT (20 s),
so brain replies arrived stale/never. Daemon changes (VM `daemon.py`,
staged to Mac `daemon_v2.py` only — live `daemon.py` untouched):

1. **Local instant brain** (`local_reply`, `TWIN_LOCAL_BRAIN=0` off):
   strict whole-utterance known intents — name/who-am-I, who-are-you,
   can-you-hear-me, hello, assalam alaikum, how-are-you, thanks, bye,
   where-do-I-live, time, date — answered right after STT from
   pre-synthesised cache. Compound/open questions fall through to the
   real brain unchanged.
2. **heard.json** gains `needs_brain`, `local_reply`, `deadline_ts`,
   `brain_timeout_s`. `needs_brain:false` = already answered, parent
   must not write say.json. See `brain_protocol.md` for the exact
   parent loop: poll ≤0.5 s, never sleep 20 s, ≤2 short sentences,
   first ≤8 words or a precached opener, matching turn_id.
3. **STT faster**: greedy decode (`beam_size=1`, `TWIN_WHISPER_BEAM`),
   no previous-text conditioning/timestamps, turn audio trimmed to the
   speech span, int16→float32 in memory (wav debug write off-path).
4. Endpoint silence 0.8→0.65 s; say.json poll 0.1→0.05 s (mtime-gated);
   third filler "Still thinking." at 12 s; honest precached timeout
   reply instead of echoing the transcript.
5. `brain_say.py`: `--turn-id` (race-free), refuses local-answered
   turns, warns past deadline, uuid-unique ids.

Latency honesty: filler ~1.2 s and local answers <4 s first words;
true brain answers ~5–10 s only with tight parent polling — detect +
compose latency cannot be daemon-fixed without a socket/API brain.

Reviewer round-2 fix 2026-12-17 (offline, staged only): prewarm now
caches `precache_texts()` — the deduped `split_for_speech()` parts of
common + local replies (25 unique parts) — instead of whole replies.
`speak()` synths per sentence, so whole-text entries for the 6/11
multi-sentence local replies were guaranteed cache misses. Installer
gate corrected to `TTS_READY fillers cached: 4 ` (see above). Dropped
the "where am i" local alias (current location ≠ home city; falls
through to the brain; "where do i live" kept).
Tests: 122 PASS, FAILURES none (119 before this fix — README previously
said 120 in error — +3: precache parts deduped/not-whole, every
precached part a cache hit under a fake Kokoro, "where am I"
fall-through; plus local intents, trim, payload, whisper kwargs,
filler schedule). Not deployed, no trigger, no say.json write, no
call. Deploy needs CEO approval; verify after with TURN_TIMING /
LOCAL_REPLY / BRAIN_WAIT_S lines.

## PR #2 port (2026-12-29, offline, no deploy/call)

Ported from private repo PR #2 (head 7f927e0) onto live identities
(`user_example` / `assistant_example`, friend wording kept):

- Inbound calls are rejected by default (fail-closed). They are only
  accepted if `TWIN_TRUSTED_SIP_PAI=1` is set in the daemon environment
  AND both the `P-Asserted-Identity` header and `sipFrom` exactly match
  the owner's URI. A comma-joined multi-value P-Asserted-Identity is
  rejected outright (single exact identity value only; review-fix
  round). Enable that flag only after confirming the SIP provider
  strips caller-supplied P-Asserted-Identity headers and inserts its own
  value after authenticating the caller; TLS and a matching
  `sipFrom`/PAI value alone do not prove caller identity. The installer
  deliberately does NOT set `TWIN_TRUSTED_SIP_PAI`.
- Diagnostics: after an independently authorized test ring, inspect
  `daemon.log` for `INCOMING identity headers=... pai_present=...
  pai_matches=...`. That diagnostics line itself logs sanitized header
  names and booleans only. Narrowed privacy claim: the pre-existing
  `ANSWERED` / `_ended` / `RINGING` handlers used to dump raw event
  data (`str(data)[:500]`); they now log field names only
  (`data_keys: [...]`), with `classify_call_end` still receiving the
  original data so outcome classification is unchanged. But baresip
  runs with `native_log_level="info"` and whether its native lines
  contain `sipFrom`/header values is unverified offline — so do not
  claim the whole inbound path never logs header values or the caller
  URI. `pai_matches=true` means the exposed PAI and From both match
  the owner's URI; it does not prove the provider authenticated PAI, so do
  not enable the flag on this log line alone.
- Hangup/teardown: a `closing` state blocks new trigger/inbound
  admission until the SIP-ended event; if that event never arrives, the
  15 s closing deadline force-idles preserving `last_outcome`
  (`CLOSING_TIMEOUT` log line) — checked only on the 10 s heartbeat
  (`TWIN_HEARTBEAT_SECS` default), so force-idle lands 15–25 s after
  entering `closing` in practice (up to ~135 s if the heartbeat is
  raised to its 120 s maximum). A trigger fired during `closing` is
  consumed/lost (`trigger_ignored_not_idle`), not queued — re-send it
  after `idle`. Answer callbacks only start a conversation from
  `dialing`. `TWIN_HANGUP_ON_END` must stay unset/on.
- Callback-time parsing uses `TWIN_TIMEZONE`; the installer sets
  `UTC` and the live daemon also defaults to
  `UTC` when the env var is unset (never UTC). The zone is
  validated at import: an invalid value warns (`ENV_WARN`) and falls
  back to `UTC` instead of crashing on callback parse.
- Installer preflight fails safely if Pipecat's `SIPConnection` does not
  support `expose_headers`. It is signature-only: it does not prove
  headers actually arrive in event data, and a kwargs-only Pipecat
  that would silently swallow `expose_headers` is rejected fail-safe.

### Offline tests

The v2 daemon and v3 STT test scripts require NumPy
(`python3 -m pip install numpy` in the test Python environment).
These tests make no SIP calls and use no network services:

```sh
cd twin-caller-v2
python3 test_call_teardown.py
python3 test_sip_identity.py
python3 test_install_daemon_config.py
python3 test_daemon_v2.py
python3 test_call_operator.py
python3 test_fast_operator.py
python3 test_script_library.py
python3 test_think_fast.py
cd ../twin-caller-v3
python3 test_stt_backend.py
python3 test_v3_speed.py
```

Run `test_script_library.py` from `twin-caller-v2/`; its isolated
subprocess imports the module from the current directory.
`test_daemon_v2.py` decodes `muse_voice_greeting_sample.mp3` only if
that optional sample exists (macOS `afconvert` or `ffmpeg`).
