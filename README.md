# RingBrain

My first project: a personal AI assistant that can call my phone and talk
back. A Mac-hosted SIP/Linphone daemon rings the owner's phone, speaks in a
pre-rendered assistant voice, transcribes replies locally
(whisper.cpp / faster-whisper), and answers through an assistant brain via
atomic JSON files. Script lines are a fast lane only; any question outside
the script goes to the brain and is answered normally, even if slower.

Built over about two weeks of live test calls: greeting, how-are-you,
busy/update flow, free conversation, tasks given on the call (check email,
schedule a callback, send a message) executed and reported back in chat,
and "hang up" / "bye" ending the call.

## What works

- Outbound calls on explicit owner approval or a scheduled approved call.
- Inbound calls gated by a spoken/keypad PIN (fail-closed, lockout after
  repeated failures; PIN stored only as a salted hash on the Mac).
- One consistent assistant voice; ~400 precached lines (greetings, fillers,
  acknowledgements, byes, common facts, task confirmations) rotate with
  variety and never repeat back-to-back.
- Script/local answers in about 1-2 s; novel brain answers measured
  4-8 s live (down from 13-20 s).
- "Call me after five minutes" spoken on a call: the daemon schedules and
  dials itself at the requested time (grace up to +3 minutes, then drops
  stale instead of ringing late). No texting needed to schedule.
- Teardown guard: a closing SIP leg cannot wedge the daemon or admit a
  new call early; idle-timeout hangups fixed.

## Known limit (the end of this project, for now)

The main assistant conversation cannot auto-wake itself when a call comes
in or a scheduled callback fires. A wake hook launches an operator agent
with the assistant persona/protocol to answer brain turns, pre-warmed
before scheduled callbacks where possible. That operator is slower and
has less context than the main conversation. This is a platform limit,
confirmed by external code review (see issue history); repo code cannot
inject an event into the already-open main conversation. A hosted,
always-awake brain would remove the limit, at a cost.

## Layout

- `twin-caller-v2/` — daemon, call/fast/think operators, script library,
  voice manifest/precache renderer, watchdog, installers, tests,
  brain protocol.
- `twin-caller-v3/` — whisper.cpp STT backend, speed profiles, installer,
  tests, third-party attribution.

## Privacy / secrets

This snapshot is sanitised: personal names, SIP usernames, local paths and
personal facts are replaced with examples (`user_example`,
`assistant_example`, `/Users/YOUR_USERNAME`, `YOUR_RANDOM_TOPIC`).
No passwords, tokens, PINs, audio, precache zips, logs, transcripts, or
heard/say runtime files are included. Real credentials must come from the
owner's Keychain / secure vault at install time; never commit them.

## Install notes (owner only)

1. Create two free Linphone accounts (assistant + owner); sign the owner
   account into Linphone on the phone.
2. Copy daemon files to `~/Desktop/twin-caller/` on the Mac, restore real
   SIP usernames/paths/topic from examples, store the assistant password
   in Keychain, set the inbound PIN with `set_inbound_pin.sh`.
3. Run `install_daemon_v2.sh`, then `install_v3_whispercpp.sh`.
4. Keep Mac plugged in, lid open, prevent-sleep on power adapter.
5. Ring only on explicit owner approval / scheduled approved call.
   Voice yes/no is acknowledgement only, never approval for payments,
   passwords, deletion, deployment, or messaging third parties.

## Licence

All rights reserved by the owner. Third-party
components keep their own licences; see `twin-caller-v3/THIRD_PARTY.md`.
