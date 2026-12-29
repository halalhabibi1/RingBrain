# RingBrain

A free, personal AI phone assistant that can call your phone, talk back,
answer questions, schedule callbacks, and do tasks you give it on the call.

RingBrain runs on a Mac at home. A background program (the daemon) signs in
to a free Linphone (SIP) account, rings your phone, speaks in one consistent
assistant voice, listens with local speech recognition (whisper.cpp), and
answers through an AI assistant "brain" connected by simple JSON files.

Simple version: your phone rings, you talk normally, RingBrain talks back.

Built over about two weeks of live test calls. This was my first project.

## What it can do

- **Call you** when you ask it to, or at a scheduled time you approved.
- **Talk naturally**: greeting, "how are you", are-you-busy check, updates,
  then free conversation. It is not a fixed script.
- **Answer questions**: common lines are pre-recorded (precached) and play
  almost instantly (about 1-2 seconds). Anything outside the script goes to
  the AI brain and is answered normally, measured at about 4-8 seconds live.
- **Do tasks from the call**: for example "check my email", "send a message",
  or "call me after five minutes". Tasks are done after the call and
  reported back in chat.
- **Call you back on time**: say "call me after five minutes" on a call and
  the daemon schedules and dials itself at that time (up to +3 minutes grace,
  then it drops the call instead of ringing late). No texting needed.
- **Take your calls**: you can call RingBrain. Inbound calls are protected
  by a PIN you say or type on the keypad. Wrong PINs lock inbound for
  15 minutes. No PIN set means inbound stays off (fail-closed).
- **Hang up properly**: say "bye" or "hang up" and it says bye and ends
  the call.
- **Sound like one person**: greetings, fillers ("Mm, one sec"), answers and
  byes all use the same voice, with variety so it does not repeat the exact
  same line back-to-back.

## How it works (the basics)

1. The daemon on the Mac registers as the assistant's Linphone account.
2. To call you, it dials your Linphone account. Your phone rings in the
   Linphone app.
3. You speak. whisper.cpp turns your speech into text on the Mac.
4. Common lines are answered locally from precached voice audio (fast lane).
   Everything else is written to `heard.json` for the AI brain/operator,
   which writes a reply the daemon speaks.
5. Tasks and callbacks from the call are executed and reported in chat.

The script is only a fast lane. It never limits what you can ask: any
question outside the script goes to the brain, even if it takes longer.

## What you need

- A Mac that can stay plugged in with the lid open (tested on an M1 MacBook
  Air, 8 GB RAM). The screen can turn off; the Mac must not sleep.
- An iPhone or Android phone with the free Linphone app.
- Two free Linphone accounts: one for you, one for the assistant.
  Create them at https://www.linphone.org (SIP accounts on
  `sip.linphone.org`).
- Python 3 with a virtual environment on the Mac, plus the daemon's
  dependencies (Pipecat SIP transport, whisper.cpp via pywhispercpp).
- An AI assistant/operator that can read `heard.json` and write replies
  (see `twin-caller-v2/brain_protocol.md`). RingBrain is the phone layer;
  bring your own brain.
- Your own precached voice lines, rendered with your chosen text-to-speech
  voice (see `twin-caller-v2/render_muse_precache.py`). No audio is included
  in this repo.

This is a personal project snapshot, not a one-click app. Expect to adapt
names, paths and accounts to your own setup. The code uses placeholders like
`user_example`, `assistant_example`, `/Users/YOUR_USERNAME` and
`YOUR_RANDOM_TOPIC` — replace them with your own values locally, and never
commit your real ones.

## Linphone setup

1. Create two accounts at linphone.org, for example:
   - You: `sip:your_name@sip.linphone.org`
   - Assistant: `sip:your_assistant@sip.linphone.org`
2. Install Linphone on your phone and sign in with **your** account.
   Allow notifications/microphone so calls ring and you can talk.
3. Keep the assistant account for the Mac daemon only. Do not sign it in
   on your phone at the same time, or calls may ring the wrong place.
4. Store the assistant account password in the Mac Keychain / your secure
   vault. Never put passwords in code, chat, or GitHub.

## Install (Mac)

1. Clone this repo and copy the caller files to the daemon folder:

   ```bash
   mkdir -p ~/Desktop/twin-caller
   cp twin-caller-v2/*.py twin-caller-v2/*.sh twin-caller-v3/*.py \
      twin-caller-v3/*.sh ~/Desktop/twin-caller/
   cp ~/Desktop/twin-caller/daemon.py ~/Desktop/twin-caller/daemon_v2.py
   ```

2. Replace the placeholders in your local copies:
   - `assistant_example` / `user_example` with your Linphone usernames
   - `/Users/YOUR_USERNAME` with your Mac username/home path
   - `YOUR_RANDOM_TOPIC` with your own random wake topic (or leave wake off)
   - Set `TWIN_TIMEZONE` to your timezone, e.g. `Australia/Perth`
3. Create the Python environment the installers expect:

   ```bash
   cd ~/Desktop/twin-caller
   python3 -m venv .venv
   .venv/bin/python -m pip install --upgrade pip
   ```

   Install the daemon dependencies (Pipecat with SIP support) into `.venv`
   following `twin-caller-v2/brain_protocol.md` and the installer checks.
   The installer preflight will tell you what is missing before it changes
   anything.
