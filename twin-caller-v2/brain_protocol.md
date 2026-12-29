# Twin caller brain protocol — fast back-and-forth (2026-12-28)

> SUPERSEDED IN PART by "One-voice fix" at the end: deploy mode is
> muse-only, one "One sec." filler at 2.5 s, brain timeout 25 s, no
> still-here/still-thinking/sorry-brain-slow, no novel say.json text.

Root cause of "greeting heard, question unanswered": the daemon was
already fast (say.json poll 0.05 s, filler at 0.7 s), but the parent
brain polled `heard.json` with **20–25 s sleeps**, past the daemon's
brain timeout. Replies landed stale or never. The fix is this protocol
plus the daemon's local instant brain — not more daemon speed.

## Honest latency budget (from when User stops talking)

| Stage | Time |
|---|---|
| Endpoint silence 0.65 s (0.1 s RMS window) + STT (greedy, temp 0, trimmed) | ~1–2.5 s |
| Filler "One sec." / "Got it." (pre-synthesised) | ~1.2 s — first words |
| Local-brain answer (name, age-in-Dec, connected, time…) | right after STT, precached TTS → **<4 s** |
| Parent detect: back-to-back heard.json reads, no sleep/other tools | one device-read round trip per poll |
| Parent compose reply | model-dependent, seconds — the bottleneck |
| say.json write → daemon poll | ≤0.05 s |
| TTS first chunk (≤48 chars; cache miss) | ~0.5–3 s (4.68 s once, cold) |

Brain timeout is **14 s from the heard.json `ts`** (after STT, not from
speech end), fillers at 1.2/5/10 s from speech end. Lowering the
timeout would only fail slow turns earlier; it does not speed up
successful replies, so it stays 14 s. A true Muse-brain answer
realistically lands ~5–10 s **if** the parent polls tight. It cannot be
guaranteed <4 s without a socket bridge / API brain on the Mac, which
does not exist today. Do not promise User otherwise.

## Watcher file contract (daemon → parent)

`~/Desktop/twin-caller/heard.json`, written atomically per turn:

```json
{"id": "<turn_id>", "turn_id": "<turn_id>", "text": "<transcript>",
 "ts": 0.0, "needs_brain": true, "local_reply": null,
 "brain_timeout_s": 14, "local_action": null,
 "reply_by_ts": 0.0, "max_reply_sentences": 2,
 "first_sentence_max_words": 8, "deadline_ts": 0.0}
```

- `needs_brain: false` → daemon already answered locally
  (`local_reply` shows what was said). **Do not write say.json.**
- `reply_by_ts` = `deadline_ts - 3 s`: land the say.json write by then
  so poll + first-chunk TTS still fit. Past `deadline_ts`, skip the
  reply entirely (daemon speaks its honest timeout fallback); a late
  write is dropped as stale anyway.
- `local_action: "end_converse"` → User said stop/bye; daemon ends
  its listening loop after the local reply. Stop polling.
- `daemon_status.json` now updates on every call-state transition
  (not just the 30 s heartbeat), but do **not** poll it inside the
  turn loop — heard.json is the only in-loop read. Check status once
  before triggering and once when the loop ends.

## Parent loop (exact)

Before triggering a call:

0. Read heard.json once, record its `turn_id` as the baseline (ignore
   that turn — it is from a previous call). Pre-draft short answers to
   the likely replies to your trigger message (yes / no / why / when)
   in your own context, so composing mid-call is pick-and-edit, not
   writing from zero. Then write trigger.json. **Always include
   `"ts": <epoch seconds now>`** (part A): a trigger older than
   180 s is refused as `trigger_expired` so a trigger written while
   the Mac slept never dials stale on wake. After the call, read
   `daemon_status.json` `last_outcome`: declined / busy /
   unavailable / no_answer / no_answer_ring_timeout /
   never_rang_timeout / hangup / bye_end name what happened.

While the call is live:

1. Read `~/Desktop/twin-caller/heard.json` via device files.read.
   **Back-to-back reads. No sleep, no other tool, no chat text between
   polls.** Each poll is one round trip; anything else in between is
   pure added latency.
2. If `turn_id` == last handled/baseline → immediately read again.
3. New `turn_id`, `needs_brain: false` → mark handled, read again.
   Do not compose, do not write say.json.
4. New `turn_id`, `needs_brain: true` → compose **now**, from the
   pre-drafted shapes below. Check `reply_by_ts` before writing.
