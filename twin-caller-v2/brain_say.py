#!/usr/bin/env python3
"""Brain-side helper: write say.json atomically with the current turn_id.

Usage (on the owner's Mac, in twin-caller folder):
  .venv/bin/python brain_say.py "reply text here"
  .venv/bin/python brain_say.py --turn-id 3-1-1734432000000 "reply text"

Prefer --turn-id with the exact turn_id read from heard.json: reading
heard.json again here races the next turn. If heard.json says
needs_brain=false for that turn, the daemon already answered locally
and this refuses to write a stale reply (override with --force).
See brain_protocol.md for the full parent polling loop. Reply fast:
the daemon stops waiting at heard.json deadline_ts (14 s after the
transcript payload); land the write by reply_by_ts (deadline - 3 s)
so poll + first-chunk TTS still fit. Reply shape: max 2 short
sentences, first sentence <=8 words or a precached opener
("Got it, friend." etc.) — this helper warns, never blocks, on shape.
"""
import json
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).parent


def main(argv: list[str]) -> None:
    turn_id = None
    force = False
    words: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--turn-id" and i + 1 < len(argv):
            turn_id = argv[i + 1]
            i += 2
        elif arg == "--force":
            force = True
            i += 1
        else:
            words.append(arg)
            i += 1
    text = " ".join(words).strip()
    if not text:
        raise SystemExit('usage: brain_say.py [--turn-id ID] "reply text"')
    heard = {}
    try:
        heard = json.loads((HERE / "heard.json").read_text())
    except Exception:
        pass
    if turn_id is None:
        turn_id = heard.get("turn_id")
    if (not force and heard.get("turn_id") == turn_id
            and heard.get("needs_brain") is False):
        raise SystemExit(
            "SKIP_LOCAL turn already answered locally: "
            f"{heard.get('local_reply')!r} (use --force to override)")
    deadline = heard.get("deadline_ts")
    if (heard.get("turn_id") == turn_id and isinstance(deadline, (int, float))
            and time.time() > deadline):
        print(f"WARN past deadline_ts by {time.time() - deadline:.1f}s; "
              "daemon may drop this as stale", flush=True)
    reply_by = heard.get("reply_by_ts")
    if (heard.get("turn_id") == turn_id
            and isinstance(reply_by, (int, float))
            and isinstance(deadline, (int, float))
            and reply_by < time.time() <= deadline):
        print("WARN past reply_by_ts; TTS may not fit before deadline",
              flush=True)
    # Shape warnings only: a long reply still beats a missed deadline.
    sentences = [s for s in text.replace("?", ".").replace("!", ".")
                 .split(".") if s.strip()]
    if len(sentences) > 2:
        print(f"WARN {len(sentences)} sentences; protocol max is 2",
              flush=True)
    if sentences and len(sentences[0].split()) > 8:
        print("WARN first sentence >8 words; first audio will be slower",
              flush=True)
    payload = {"id": f"say-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}",
               "text": text}
    if turn_id:
        payload["turn_id"] = turn_id
    tmp = HERE / "say.json.tmp"
    tmp.write_text(json.dumps(payload))
    tmp.replace(HERE / "say.json")  # atomic; daemon polls every 0.05 s
    print("SAY_WRITTEN", payload["id"], "turn", turn_id)


if __name__ == "__main__":
    main(sys.argv[1:])
