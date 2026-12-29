#!/usr/bin/env python3
"""Parent-side helper: build a say_audio.json manifest for Muse TTS audio.

Usage (VM, after rendering with /opt/hatch/bin/tts):
  python3 muse_voice_manifest.py --audio reply.mp3 --text "Hey friend." \
      --turn-id <turn_id> --id muse-<turn_id>-0 [--part-index 0] [--final]
  python3 muse_voice_manifest.py --audio one-sec.mp3 --text "One sec." \
      --kind precache --id muse-precache-one-sec

Prints JSON with manifest + copy destinations. Parent then:
  1. device files.write audio -> ~/Desktop/twin-caller/audio_inbox/<name>
  2. device files.write manifest -> ~/Desktop/twin-caller/say_audio.json
     (precache: also save as audio_inbox/<id>.precache.json for restart)
Audio first, manifest second: manifest is the commit point.
"""
import argparse
import hashlib
import json
import time
import wave
from pathlib import Path


def duration_s(path: Path) -> float | None:
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as w:
                return round(w.getnframes() / w.getframerate(), 3)
        except Exception:
            return None
    return None  # MP3: daemon measures decoded duration; declared optional


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", required=True)
    ap.add_argument("--text", required=True)
    ap.add_argument("--id", required=True)
    ap.add_argument("--turn-id")
    ap.add_argument("--kind", default="say",
                    choices=("say", "precache", "greeting"))
    ap.add_argument("--part-index", type=int, default=0)
    ap.add_argument("--final", action="store_true")
    ap.add_argument("--ttl", type=float, default=120)
    args = ap.parse_args()
    src = Path(args.audio)
    raw = src.read_bytes()
    fmt = src.suffix.lower().lstrip(".")
    if fmt not in ("mp3", "wav"):
        raise SystemExit("audio must be .mp3 or .wav")
    if args.kind == "say" and not args.turn_id:
        raise SystemExit("--turn-id required for kind=say")
    name = f"{args.id}.{fmt}"
    now = time.time()
    manifest = {
        "id": args.id, "kind": args.kind, "turn_id": args.turn_id,
        "text": args.text, "audio_file": f"audio_inbox/{name}",
        "format": fmt, "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "part_index": args.part_index,
        "final": bool(args.final or args.kind != "say"),
        "created_ts": now,
        "expires_ts": now + (30 * 86400 if args.kind == "precache" else args.ttl),
    }
    dur = duration_s(src)
    if dur is not None:
        manifest["duration_s"] = dur
    print(json.dumps({
        "manifest": manifest,
        "copy_audio_to": f"~/Desktop/twin-caller/audio_inbox/{name}",
        "copy_manifest_to": "~/Desktop/twin-caller/say_audio.json",
        "precache_manifest_to": (
            f"~/Desktop/twin-caller/audio_inbox/{args.id}.precache.json"
            if args.kind == "precache" else None),
    }, indent=2))


if __name__ == "__main__":
    main()