5. Write `~/Desktop/twin-caller/say.json` via device files.write,
   exactly one write, exactly this shape:

   ```json
   {"id": "say-<turn_id>", "turn_id": "<same turn_id>", "text": "<reply>"}
   ```

   The id is deterministic per turn: if the write result is ambiguous,
   retrying with the same id is safe (daemon dedupes; a stale turn_id
   is dropped). Wrong/missing turn_id = dropped as stale (missing is
   legacy-accepted but never rely on it).
6. Immediately resume polling heard.json. Do not wait for
   confirmation, do not summarise to User mid-call unless asked.
7. Stop when `local_action: "end_converse"` is seen, User hangs up /
   says stop in chat, or status shows `in_call: false` on the
   end-of-loop check.

If a terminal on the Mac ever becomes available to the parent,
`brain_say.py --turn-id <id> "reply"` does the same write atomically,
refuses local-answered turns, and warns past `reply_by_ts`. Today the
parent has file read/write only, so steps 1+5 via device tools are
the route. No VM-side watcher can help: the parent's device tool is
the only bridge to the Mac files, so polling discipline is the lever.

## Precomposed reply shapes (compose = fill one slot)

Max 2 short sentences. First sentence ≤8 words and carrying the actual
answer, **or** a precached opener when the content sentence needs
synth time (opener plays instantly while sentence 2 synthesises —
speak() pipelines them):

- Direct: `Yes. <one short fact sentence.>`
- Direct: `No. <one short fact sentence.>`
- Status: `Got it. <status in ≤12 words.>`
- Explain: `Here is the thing. <one short sentence.>`
- Question back: `Good question. <one short question.>`
- Defer honestly: `I do not know yet. I will check in chat.`

Task confirmations are exact precache (one say.json write, instant):
"Done, task set. I will report in chat." / "Cancelled. Nothing
scheduled." / "I will check that and report in chat." Use verbatim
for task/cancel/check turns instead of composing a novel sentence.
Speed rule (2026-12-29, live 13-20 s): compose ONE sentence <=12
words, answer-first, no preamble; render/copy already parallel +
streaming, compose/poll is the bottleneck, so never deliberate,
search memory, or run other tools between heard and say.

Precached openers (instant first audio): "Got it." / "Good
question." / "Here is the thing." / "Yes." /
"No." / "Okay." No lists, no markdown, no monologues,
no numbers spelled as digits-heavy strings. If the honest answer needs
more than 2 sentences, say the headline and move detail to chat.

## What the daemon now handles alone (no parent needed)

Local instant brain, whole-utterance match only: name/full name, who
am I, who/what are you, who is this, are you an AI/human/robot, what
can you do, are you connected / is your brain connected (honest: call
connected, fast answer is local, does not prove main brain), are you
online/working/awake, can you hear me, hello, assalam alaikum, how
are you / how is it going, what's up, say something, test, thanks,
bye/stop (ends listening loop; User still hangs up), where do I live
/ what city (Example City — never current location), time/date/tomorrow/
month/year from the Mac clock, repeat/what did you say/slower
(repeats last line), louder (honest cannot).

December-2026 date-bounded (answer instantly in Dec 2026, fall through
to the brain from Jan 2027 — never stale): how old am I (example),
when are certificates (Mon/Wed/Fri 12:00, dated wording), when is gym
(morning, no fixed time, dated wording), what workout (A only).
Specific/next-instance questions ("next certificate", "gym tomorrow",
"am I in Example City", "what is my status") always go to the brain.
`TWIN_LOCAL_BRAIN=0` disables the local brain entirely (kill-switch).

## Still not solved / next lever if brain turns feel slow

- Parent detect+compose is the bottleneck; a Mac-side socket/API brain
  would be the real fix but needs CEO approval + credentials decision.
- Whisper beam=1 may garble names more; `TWIN_WHISPER_BEAM=3` trades
  speed back for accuracy. Endpoint 0.65 s may clip thoughtful pauses;
  `TWIN_SILENCE_SECS=0.8` reverts. `TWIN_WHISPER_VAD=0` A/Bs the VAD
  pass on already-trimmed audio. Change one lever per agreed test call.
- Prewarm marks ready after Whisper + fillers, then precaches ~50
  parts in priority order (identity/hear-me/name first) in the
  background, pausing while a call is active so it never contends
  with a live reply synth. One bad precache text is counted in
  status (`precache_errors`), not fatal. Kokoro synth is serialised
  behind a lock with a double-checked cache, so concurrent same-text
  requests synth once; cache hits never wait for the lock.
