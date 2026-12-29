#!/usr/bin/env python3
"""Parent-side Muse-voice precache renderer (VM only, offline prep).

Renders every exact sentence part daemon may speak in
TWIN_MUSE_VOICE_ONLY=1 mode with Muse's own TTS voice, writes MP3 +
inner precache manifest per line, plus index.json with copy targets.

Usage:
  python3 render_muse_precache.py --list
  python3 render_muse_precache.py --dry-run
  python3 render_muse_precache.py --out ~/workspace/linphone-bridge/muse_precache_full
  python3 render_muse_precache.py --reply-text "Update ready, friend." \
      --turn-id <turn_id> --out /tmp/muse-reply
  python3 render_muse_precache.py --update-text "GitHub is ready." \
      --update-text "Call is set."   # flow updates: render every
      # sentence part as precache, print trigger.json snippet

Deploy copy order per line (parent device files.write):
  audio    -> ~/Desktop/twin-caller/audio_inbox/<id>.mp3
  manifest -> ~/Desktop/twin-caller/audio_inbox/<id>.precache.json
  manifest -> ~/Desktop/twin-caller/say_audio.json  (live load, one by one)
Audio first, manifest second. No ring/deploy is done by this script.
"""
import argparse
import hashlib
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import daemon as d  # noqa: E402

TTS = "/opt/hatch/bin/tts"
PRECACHE_TTL = 30 * 86400


def manifest_for(entry, audio_path: Path, kind="precache",
                 turn_id=None, ttl=PRECACHE_TTL):
    raw = audio_path.read_bytes()
    now = time.time()
    return {
        "id": entry["id"], "kind": kind, "turn_id": turn_id,
        "text": entry["text"],
        "audio_file": f"audio_inbox/{entry['id']}.mp3",
        "format": "mp3", "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "part_index": 0, "final": True,
        "created_ts": now, "expires_ts": now + ttl,
    }


def render_one(entry, out: Path, force=False):
    audio = out / f"{entry['id']}.mp3"
    manifest_path = out / f"{entry['id']}.precache.json"
    if audio.exists() and manifest_path.exists() and not force:
        try:
            old = json.loads(manifest_path.read_text())
            raw = audio.read_bytes()
            if (old.get("text") == entry["text"]
                    and old.get("bytes") == len(raw)
                    and old.get("sha256")
                    == hashlib.sha256(raw).hexdigest()
                    and old.get("expires_ts", 0) > time.time() + 86400):
                return {**entry, "status": "skip_existing",
                        "audio": str(audio), "manifest": str(manifest_path)}
        except Exception:
            pass
    # Stream mode measured first byte ~0.66 s / short line ~1.33 s;
    # file mode is simpler + atomic enough for precache prep.
    subprocess.run([TTS, "speak", "--output", str(audio), "--text-stdin"],
                   input=entry["text"].encode(), check=True,
                   capture_output=True, timeout=120)
    manifest = manifest_for(entry, audio)
    manifest_path.write_text(json.dumps(manifest, indent=2))
    return {**entry, "status": "rendered", "audio": str(audio),
            "manifest": str(manifest_path), "bytes": manifest["bytes"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(
        Path.home() / "workspace/linphone-bridge/muse_precache_full"))
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--reply-text")
    ap.add_argument("--turn-id")
    ap.add_argument("--update-text", action="append", default=[])
    args = ap.parse_args()
    out = Path(args.out).expanduser()
    entries = d.muse_precache_manifest()
    if args.limit:
        entries = entries[:args.limit]
    if args.list or args.dry_run:
        print(json.dumps({"count": len(entries), "entries": entries},
                         indent=2))
        return
    out.mkdir(parents=True, exist_ok=True)
    if args.update_text:
        # Flow updates speak from sentence-part precache: render each
        # part exactly as daemon speak() will look it up.
        parts, seen = [], set()
        for text in args.update_text:
            for part in d.split_for_speech(text):
                if part.lower() not in seen:
                    seen.add(part.lower())
                    digest = hashlib.sha256(part.encode()).hexdigest()[:8]
                    slug = "".join(c if c.isalnum() else "-"
                                   for c in part.lower()).strip("-")[:48]
                    parts.append({"index": len(parts),
                                  "id": f"muse-precache-{slug}-{digest}",
                                  "text": part, "kind": "precache"})
        results = [render_one(e, out, args.force) for e in parts]
        print(json.dumps({
            "updates": args.update_text,
            "parts": [{**r, "copy_audio_to":
                       f"~/Desktop/twin-caller/audio_inbox/{r['id']}.mp3",
                       "copy_manifest_to":
                       f"~/Desktop/twin-caller/audio_inbox/"
                       f"{r['id']}.precache.json"} for r in results],
            "trigger": {"id": "<unique>", "flow": True,
                        "message": "Hello User.",
                        "updates": args.update_text}}, indent=2))
        return
    if args.reply_text:
        if not args.turn_id:
            raise SystemExit("--turn-id required with --reply-text")
        digest = hashlib.sha256(args.reply_text.encode()).hexdigest()[:8]
        entry = {"id": f"muse-{args.turn_id}-0-{digest}",
                 "text": args.reply_text, "kind": "say"}
        audio = out / f"{entry['id']}.mp3"
        subprocess.run([TTS, "speak", "--output", str(audio),
                        "--text-stdin"],
                       input=args.reply_text.encode(), check=True,
                       capture_output=True, timeout=120)
        manifest = manifest_for(entry, audio, kind="say",
                                turn_id=args.turn_id, ttl=120)
        mp = out / f"{entry['id']}.json"
        mp.write_text(json.dumps(manifest, indent=2))
        print(json.dumps({"audio": str(audio), "manifest": str(mp),
                          "copy_audio_to":
                          f"~/Desktop/twin-caller/audio_inbox/{audio.name}",
                          "copy_manifest_to":
                          "~/Desktop/twin-caller/say_audio.json"}, indent=2))
        return
    results, errors = [], []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(render_one, e, out, args.force): e
                for e in entries}
        for fut in as_completed(futs):
            try:
                results.append(fut.result())
            except Exception as exc:  # keep going; report exact failures
                errors.append({"entry": futs[fut], "error": repr(exc)})
    results.sort(key=lambda r: r["index"])
    index = {
        "count": len(entries), "rendered_or_skipped": len(results),
        "errors": errors,
        "copy_order": "audio -> audio_inbox/<id>.mp3, then manifest -> "
                      "audio_inbox/<id>.precache.json and say_audio.json",
        "entries": [{**r,
                     "copy_audio_to":
                     f"~/Desktop/twin-caller/audio_inbox/{r['id']}.mp3",
                     "copy_manifest_to":
                     f"~/Desktop/twin-caller/audio_inbox/"
                     f"{r['id']}.precache.json"}
                    for r in results],
    }
    (out / "index.json").write_text(json.dumps(index, indent=2))
    print(json.dumps({"count": len(entries), "ok": len(results),
                      "errors": errors,
                      "index": str(out / "index.json")}, indent=2))
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