4. Render your precached voice lines into `~/Desktop/twin-caller/audio_inbox/`
   with `render_muse_precache.py`, so greetings/fillers/common answers play
   instantly in one voice.
5. Set your inbound PIN (stored only as a salted hash, never plaintext):

   ```bash
   /bin/bash ~/Desktop/twin-caller/set_inbound_pin.sh
   ```

6. Run the installers (they back up first, verify, and roll back on failure;
   they do not place a call by themselves):

   ```bash
   /bin/bash ~/Desktop/twin-caller/install_daemon_v2.sh
   /bin/bash ~/Desktop/twin-caller/install_v3_whispercpp.sh
   ```

   Success looks like the daemon reporting registered, health ready,
   `can_call=true`, and `precache_missing=0`.
7. Keep the Mac plugged in, lid open, with "prevent automatic sleeping on
   power adapter" on. If the Mac sleeps, closes, or reboots to the login
   screen, RingBrain cannot ring until it is awake and logged in again.

## Usage

- **Get a call**: approve/schedule a call through your assistant, or say
  "call me after five minutes" during a call for an exact callback.
- **Call RingBrain**: call the assistant's Linphone account from your phone,
  then say your PIN digits slowly (or type PIN + `#`). After that, just talk.
- **On the call**: ask anything, give tasks ("check my email after this"),
  or say "bye" / "hang up" to end.
- **Safety rule**: a spoken yes/no is only acknowledgement. It never
  approves payments, passwords, deletions, deployments, or messaging other
  people. Those decisions happen in chat, with explicit approval.
- Only ring people who asked for the call. No spam, no robocalls.

## Limits (honest)

- **Auto-wake limit**: the main assistant conversation cannot wake itself
  when a call arrives or a callback fires. A wake hook launches an operator
  agent with the assistant persona/protocol to answer brain turns,
  pre-warmed before scheduled callbacks where possible. That operator can be
  slower and has less context than the main conversation. This is a
  platform limit, not a code bug; a hosted, always-awake brain would remove
  it, at a cost.
- **Speed**: script/local answers about 1-2 seconds; novel brain answers
  about 4-8 seconds live. Hearing you, thinking, rendering voice and copying
  audio all take time.
- **Host**: free means your Mac is the server. Asleep/offline Mac = no calls.
  A phone cannot host the daemon (mobile OSes suspend background apps).
- **Hearing**: speech recognition can garble names and quiet/fast speech,
  especially in noise. Say it again if it misses.
- **Identity**: Linphone does not send a trustworthy caller-identity header
  here, which is why inbound uses a PIN instead of trusting the caller ID.
  Do not remove the PIN gate.
- **Not turnkey**: accounts, voice lines, brain/operator wiring and
  placeholders are yours to set up. Read `brain_protocol.md` before running.

## Project layout

- `twin-caller-v2/` — daemon, call/fast/think operators, script library,
  voice manifest/precache renderer, watchdog, installers, tests,
  brain protocol.
- `twin-caller-v3/` — whisper.cpp speech-to-text backend, speed profiles,
  installer, tests, third-party attribution (`THIRD_PARTY.md`).

## Tests

Offline tests live next to the code (`test_*.py` in both folders) and cover
the daemon, script library, operators, PIN gate, wake, callback timing,
teardown, SIP identity and installer config. Run them with your venv Python
before deploying changes, for example:

```bash
.venv/bin/python twin-caller-v2/test_daemon_v2.py
.venv/bin/python twin-caller-v2/test_script_library.py
.venv/bin/python twin-caller-v2/test_inbound_pin.py
```

## Privacy and secrets

This snapshot is sanitised: personal names, SIP usernames, local paths and
personal facts are replaced with examples. No passwords, tokens, PINs,
audio, precache zips, logs, transcripts, or heard/say runtime files are
included, and `.gitignore` keeps runtime files out. Keep it that way:
credentials belong in Keychain/your secure vault, the PIN only as its hash
file on your Mac, and transcripts/logs stay local.

## Contributing

Issues and pull requests are welcome, especially:

- faster brain-turn latency without making answers feel scripted
- better speech understanding (names, accents, noisy rooms)
- cleaner first-time setup for new users
- wake/operator improvements within the auto-wake limit above

Please keep contributions safe by default: no auto-ringing without explicit
owner approval, PIN gate stays fail-closed, no secrets or personal data in
code/tests, and add or update offline tests for behaviour changes. Describe
what you tested live vs offline — do not claim a call worked if it was only
simulated.

## Licence

RingBrain Noncommercial License — see [LICENSE](LICENSE).

You can use, copy, edit, improve and share this project for free,
noncommercial purposes. You cannot sell it, charge for it, or use it
commercially (for example as a paid product/service, or in a business to make
money) without written permission from the copyright holder first. This is
my hard work — build on it, make it better, share your improvements under
the same noncommercial terms, and keep the copyright and licence notice.

Third-party components keep their own licences; see
`twin-caller-v3/THIRD_PARTY.md`.