- Verify on the next approved call via TURN_TIMING / LOCAL_REPLY /
  BRAIN_WAIT_S / TTS_TIMING log lines; tune from those numbers.

## 2026-12-28 adversarial speed pass (offline, not deployed)

Daemon-side only; parent protocol above unchanged (deterministic
`say-<turn_id>` still the rule — the daemon now also drops exact
duplicate queued replies and caps the say queue at 8, so a retry with
a fresh id, or a legacy untagged duplicate, cannot be consumed as the
next turn's answer).

Measured on the VM (fake/offline, not live-call evidence):
local-intent decision 53-64 us -> 3-4.4 us (hoisted intent table,
one-pass normalisation, converse normalises once not 3x); endpoint
poll 80-130 us -> ~5 us (high-byte fast reject + early-exit RMS,
equivalence-tested vs the old RMS). These remove event-loop blocking
and CPU heat on the Mac; they do not change the seconds-scale budget
above, which is still STT + parent detect/compose + TTS.

Latency/clipping changes: listen settle 0.3 -> 0.12 s (the 0.3 s
speak tail already elapsed; a fast reply was buffered then cleared),
endpoint poll 30 -> 20 ms, STT pre-roll 0.3 -> 0.45 s and tail-keep
0.2 -> 0.35 s so quiet onsets/endings are not clipped. Barge-in
during twin's speech is still not implemented: speech while twin
talks is cleared as echo tail. Filler/reply overlap is still bounded
by the queued filler frame (<1 s); a ready reply never waits for
filler synth, only for already-queued audio.

Robustness: TTS cache bounded by bytes (16 MiB) as well as entries,
comma/period key variants hit the precache, Daniel fallback temp
files are unique/cleaned and never cached (including via prewarm),
say/trigger watchers retry a partial-write parse instead of
swallowing it or spamming errors, log writes are locked with
byte-counter rotation, converse cap 10 -> 50 turns (10 released call
state mid-call), one sentence's TTS failure skips that sentence
instead of killing the loop, echo guard compares against the whole
reply, curly-apostrophe/salaam Whisper variants match local intents.
`daemon_status.json` gains `precache_cached/errors` and `stats`
(cache hit/miss, local/brain/echo/timeout turns); TURN_TIMING now
logs stop/bye turns too. Safety unchanged: ack-only, exact allowlist,
no auto-ring, local brain whole-utterance only (yes/no/delete/call-me
still fall through to the brain).

## Streaming say-parts (2026-12-28)
Parent may write part 1 first: {"id":"say-<turn>-0","turn_id":"<turn>","text":"Good question.","part_index":0,"final":false}
then later parts same turn_id, part_index 1..n, final:true on last.
Or one write {"parts":["opener","content"]}. Daemon speaks part 0
immediately, then drains same-turn parts (max 3 s wait) before
listening again. Single final reply = zero added latency.

## Natural assistant-call flow (2026-12-28, offline)

User: calling must feel like an actual assistant calling, not a
generic announcement. State machine:
`twin-caller-bridge/conversation_flow.py` (pure, parent-side);
bridge greetings now open non-urgent calls with wellbeing only.

Parent run-book for a necessary/update call:
1. Before triggering, build `ConversationFlow(updates=[...],
   category=..., mood=casual|warm|serious, seed=<vary>)`. Updates
   are short spoken lines; message updates use
   `bridge.build_update_line` (platform + sender only, never content).
2. Trigger message = `flow.greeting()` (bridge `build_greeting`
   already returns this shape). Non-urgent: "Hey User, it's RingBrain.
   How are you doing?" Urgent/blocked: "Hey User, it's RingBrain. Quick
   one. <brief reason>. Are you able to talk for a minute?" Wake:
   direct. Never dump reason/updates before consent except urgent;
   never a robotic "ten pm reminder" opening.
3. Each heard turn: `result = flow.handle(transcript, now_perth)`.
   Speak `result.reply` via say.json (same turn_id rules above).
   Flow responds to his wellbeing answer, then asks "Are you busy?
   I have some updates. Want me to tell you what's going on?"
4. Yes: updates delivered one by one with acknowledgement between
   each, then "Anything else?", polite end. A real question
   mid-update returns `needs_brain=True`: answer it (≤2 sentences),
   then speak `flow.resume().reply` next turn.
5. Busy/no: flow asks when to call back, parses spoken time
   (in 30 minutes / 8pm / tomorrow morning at 8 / after gym ->
   clarify), confirms exact Example City date/time. On his yes it emits
   `result.intent` (`call_reminder_intent`, dedupe_key,
   `scheduled: false`). Parent then schedules the cron call-reminder
   (dedupe on dedupe_key: same key already scheduled = do not
   double-schedule) and confirms in chat. Until then, never claim
   it is scheduled; the flow only says "I'll set that up and
   confirm in chat."
6. Quiet hours 23:00-07:00 Example City: a callback time inside quiet
   hours is refused by the flow with a 7am-or-chat choice (wake
   excepted). Past/ambiguous times clarify, never guess silently.
7. Voice yes/no/snooze = acknowledgement only. It never approves
   deleting, deploying, paying, messaging anyone, or sharing
   secrets; such decisions happen in chat after the call.

## Muse-voice audio (2026-12-28, offline, not deployed)

Honest scope: live Muse voice conversation is NOT exposed to the
Linphone daemon. What works: parent Muse renders its own default
TTS voice parent-side (`/opt/hatch/bin/tts speak`, measured greeting
render 5.34 s; stream first byte 0.66 s, total 1.33 s short line),
copies audio to the Mac, daemon plays it. Spoken text stays inside
Muse's own TTS service — no Microsoft/Edge, no third party.

### Parent steps (exact)
1. Precache before triggering (greeting, fillers "One sec."/"Got
   it."/"Still here."/"Still thinking.", likely update lines):
   render each line, build manifest with `muse_voice_manifest.py
   --kind precache`, copy audio to
   `~/Desktop/twin-caller/audio_inbox/<id>.mp3`, copy manifest to
   BOTH `audio_inbox/<id>.precache.json` (restart reload) and
   `say_audio.json` (live load). Poll `say_audio_ack.json` for
   status `precached`. Precache is the latency win: zero synth on
   the call for those lines.
2. Greeting: either precache the exact opening text (daemon cache
   hit) or put `opening_audio` manifest inline in trigger.json.
   Keep greeting short — sample greeting decoded 9.08 s is too long;
   target one breath, then listen.
3. Live brain turn: compose reply, render Muse TTS in VM, build
   manifest (`--turn-id <turn_id> --id muse-<turn_id>-0 --final`),
   copy audio FIRST to `audio_inbox/`, then manifest to
   `say_audio.json`. Resume heard.json polling immediately; do not
   wait for ack mid-turn. Ack `queued` then `played`/`interrupted`
   lands in `say_audio_ack.json` for post-call verification.
4. Streaming parts: part 0 short opener (precached text say.json is
   fastest), later Muse-audio parts part_index 1..n, final=true on
   last. Daemon drains same-turn parts in order.
5. Stop: write `say_audio_stop.json` {"stop_id": "<id|turn_id|all>"};
   chunked playback stops between 0.5 s chunks. User saying stop
   is still only heard after playback ends (no listen-while-speaking
   yet) — keep Muse lines short.
6. Fallback is automatic: missing/invalid/expired/hash-mismatch
   audio with text+turn_id -> daemon speaks text via active preset
   (Edge/Kokoro/Daniel) and acks `fallback` with reason. Never
   re-send the same id; retry needs a fresh id.

### Latency budget (Muse voice)
Precache hit: ~0 synth, daemon poll <=0.05 s, first audio immediate.
Live render: parent detect+compose (bottleneck, as before) + TTS
stream ~0.66 s first byte / ~1.33 s short line total (parent
measured) + device copy round trips (audio + manifest, unmeasured
on Mac) + daemon validate/decode (MP3 afconvert, ~10-100 ms) +
poll <=0.05 s. Realistic brain-turn first audio ~6-12 s with tight
polling; filler (precached Muse voice) covers at ~0.7 s. Do not
promise <4 s brain replies. Brain timeout stays 14 s from heard ts:
land manifest by reply_by_ts or skip (daemon fallback speaks).

### Validation / safety
Path confined to audio_inbox/ basename, MP3/WAV magic, <=4 MiB,
<=30 s decoded, SHA-256 + bytes exact, expiry/age enforced, turn_id
required for say. Live audio deleted after played/interrupted;
precache retained + rotated (64 files / 64 MiB). Status:
daemon_status.json `muse_voice {enabled, entries, bytes}`.
Kill-switch TWIN_MUSE_VOICE=0. Voice ack-only rule unchanged.

## One-voice fix (2026-12-28, User live feedback, offline)

User heard three voices: Muse greeting, deep Kokoro local/brain,
fast time-compressed fillers, plus repeated "still here / still
thinking / sorry brain slow". Deploy mode is now
`TWIN_MUSE_VOICE_ONLY=1`, `TWIN_BRAIN_TIMEOUT=25`,
`TWIN_FILLER_AFTER=2.5` (installer sets all three).

Rules in muse-only mode:
- Every spoken path (greeting, local intent, filler, timeout, brain
  reply, invalid-audio fallback) uses exact Muse audio only.
  Missing exact sentence -> closest precached Muse line once, else
  silence. Never Kokoro/Edge/Daniel, never trimmed/compressed filler.
- Local bypass only when exact Muse audio exists for every sentence.
  Dynamic time/date/repeat without exact audio: `needs_brain=true`,
  parent renders Muse TTS. Do not write novel text to say.json;
  say.json text is only for exact precached lines. Novel replies go
  through say_audio.json (render -> copy audio -> copy manifest).
- Exactly one filler: natural-speed "One sec." at 2.5 s from speech
  end. No still-here/still-thinking. Brain timeout 25 s from heard
  ts; timeout line "I missed that one. Say it again." once
  per call, later timeouts silence.
- Invalid Muse audio ack is `rejected` with
  `muse_only_no_text_fallback:<reason>`; parent polls ack, re-renders
  fresh id inside the 25 s window. No text-TTS fallback voice.
- Precache before deploy/call: `render_muse_precache.py` renders all
  137 exact sentence parts (filler + common + local + flow). Copy
  each MP3 to audio_inbox/, manifest to audio_inbox/<id>.precache.json
  and live-load via say_audio.json one by one; verify
  daemon_status.json `muse_voice.only=true`, `precache_missing=0`.
- Parent speed: pre-draft replies, back-to-back heard.json polls (no
  sleep/other tools), compose one short line, render Muse TTS
  (stream first byte ~0.66 s measured), copy audio then manifest,
  resume polling immediately. Precache greeting/flow/update lines so
  first audio is instant; live render only for novel content.

## Daemon-local flow fix (2026-12-28, User live feedback, offline)

User: greeting good, slight cutting at start, responding slow.
Busy/no -> "One sec." + 11 s updates; "anything else" -> "One sec."
then no response. Wants name/age-quick normal answers.

Root cause: common flow turns were parent-brain turns (detect +
compose + Muse TTS render + two device copies), and the parent
ended its turn mid-call. Fix: those turns are now daemon-local.

### Trigger (flow calls)
Pre-render update sentence parts first:
`render_muse_precache.py --update-text "..." --update-text "..."`
copy each part MP3 -> audio_inbox/<id>.mp3, manifest ->
audio_inbox/<id>.precache.json + live-load say_audio.json, verify
precache_missing=0. Then trigger:
```json
{"id":"<unique>","flow":true,"message":"Hello User.",
 "category":"done","updates":["GitHub check is tonight.",
 "Ten pm update call is set."]}
```
Updates may instead be `{"text":"...","audio":{<precache manifest>}}`
for whole-update exact Muse audio. Daemon logs
`FLOW_TRIGGER updates=N precache_missing=M` before dialling.

### Daemon-local turns (no parent, no filler)
Hello User -> his "how are you" -> "I am good. How are
you?" -> wellbeing answer -> empathy + busy ask -> yes/not busy ->
updates instantly -> ack/thanks -> anything else -> no/nothing ->
polite end. Busy -> "When should I call you back?" -> spoken-time
parse + confirm locally -> yes writes `callback_intent.json`
(call_at Example City, dedupe_key, scheduled=false, voice_ack_only) and
heard.json `flow_intent`. Name/age/hear-me local intents preempt
without advancing flow. Only real questions set needs_brain=true;
after the brain answer the daemon speaks the flow resume line
(busy ask / anything else / when / confirm) in the same turn.
If an update/confirm line was not precached, heard.json carries
`flow_reply_hint` = exact line for the parent to render; daemon
never speaks silence/closest-line for it.

### Filler + greeting start
No filler on local/flow turns. Brain turns only: one "One sec."
if no brain reply 4 s after speech end (`TWIN_FILLER_AFTER=4`).
Opening: media-stable gate, then first frame gets 0.8 s silence
pad + 80 ms fade-in (`TWIN_OPENING_PAD_SECS/FADE_MS`), so RTP
settling eats silence, not "Hello".

### Dedicated call operator (parent, mandatory)
One operator owns the whole call: pre-render updates, trigger,
then back-to-back heard.json polls until flow_done/end_converse/
hangup. Never end the turn, never chat/sleep/other tools mid-call.
Reply only to needs_brain=true turns (render Muse audio, copy
audio then manifest, resume polling). On flow_intent: schedule
callback cron (dedupe_key), confirm in chat after call. Voice
yes = acknowledgement only, never sensitive approval.

## Any-question operator fix (2026-12-28, User: "scripted, One sec then nothing")
Root causes: parent ending turn mid-call; single say_audio.json
overwrite race between parts; 3 s part-drain dropping novel answers
still rendering. Fixes (offline, needs deploy):
- Daemon: batch manifest {"id":batch,"parts":[manifest...]} = one
  atomic commit; drain waits TWIN_PART_WAIT_SECS=20, sorts/dedupes by
  part_index, final-first safe.
- Parent: ONE dedicated operator, session start before trigger,
  back-to-back heard.json polls whole call, NEVER end turn/chat/sleep.
  Every needs_brain turn (any question): compose <=2 short sentences
  first carries answer -> call_operator.py render (parallel stream
  TTS, first part <=8 words, measured 1.63 s total vs 4.07 file mode)
  -> copy audio files -> copy batch manifest LAST -> resume polling.
  Mark handled; log latency. Ack rejected/expired: recovery line,
  fresh id, same turn, stay polling.
- Local intents stay instant; they are not a script limit - anything
  else goes brain with exact turn correlation.
Honest: live Muse voice conversation not exposed; Muse TTS rendered
parent-side. Speed floor = STT + detect + compose + ~1.6 s render +
copies. No <4 s guarantee.

## 2026-12-28 aggressive cycle 2 (offline, not deployed)
Operator: true streaming TTS, part-0 commit first (precached opener
~0.001-0.004s commit-ready vs ~2s batch), render cache, partial-failure
renumber+closer, poll heartbeat/POLL STALE, p50/p95 latency auto-log.
Daemon default-on: Whisper warmup, endpoint tracker (equiv), silent/
unheard streak end, converse watchdog 240s, STT timeout 30s, wake-gap
60s, watchdog restart idle-only on unverified>180s/models>300s.
Env-gated OFF pending agreed test: TWIN_BARGE_IN, TWIN_ADAPTIVE_ENDPOINT,
TWIN_SPECULATIVE_STT. One One-sec max, Muse-voice-only unchanged.
Audit floor: novel Q ~4-6s even perfect polling (endpoint .65+STT+
compose+render+copies); parent detect unbounded = bottleneck.

## Cycle3 (2026-12-28, offline)
- Filler pre-armed at speech end, gated on brain classification:
  local/flow never hear it; brain turn fires at speech_end+4s or
  immediately on late classification.
- Ack truth is say_audio_ack_history.jsonl (ack_seq order);
  latest say_audio_ack.json can mask a rejection. Operator:
  call_operator.py ack --history ... --expected id,id ->
  recover/wait/done, rejection wins, duplicate/stale benign.
- Partial-write retry 0.1s (log throttled 1s) for trigger/say/
  say_audio watchers; changed stamp retries immediately.
- All spoken paths use streaming/precache: greeting, local, flow,
  updates, callback, filler, timeout, recovery precached Muse;
  novel brain = stream commit part0 first, rest batch, 20s drain.

## Free-conversation fix (2026-12-28 v3 report)
After greeting/wellbeing/busy-ask, conversation is FREE: any
utterance goes to brain except obvious yes/now/tell-me (updates,
exactly once), busy/callback, ack, bye, name/age/hear-me local.
No resume prompt after a brain answer, no anything-else loop.
heard.json carries updates_pending/updates_delivered. Brain first
word: daemon precached opener "Got it."/"Okay." at
1.2 s from speech end if no reply yet; answer one sentence.
Speculative STT truth: engine config (env > Mac profile) is the
single source for endpoint loop + status; log SPECULATIVE_EFFECTIVE.

## Aggressive operator cycle (2026-12-28, offline, no ring/deploy/Mac copy)
Supersedes every "2 sentences" shape above for brain replies.
- Brain answer = ONE sentence, <=14 words (hurry 12, critical 8),
  answer first, detail to chat. `novel_hint`/`classify_heard`
  enforce shape; `fast_operator.shorten` merges ack polarity
  ("Yes. X." -> "Yes, X.", previously the answer sentence
  was dropped), drops preamble, keeps ?/! and never truncates
  away a negation.
- Single-part render: an 11-14 word sentence used to chunk into
  2 audio parts (3-4 Mac writes); `plan/render(single_part=True)`
  = 1 render + 2 writes novel, 1 write fact/precached-on-Mac.
  Precache index cached by signature: detect fact hit 15.4 ms ->
  ~0.7-3 ms; plan+render no longer re-parse ~214 manifests twice.
- Fact bank guards: explicit identity/schedule questions only.
  "Friend's name", brother's age, workout PR, "call my mum",
  course-change opinion etc. now go to brain, not wrong canned
  answers. Dated facts expire (driving test 2026-12-29 10:35
  Example City, GitHub tonight, age at 2027-01-01) and fall through.
- Garbled recovery: [Music]/[BLANK_AUDIO]/filler-only/hallucination
  ("thanks for watching")/dangling fragments -> precached
  "Say that again." (1 write via detect answer_plan),
  then "Still missed it, try once more.", then
  "Let us finish that in chat." + end_after (no loop).
  Plain "thank you" is an ack ("Anytime."), not garble.
  Parent tracks garbled_streak, resets on a clean turn.
- New precache lines rendered VM-side in operator_precache
  (workout/playlist one-sentence, recovery escalation, RECOVERY):
  deploy must live-load them + verify precache_missing=0.
  Daemon heard.json still advertises max_reply_sentences=2 /
  first_sentence_max_words=8 (daemon file, not touched here);
  operator rule is stricter (1 sentence) and wins parent-side.
- Latency sim (`fast_operator.py sim`, exact v3 transcript +
  40 seeded random turns): routes local 9 / fact 5 / novel 36 /
  garbled 3, max 2 writes, all answers one sentence. Modelled
  (assumed STT 1.0 s, poll 1.5 s, compose 2.5 s, render 0.9 s,
  copy 0.35 s/write, seeded jitter): brain first word p50/p95
  1.2 s (daemon opener), novel answer-ready p50 6.7 s / p95
  7.8 s, fact p50 2.2 s. Poll+compose remain the unbounded
  parent stages; sim is not live evidence.

## Thinking faster (2026-12-28, offline)
Code cannot speed parent model thinking. Route around it:
think_fast.think_plan(heard) first every brain turn. Fact/
precomputed/recovery = zero compose, answer ready to render/copy.
Novel = template_fill: pick shape, fill ONE slot, one sentence
<=14 words, fast_operator.answer (2 writes), resume polling.
Poll tight back-to-back, no sleep/other tool/chat between polls.
Opener "Got it." ~1.2s caps silence, not thinking.
Modelled: old novel 6.6s, template 4.0s, zero-compose 1.75s.


## RingBrain wording + speed (2026-12-29)
Never speak friend; assistant is RingBrain. Fillers rotate Mm/Yeah/Alright, one sec at 0.5s. Endpoint silence 0.45s, speculative STT 0.20s, listen settle 0.05s, speak tail 0.12s. Brain reply one sentence <=12 words; local/fact first audio target 2-4s, novel brain depends on parent compose.

## Inbound wake (2026-12-29)
PIN verified -> daemon POSTs wake (event/wake_id/ts only, no PIN/transcript) to random-secret ntfy topic on ntfy.example.com (ntfy.sh unreachable from VM) + writes inbound_wake.json. Hook assistant-inbound-wake polls every 5s, dedupes wake_id, wakes RingBrain operator to poll heard.json immediately. Honest limit: hook launches a Muse worker agent with RingBrain persona/protocol, not the literal main-chat turn; main chat cannot auto-join a call. No worker mention on call.

## Callback exact (2026-12-29)
Spoken "call me after/in X minutes" in any state: daemon parses
locally, replies precached confirm, persists callback_schedule.json,
wakes operator 45s early (callback_due_soon), writes trigger.json at
exact call_at and dials. No cron, no texting, no confirm roundtrip.
Fires within X+3min grace after restart/in-call wait; stale dropped.
"cancel it" clears schedule. Operator never schedules callbacks.
