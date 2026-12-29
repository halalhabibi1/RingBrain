#!/usr/bin/env python3
"""Dedicated parent call-operator tooling (VM side, offline prep).

User 2026-12-28: caller felt scripted; known questions fast, novel
questions got "One sec." then silence. He wants ANY question answered
fast, not scripted, Muse voice only. This module is the parent side:

  plan     clean + split a composed reply into short spoken parts
           (clause-aware first part, overflow reported, never silently
           truncated), exact turn ids, precache-hit annotation
  render   stream-render parts IN PARALLEL with Muse TTS (true Popen
           streaming: first-byte timing, stall/deadline abort, MP3
           magic check, one bounded retry), precache/cache reuse,
           partial-failure renumbering (one bad part never silences
           the whole reply), stream commits (part 0 commit ready
           first, rest as one batch commit), copy plan, latency log
  precache render missing opener/recovery lines VM-side before
           dialling; copy plan for deploy live-load
  heard    classify heard.json: reply / skip-local / end / stale /
           expired-recover / garbled-recover, urgency tier, render
           budget, novel-question compose guidance (guidance only,
           never a canned answer)
  session  operator state: active whole call, handled turns, poll
           heartbeat + stale-poll warning, atomic writes, corrupt
           state recovery
  latency  JSONL records + p50/p95 summary, corrupt-line tolerant

Honest limits: live Muse voice conversation is NOT exposed to the
daemon; this renders Muse's default TTS voice parent-side and the
daemon plays it. The operator (parent agent) must stay polling
heard.json back-to-back for the entire call and never end its turn;
no script can enforce that - poll heartbeat makes violations visible.
Copy latency (VM->Mac) is unmeasured until a live approved test.
"""
import argparse, hashlib, json, os, re, select, subprocess, sys, tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

TTS = "/opt/hatch/bin/tts"
HERE = Path(__file__).parent
STATE = HERE / "call_operator_state.json"
LATENCY = HERE / "call_latency.jsonl"
OPERATOR_PRECACHE = HERE / "operator_precache"
DEFAULT_PRECACHE_DIRS = [HERE.parent / "muse_precache_full",
                         OPERATOR_PRECACHE]
DEFAULT_CACHE_DIR = Path("/tmp/twin-operator-tts-cache")
OPENERS = ["Yes.", "No.", "Got it.",
           "Good question.", "Here is the thing.",
           "Okay.", "One sec.",
           "I do not know yet.",
           "I will check in chat.",
           "Say that again."]
RECOVERY = "I missed that one, say it again."
# One-sentence garbled escalation: ask once, ask closer once, then
# stop looping and finish in chat. All three are precache lines.
RECOVERY_LINES = ["Say that again.",
                  "Still missed it, try once more.",
                  "Let us finish that in chat."]
MAX_PART_WORDS = 14
MAX_PARTS = 4
FIRST_PART_TARGET = 8
COPY_RESERVE_S = 3.0      # reply_by = deadline - 3 s (daemon contract)
POLL_STALE_S = 5.0        # active session, no poll heartbeat -> warn
MIN_MP3_BYTES = 1000

# ---------------------------------------------------------------- split

_ABBREV = ("Dr", "Mr", "Mrs", "Ms", "St", "vs", "etc", "approx", "fig",
           "Prof", "Sr", "Jr")  # "No." must split: ack sentence
_CLAUSE_WORDS = {"because", "but", "and", "so", "which", "while",
                 "when", "if", "then", "although", "though"}

def clean_spoken(text: str) -> str:
    """Make composed text speakable: strip markdown/links/emoji/URLs
    so TTS never reads symbols aloud. Content words are untouched."""
    t = text or ""
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", t)          # images
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)      # links -> label
    t = re.sub(r"https?://\S+|www\.\S+", "the link in chat", t)
    t = re.sub(r"`{1,3}([^`]*)`{1,3}", r"\1", t)        # code ticks
    t = re.sub(r"(?<=\w)_(?=\w)", " ", t)  # snake_case spoken
    t = re.sub(r"(\*\*|__|\*|_|~~)(.+?)\1", r"\2", t)   # emphasis
    t = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", t)         # headings
    t = re.sub(r"(?m)^\s*(?:[-*+]|\d+[.)])\s+", "", t)  # bullets/numbers
    t = t.replace("—", ", ").replace("–", ", ").replace("…", ".")
    t = t.replace("&", " and ")
    t = re.sub(r"(\d)\s*\*\s*(\d)", r"\1 times \2", t)
    t = t.replace("<", " less than ").replace(">", " greater than ")
    t = t.replace("_", " ")
    # Emoji / pictographs / dingbats: drop, keep letters+punctuation.
    t = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", " ", t)
    t = re.sub(r"[*#|\\^~]", " ", t)
    t = " ".join(t.split())
    # RingBrain wording guard (2026-12-29): never speak friend/twin.
    t = re.sub(r",\s*friend(?=[.?!])", "", t, flags=re.I)
    t = re.sub(r"\bfriend,\s*", "", t, flags=re.I)
    t = re.sub(r"\s+friend(?=[.?!])", "", t, flags=re.I)
    t = re.sub(r"\bfriend\b", "", t, flags=re.I)
    t = re.sub(r"\btwin\b", lambda m: "RingBrain" if m.group(0)[0].isupper() else "RingBrain", t, flags=re.I)
    t = re.sub(r"\s+([,.!?;:])", r"\1", t)
    return t.strip()

def _sentences(text: str) -> list[str]:
    """Sentence split protecting abbreviations, initials, decimals,
    and e.g./i.e./U.S. style dotted forms."""
    t = text
    t = re.sub(r"(\d)\.(\d)", r"\1<DEC>\2", t)
    t = re.sub(r"\b(e\.g|i\.e|U\.S|U\.K|a\.m|p\.m)\.",
               lambda m: m.group(1).replace(".", "<DOT>") + "<DOT>", t)
    for a in _ABBREV:
        t = re.sub(rf"\b{a}\.", f"{a}<DOT>", t)
    t = re.sub(r"\b([A-Z])\.(?=\s+[A-Z])", r"\1<DOT>", t)  # initials
    parts = [s.strip() for s in re.split(r"(?<=[.!?])\s+", t) if s.strip()]
    return [p.replace("<DEC>", ".").replace("<DOT>", ".") for p in parts]

def _cut_point(words: list[str], lo: int, hi: int, target: int) -> int:
    """Best clause cut in [lo, hi]: comma/semicolon end or clause word
    start, closest to target; else target (hard cut)."""
    best, best_score = None, None
    for i in range(lo, min(hi, len(words) - 1) + 1):
        prev, nxt = words[i - 1], words[i].lower().strip(",;:")
        if prev.endswith((",", ";", ":")):
            score = abs(i - target)
        elif nxt in _CLAUSE_WORDS:
            score = abs(i - target) + 0.5
        else:
            continue
        if best_score is None or score < best_score:
            best, best_score = i, score
    return best if best is not None else min(target, len(words) - 1)

def _chunk(sentence: str, first: bool) -> list[str]:
    """Chunk one sentence. First spoken part is short (renders/plays
    fastest) and clause-aware; later parts <=MAX_PART_WORDS with no
    orphan tail. Terminal punctuation of the sentence is preserved
    on its last chunk; mid-sentence cuts end with a comma so TTS
    prosody continues instead of full-stopping."""
    words = sentence.split()
    if not words:
        return []
    end = sentence[-1] if sentence[-1] in ".!?" else "."
    if end in ".!?":
        words[-1] = words[-1].rstrip(".!?") or words[-1]
    chunks = []
    if first and len(words) > FIRST_PART_TARGET + 2:
        cut = _cut_point(words, 4, 10, FIRST_PART_TARGET)
        chunks.append(" ".join(words[:cut]).rstrip(",;:") + ",")
        words = words[cut:]
    while len(words) > MAX_PART_WORDS:
        cut = _cut_point(words, 6, MAX_PART_WORDS, MAX_PART_WORDS)
        if len(words) - cut < 3:            # avoid orphan tail
            cut = max(6, len(words) - 3)
        chunks.append(" ".join(words[:cut]).rstrip(",;:") + ",")
        words = words[cut:]
    if words:
        chunks.append(" ".join(words).rstrip(",;:") + end)
    return chunks

def split_reply_detailed(text: str) -> dict:
    cleaned = clean_spoken(text)
    sentences = _sentences(cleaned)
    # Dedupe repeated whole sentences (model stutter), never chunks:
    # identical chunks of a long sentence are real content.
    sentences = [s for i, s in enumerate(sentences)
                 if i == 0 or s.lower() != sentences[i - 1].lower()]
    parts: list[str] = []
    for s in sentences:
        parts.extend(_chunk(s, first=not parts))
    overflow = parts[MAX_PARTS:]
    return {"parts": parts[:MAX_PARTS],
            "overflow_text": " ".join(overflow),
            "truncated": bool(overflow), "cleaned": cleaned}

def split_reply(text: str) -> list[str]:
    return split_reply_detailed(text)["parts"]

# ------------------------------------------------------------- precache

_PRECACHE_CACHE: dict = {}

def load_precache_index(dirs=None) -> dict:
    """Exact-text -> precache entry, scanning *.precache.json only.
    Cached by (dirs, file count, newest mtime): plan()+render() used
    to re-read/parse ~209 manifests twice per turn (~16 ms each
    measured 2026-12-28); signature check is glob+stat only and any
    new/changed manifest invalidates. Audio validated lazily for
    the matched text only."""
    dir_list = [Path(d) for d in
                (dirs if dirs is not None else DEFAULT_PRECACHE_DIRS)]
    files = []
    for d in dir_list:
        if d.is_dir():
            files.extend(sorted(d.glob("*.precache.json")))
    sig = (tuple(str(d) for d in dir_list), len(files),
           max((f.stat().st_mtime_ns for f in files), default=0))
    hit = _PRECACHE_CACHE.get(sig)
    if hit is not None:
        return dict(hit)
    index = {}
    for f in files:
        d = f.parent
        if True:  # keep original body indent
            try:
                m = json.loads(f.read_text())
            except Exception:
                continue
            text = (m.get("text") or "").strip()
            if not text or text in index:
                continue
            audio = d / Path(m.get("audio_file") or "").name
            index[text] = {"id": m.get("id"), "text": text,
                           "audio_path": str(audio),
                           "manifest_path": str(f),
                           "bytes": m.get("bytes"),
                           "sha256": m.get("sha256")}
    if len(_PRECACHE_CACHE) > 8:
        _PRECACHE_CACHE.clear()
    _PRECACHE_CACHE[sig] = index
    return dict(index)

def _valid_audio(path: Path, expect_bytes=None, expect_sha=None) -> bytes | None:
    try:
        raw = path.read_bytes()
    except Exception:
        return None
    if len(raw) < MIN_MP3_BYTES or not _mp3_magic(raw):
        return None
    if expect_bytes is not None and len(raw) != expect_bytes:
        return None
    if expect_sha and hashlib.sha256(raw).hexdigest() != expect_sha:
        return None
    return raw

def _mp3_magic(raw: bytes) -> bool:
    return raw[:3] == b"ID3" or (len(raw) > 1 and raw[0] == 0xFF
                                 and raw[1] & 0xE0 == 0xE0)

def opener_status(precache_dirs=None) -> dict:
    index = load_precache_index(precache_dirs)
    lines = OPENERS + split_reply(RECOVERY)
    return {"precache_entries": len(index),
            "lines": [{"text": t, "precached": t in index}
                      for t in lines],
            "missing": [t for t in lines if t not in index]}

def precache_openers(out: Path | None = None, precache_dirs=None,
                     workers=4, renderer=None) -> dict:
    """Render only missing opener/recovery lines (streaming, parallel)
    into the operator precache dir with deploy manifests + copy plan.
    Existing valid lines are never re-rendered. No Mac copy here."""
    out = Path(out) if out else OPERATOR_PRECACHE
    out.mkdir(parents=True, exist_ok=True)
    status = opener_status(precache_dirs)
    missing = status["missing"]
    rendered, errors = [], []
    def one(text):
        digest = hashlib.sha256(text.encode()).hexdigest()[:8]
        slug = re.sub(r"-+", "-", "".join(
            c if c.isalnum() else "-" for c in text.lower())
            ).strip("-")[:48]
        entry_id = f"muse-precache-{slug}-{digest}"
        part = {"part_index": 0, "final": True, "text": text,
                "id": entry_id}
        manifest, timing, audio = _render_part(
            part, out, None, kind="precache", ttl=30 * 86400,
            renderer=renderer)
        manifest_path = out / f"{entry_id}.precache.json"
        _atomic_write_json(manifest_path, manifest)
        return {"text": text, "id": entry_id, "audio": audio,
                "manifest": str(manifest_path), "timing": timing,
                "copy_plan": [
                    {"vm_path": audio,
                     "mac_path": f"~/Desktop/twin-caller/audio_inbox/{entry_id}.mp3"},
                    {"vm_path": str(manifest_path),
                     "mac_path": f"~/Desktop/twin-caller/audio_inbox/{entry_id}.precache.json"},
                    {"vm_path": str(manifest_path),
                     "mac_path": "~/Desktop/twin-caller/say_audio.json",
                     "commit": True,
                     "note": "live-load one by one; wait for ack precached"}]}
    if missing:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futs = {pool.submit(one, t): t for t in missing}
            for fut in as_completed(futs):
                try:
                    rendered.append(fut.result())
                except Exception as exc:
                    errors.append({"text": futs[fut], "error": repr(exc)})
    return {"already_precached": [l["text"] for l in status["lines"]
                                  if l["precached"]],
            "rendered": rendered, "errors": errors,
            "note": "Deploy = copy audio, then .precache.json, then "
                    "say_audio.json live-load, per line. Verify "
                    "precache_missing=0 before dialling."}

# ----------------------------------------------------------------- plan

def plan(turn_id: str, text: str, precache_dirs=None,
         single_part=False, index=None) -> dict:
    """single_part: whole cleaned reply as ONE audio part. The fast
    one-sentence path needs this: split_reply chunks an 11-14 word
    sentence into 2 parts (first-part target 8), turning one answer
    into 2 renders + 3-4 Mac writes. One part = 1 render, 2 writes
    (audio+manifest), or 1 write if exact-precached on the Mac."""
    det = split_reply_detailed(text)
    if single_part and det["cleaned"]:
        det = {**det, "parts": [det["cleaned"]], "truncated": False,
               "overflow_text": "",
               "overlong": len(det["cleaned"].split()) > 14
               or len(_sentences(det["cleaned"])) > 1}
    if index is None:
        index = load_precache_index(precache_dirs)
    parts = []
    for i, t in enumerate(det["parts"]):
        parts.append({
            "part_index": i, "final": i == len(det["parts"]) - 1,
            "text": t, "words": len(t.split()),
            "precached": t in index,
            "id": f"muse-{turn_id}-{i}-"
                  f"{hashlib.sha256(t.encode()).hexdigest()[:8]}"})
    out = {"turn_id": turn_id, "parts": parts,
           "all_precached": bool(parts) and all(p["precached"]
                                                for p in parts),
           "truncated": det["truncated"],
           "overlong": bool(det.get("overlong")),
           "overflow_text": det["overflow_text"]}
    if det["truncated"]:
        out["warning"] = ("Reply exceeds %d spoken parts; overflow is "
                          "NOT spoken. Shorten, or move overflow to "
                          "chat and say so." % MAX_PARTS)
    return out

# --------------------------------------------------------------- render

def _atomic_write_json(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, indent=2))
    tmp.replace(path)

def _tts_stream(text: str, deadline_s: float, stall_s: float = 6.0):
    """True streaming TTS capture. Returns (mp3_bytes, timing).
    Aborts on deadline, on stall (no bytes for stall_s), or on bad
    MP3 magic as soon as enough bytes arrive - a hung/slow synth
    must fail inside the turn budget, not after 60 s."""
    t0 = time.monotonic()
    err = tempfile.TemporaryFile()
    proc = subprocess.Popen([TTS, "speak", "--stream", "--text-stdin"],
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=err)
    try:
        proc.stdin.write(text.encode())
        proc.stdin.close()
        chunks, first_byte, last_byte = [], None, t0
        fd = proc.stdout.fileno()
        while True:
            now = time.monotonic()
            if now - t0 > deadline_s:
                raise TimeoutError(f"tts deadline {deadline_s:.1f}s")
            if now - last_byte > stall_s:
                raise TimeoutError(f"tts stall {stall_s:.1f}s")
            ready, _, _ = select.select([fd], [], [], 0.01)
            if ready:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                if first_byte is None:
                    first_byte = time.monotonic() - t0
                    if len(chunk) >= 3 and not _mp3_magic(chunk):
                        raise RuntimeError("tts stream bad mp3 magic")
                chunks.append(chunk)
                last_byte = time.monotonic()
            elif proc.poll() is not None:
                break
        rc = proc.wait(timeout=5)
    except BaseException:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        raise
    finally:
        err.close()
    raw = b"".join(chunks)
    if rc != 0:
        raise RuntimeError(f"tts exit {rc}")
    if len(raw) < MIN_MP3_BYTES or not _mp3_magic(raw):
        raise RuntimeError("tts stream too small / bad magic")
    return raw, {"first_byte_s": round(first_byte or 0.0, 3),
                 "total_s": round(time.monotonic() - t0, 3),
                 "bytes": len(raw)}

def _render_part(part, out: Path, turn_id, kind="say", ttl=300,
                 budget_s=20.0, precache_index=None, cache_dir=None,
                 renderer=None):
    """One part -> (manifest, timing, audio_path). Reuse order:
    exact precache audio, then VM render cache, then streaming TTS
    with one bounded retry. Reused audio is copied under the fresh
    part id name: daemon deletes say-kind audio after playback, so
    referencing a precache basename would delete the precache."""
    t0 = time.monotonic()
    audio = out / f"{part['id']}.mp3"
    raw, source, timing = None, None, {}
    entry = (precache_index or {}).get(part["text"])
    if entry:
        raw = _valid_audio(Path(entry["audio_path"]),
                           entry.get("bytes"), entry.get("sha256"))
        if raw:
            source = "precache"
    cache_file = None
    if raw is None and cache_dir:
        digest = hashlib.sha256(part["text"].encode()).hexdigest()
        cache_file = Path(cache_dir) / f"{digest}.mp3"
        raw = _valid_audio(cache_file)
        if raw:
            source = "cache"
    if raw is None:
        deadline = max(2.0, budget_s)
        attempts = 0
        while True:
            attempts += 1
            try:
                if renderer is not None:
                    raw, timing = renderer(part["text"], deadline)
                else:
                    raw, timing = _tts_stream(part["text"], deadline)
                break
            except Exception:
                elapsed = time.monotonic() - t0
                # One retry only if it failed fast (likely transient)
                # and real budget remains; never retry into deadline.
                if attempts >= 2 or elapsed > 3.0 or \
                        budget_s - elapsed < 2.0:
                    raise
        source = "tts"
        timing = {**timing, "attempts": attempts}
        if cache_file is not None:
            try:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache_file.with_suffix(f".tmp{os.getpid()}")
                tmp.write_bytes(raw)
                tmp.replace(cache_file)
            except Exception:
                pass
    tmp = audio.with_suffix(f".mp3.tmp{os.getpid()}-{part['part_index']}")
    tmp.write_bytes(raw)
    tmp.replace(audio)
    now = time.time()
    manifest = {"id": part["id"], "kind": kind, "turn_id": turn_id,
                "text": part["text"],
                "audio_file": f"audio_inbox/{audio.name}",
                "format": "mp3", "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "part_index": part["part_index"], "final": part["final"],
                "created_ts": now, "expires_ts": now + ttl}
    timing = {"source": source,
              "total_s": round(time.monotonic() - t0, 3), **timing}
    if source != "tts":
        timing["first_byte_s"] = 0.0
    return manifest, timing, str(audio)

def render(turn_id: str, text: str, out: Path, workers=4, only=None,
           budget_s: float | None = None, precache_dirs=None,
           cache_dir=DEFAULT_CACHE_DIR, precached_on_mac=False,
           on_commit=None, renderer=None, log=True,
           single_part=False) -> dict:
    """Render a reply for one turn.

    Commits: commit 0 = part 0 alone (ready first; copy it and the
    daemon starts speaking while the rest copies), commit 1 = batch
    of remaining parts. on_commit(commit) fires as each becomes
    ready, so a background operator can copy part 0 mid-render.
    If every part is exact-precached AND caller verified they are on
    the Mac (precached_on_mac), mode=text_precached: one say.json
    write, zero render, zero audio copy.
    Partial failure: successful parts are renumbered contiguous with
    final=true on the last (daemon drain waits for 1..final, a gap
    would stall 20 s); dropped texts are reported, never silent."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    index = load_precache_index(precache_dirs)
    p = plan(turn_id, text, precache_dirs, single_part=single_part,
             index=index)
    if not p["parts"]:
        raise ValueError("empty reply text")
    if p["all_precached"] and precached_on_mac and only is None:
        payload = {"id": f"say-{turn_id}", "turn_id": turn_id,
                   "text": " ".join(x["text"] for x in p["parts"])}
        result = {"turn_id": turn_id, "mode": "text_precached",
                  "render_total_s": 0.0, "render_first_s": 0.0,
                  "parts": p["parts"], "truncated": p["truncated"],
                  "overflow_text": p["overflow_text"],
                  "copy_plan": [{"write_json": payload,
                                 "mac_path": "~/Desktop/twin-caller/say.json",
                                 "commit": True}],
                  "note": "All parts exact-precached on Mac: one "
                          "say.json write. Resume polling at once."}
        if log:
            log_latency({"turn_id": turn_id, "mode": "text_precached",
                         "parts": len(p["parts"]),
                         "render_total_s": 0.0, "render_first_s": 0.0})
        return result
    selected = p["parts"]
    if only == "first":
        selected = selected[:1]
    elif only == "rest":
        selected = selected[1:]
    budget = 20.0 if budget_s is None else max(2.0, budget_s)
    t0 = time.monotonic()
    done, failed = {}, {}
    commits = []

    def emit(commit):
        commits.append(commit)
        if on_commit:
            try:
                on_commit(commit)
            except Exception:
                pass  # a copy-callback failure must not lose render

    def make_commit(manifests_audio, label):
        manifests = [m for m, _ in manifests_audio]
        if len(manifests) == 1:
            payload, fname = manifests[0], f"commit-{turn_id}-{label}.json"
        else:
            payload = {"id": f"batch-{turn_id}-{label}-"
                             f"{int(time.time() * 1000)}",
                       "parts": manifests}
            fname = f"batch-{turn_id}-{label}.json"
        path = out / fname
        _atomic_write_json(path, payload)
        return {"label": label,
                "ready_at_s": round(time.monotonic() - t0, 3),
                "part_indexes": [m["part_index"] for m in manifests],
                "copy_plan": [{"vm_path": a,
                               "mac_path": "~/Desktop/twin-caller/"
                                           f"audio_inbox/{Path(a).name}"}
                              for _, a in manifests_audio] +
                             [{"vm_path": str(path),
                               "mac_path": "~/Desktop/twin-caller/"
                                           "say_audio.json",
                               "write_json": payload,
                               "commit": True}]}

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = {pool.submit(_render_part, part, out, turn_id,
                            budget_s=budget, precache_index=index,
                            cache_dir=cache_dir, renderer=renderer): part
                for part in selected}
        for fut in as_completed(futs):
            part = futs[fut]
            try:
                manifest, timing, audio = fut.result()
                done[part["part_index"]] = (manifest, audio, timing)
            except Exception as exc:
                failed[part["part_index"]] = {
                    "text": part["text"], "error": repr(exc)}
            # Stream commit: part 0 the moment it is ready, even if
            # later parts are still rendering. Only when it is not
            # the sole/final part (else batch commit below covers it)
            # and no earlier part failed (renumbering not yet known).
            if part["part_index"] == 0 and 0 in done and \
                    len(selected) > 1 and only is None and not failed:
                emit(make_commit([(done[0][0], done[0][1])], "first"))
    if not done:
        raise RuntimeError(f"all parts failed to render: {failed}")
    # Renumber contiguous, final on last success.
    ordered = [done[i] for i in sorted(done)]
    base = 0 if only != "rest" else 1
    for n, (manifest, _, _) in enumerate(ordered):
        manifest["part_index"] = base + n
        manifest["final"] = (n == len(ordered) - 1) and only != "first"
    if only == "first":
        ordered[0][0]["final"] = len(p["parts"]) == 1
    rest = ordered[1:] if commits else ordered
    if rest:
        emit(make_commit([(m, a) for m, a, _ in rest],
                         "rest" if commits else "batch"))
    elif commits:
        # Part 0 was the only success; it was committed final=false.
        # Close the turn with a short precached closer as part 1 so
        # the daemon drain does not wait 20 s for parts that will
        # never come (re-sending part 0 would speak it twice).
        closer = {"part_index": 1, "final": True,
                  "text": "Okay.",
                  "id": f"muse-{turn_id}-1-closer"}
        try:
            cm, _, ca = _render_part(
                closer, out, turn_id, budget_s=budget,
                precache_index=index, cache_dir=cache_dir,
                renderer=renderer)
            emit(make_commit([(cm, ca)], "final-fix"))
        except Exception:
            m, a, _ = ordered[0]
            m = {**m, "id": m["id"] + "-final", "final": True}
            emit(make_commit([(m, a)], "final-fix"))
    timings = {i: done[i][2] for i in sorted(done)}
    result = {"turn_id": turn_id, "mode": "audio",
              "render_total_s": round(time.monotonic() - t0, 3),
              "render_first_s": commits[0]["ready_at_s"] if commits
                                else None,
              "render_part_s": {i: t["total_s"]
                                for i, t in timings.items()},
              "part_timings": timings,
              "sources": {i: t["source"] for i, t in timings.items()},
              "failed_parts": failed,
              "dropped_texts": [f["text"] for f in failed.values()],
              "truncated": p["truncated"],
              "overflow_text": p["overflow_text"],
              "commits": commits,
              "copy_plan": [step for c in commits
                            for step in c["copy_plan"]],
              "note": "Copy commit 0 (audio, then manifest) first so "
                      "part 0 speaks while the rest copies; then "
                      "commit 1. Resume heard.json polling "
                      "immediately; do not wait for ack."}
    if failed:
        result["warning"] = ("Some parts failed and were dropped "
                             "(see dropped_texts); reply was renumbered "
                             "so the daemon does not stall. Cover "
                             "dropped content next turn or in chat.")
    if log:
        log_latency({"turn_id": turn_id, "mode": "audio",
                     "parts": len(ordered),
                     "render_total_s": result["render_total_s"],
                     "render_first_s": result["render_first_s"],
                     "first_byte_s": min(
                         (t.get("first_byte_s", 0) for t in
                          timings.values()), default=None),
                     "cache_hits": sum(1 for t in timings.values()
                                       if t["source"] != "tts"),
                     "failed_parts": len(failed)})
    return result

# -------------------------------------------------------- heard / novel

_GARBLED = {"", "inaudible", "blank_audio", "blank audio", "silence",
            "music", "applause", "laughter", "noise",
            "thank you for watching", "thanks for watching",
            "please subscribe", "subscribe"}
_FILLER_ONLY = {"uh", "um", "umm", "uhh", "er", "erm", "ah", "hmm",
                "mm", "mhm", "eh"}
_THANKS = {"thank you", "thanks", "thank you so much", "thanks friend",
           "no thank you", "no thanks"}

def garbled_kind(text: str):
    """None if usable speech, else why it is not. Whisper artefacts
    ([Music], [BLANK_AUDIO], 'thanks for watching'), filler-only
    ('uh', 'hmm'), punctuation-only and dangling fragments
    ('So now, it would be...') must get a repeat request, never an
    invented answer. A plain 'thank you' is a real ack, NOT garble
    (it was previously treated as garbled and got 'say that again')."""
    raw = (text or "").strip()
    norm = re.sub(r"[^a-z0-9 ]", " ", raw.lower())
    norm = " ".join(norm.split())
    if norm in _THANKS:
        return None
    if not norm:
        return "empty"
    if raw.startswith(("[", "(")) and raw.endswith(("]", ")")):
        return "non_speech"
    if norm in _GARBLED:
        return "hallucination"
    if all(w in _FILLER_ONLY for w in norm.split()):
        return "filler_only"
    if re.search(r"\b(be|and|the|a|to|is|was|so|but|if|about|"
                 r"for|with)\s*(\.\.\.|…)?$", raw.lower()) and \
            len(norm.split()) >= 3:
        return "incomplete"  # dangling fragment, ellipsis or not
    return None

def novel_hint(text: str) -> dict:
    """Compose guidance for a novel question. Guidance only - the
    answer itself is composed fresh, never picked from a script.
    ONE sentence, <=14 words: a second sentence costs a second
    render + extra Mac writes and reads as a script."""
    t = (text or "").lower()
    norm = " ".join(re.sub(r"[^a-z ]", " ", t).split())
    if norm in ("no thank you", "no thanks"):
        kind, rule = "ack", "Reply 'Got you.' and keep listening."
    elif norm in _THANKS:
        kind, rule = "ack", "Reply 'Anytime.' and keep listening."
    elif re.search(r"\b(should i|what do you think|opinion|better|"
                 r"recommend)\b", t):
        kind, rule = "opinion", ("Your actual take plus one reason, "
                                 "in one sentence.")
    elif re.search(r"\b(why|how does|how do|explain|what is|"
                   r"what are|difference)\b", t):
        kind, rule = "explain", ("Headline answer only, one sentence; "
                                 "example and detail go to chat.")
    elif re.search(r"\b(when|where|who|how much|how many|"
                   r"what time)\b", t):
        kind, rule = "factual", "Answer the fact first, no preamble."
    elif re.search(r"\b(can you|could you|please|remind|send|"
                   r"check|book|call)\b", t):
        kind, rule = "action", ("Confirm exactly what you will do "
                                "and when, one sentence; voice yes "
                                "is ack only, never sensitive approval.")
    elif re.search(r"\b(when|where|who|how much|how many|"
                   r"what time)\b", t):
        kind, rule = "factual", "Answer the fact first, no preamble."
    else:
        kind, rule = "open", "Answer directly, one sentence, no preamble."
    return {"kind": kind, "compose_rule": rule,
            "shape": "ONE sentence, <=14 words, answer first; detail "
                     "to chat; daemon opener covers first words"}

def classify_heard(heard: dict, handled: set, now=None,
                   garbled_streak=None) -> dict:
    now = time.time() if now is None else now
    tid = heard.get("turn_id") or heard.get("id")
    if not tid:
        return {"action": "ignore", "reason": "no_turn_id"}
    if heard.get("local_action") == "end_converse" or \
            heard.get("flow_done"):
        return {"action": "end", "turn_id": tid}  # end beats handled
    if tid in handled:
        return {"action": "skip", "reason": "already_handled",
                "turn_id": tid}
    if not heard.get("needs_brain", True):
        return {"action": "skip_local", "turn_id": tid,
                "local_reply": heard.get("local_reply")}
    ts = heard.get("ts", now)
    deadline = heard.get("deadline_ts") or (ts + 25)
    # Clock-skew guard: a future ts must not inflate the budget.
    left = round(min(deadline, now + 25) - now, 2)
    text = (heard.get("text") or "").strip()
    if left < 3:
        # Too late to compose+render+copy: precached line or
        # nothing. Burning a render here only speaks stale.
        return {"action": "expired_recover", "turn_id": tid,
                "seconds_left": left, "recovery_text": RECOVERY,
                "note": "Do not send stale answer; daemon timeout "
                        "line covers it. Stay polling for his repeat."}
    gk = garbled_kind(text)
    if gk and not heard.get("flow_reply_hint"):
        streak = garbled_streak if garbled_streak is not None \
            else int(heard.get("garbled_streak") or 0)
        line = RECOVERY_LINES[min(streak, len(RECOVERY_LINES) - 1)]
        return {"action": "garbled_recover", "turn_id": tid,
                "seconds_left": left, "garbled_kind": gk,
                "garbled_streak": streak, "recovery_text": line,
                "end_after": streak >= len(RECOVERY_LINES) - 1,
                "note": "Transcript garbled (%s): speak recovery_text "
                        "(precached, one write), do not invent an "
                        "answer; increment streak, reset on a clean "
                        "turn; end_after = finish in chat, no loop."
                        % gk}
    if left > 12:
        urgency, max_words = "normal", 14
    elif left > 6:
        urgency, max_words = "hurry", 12
    else:
        urgency, max_words = "critical", 8
    return {"action": "reply_now", "turn_id": tid, "text": text,
            "seconds_left": left, "urgency": urgency,
            "max_reply_words": max_words, "max_reply_sentences": 1,
            "render_budget_s": round(max(0.5, left - COPY_RESERVE_S), 2),
            "reply_by_ts": heard.get("reply_by_ts"),
            "hint": heard.get("flow_reply_hint"),
            "novel": novel_hint(text),
            "rule": "Compose ONE sentence now (see novel.compose_rule). "
                    "fast_operator answer = single part, copy audio "
                    "then manifest (1 write if precached), resume "
                    "polling. Never end turn."}


# ------------------------------------------------------------------ acks

def ack_status(acks, expected_ids=None) -> dict:
    """Resolve daemon acks for one reply (cycle3 rejection conflict).

    Input: ack dicts from say_audio_ack_history.jsonl (preferred) or
    the single latest say_audio_ack.json. A rejection for ANY part
    wins over queued/played for other parts - previously the latest
    file alone could mask it and recovery never ran. Duplicate/
    stale_turn rejections are benign (already superseded)."""
    benign = ("duplicate", "stale_turn")
    by_id = {}
    for ack in acks or []:
        if isinstance(ack, dict) and ack.get("id"):
            by_id.setdefault(ack["id"], []).append(ack)
    rejected, played, queued = [], [], []
    for mid, rows in by_id.items():
        rows = sorted(rows, key=lambda r: r.get("ack_seq") or 0)
        for r in rows:
            if r.get("status") == "rejected" and not any(
                    b in (r.get("reason") or "") for b in benign):
                rejected.append({"id": mid, "reason": r.get("reason"),
                                 "part_index": r.get("part_index")})
            elif r.get("status") == "played":
                played.append(mid)
            elif r.get("status") == "queued":
                queued.append(mid)
    missing = [i for i in (expected_ids or []) if i not in by_id]
    if rejected:
        action = "recover"
        note = ("Part rejected: re-render that part Muse audio with "
                "a fresh id inside the turn window, or speak the "
                "precached recovery line. Do not assume it played.")
    elif missing:
        action, note = "wait", "No ack yet for some parts; keep polling."
    elif played:
        action, note = "done", "Played; resume polling heard.json."
    elif queued:
        action, note = "wait", "Queued; resume polling heard.json."
    else:
        action, note = "wait", "No acks seen yet; keep polling."
    return {"action": action, "rejected": rejected, "played": played,
            "queued": queued, "missing": missing, "note": note,
            "recovery_text": RECOVERY if rejected else None}

# -------------------------------------------------------------- session

def _load_state() -> dict:
    if not STATE.exists():
        return {}
    try:
        return json.loads(STATE.read_text())
    except Exception:
        # Never crash mid-call on corrupt state: quarantine + fresh.
        try:
            STATE.replace(STATE.with_suffix(".corrupt.json"))
        except Exception:
            pass
        return {"recovered_from_corrupt": True}

def session(action: str, **kw) -> dict:
    state = _load_state()
    now = time.time()
    if action == "start":
        state = {"active": True, "started_ts": now,
                 "baseline_turn": kw.get("baseline"), "handled": [],
                 "call_id": kw.get("call_id"), "poll_count": 0,
                 "last_poll_ts": now, "max_poll_gap_s": 0.0}
    elif action == "poll":
        last = state.get("last_poll_ts")
        if last:
            gap = round(now - last, 2)
            state["max_poll_gap_s"] = max(
                state.get("max_poll_gap_s", 0.0), gap)
            state["last_poll_gap_s"] = gap
        state["last_poll_ts"] = now
        state["poll_count"] = state.get("poll_count", 0) + 1
        if kw.get("turn_id"):
            state["last_seen_turn"] = kw["turn_id"]
    elif action == "handled":
        state.setdefault("handled", [])
        if kw["turn_id"] not in state["handled"]:
            state["handled"].append(kw["turn_id"])
        state["last_handled_ts"] = now
    elif action == "end":
        state["active"] = False
        state["ended_ts"] = now
    elif action == "check":
        age = now - state["started_ts"] if state.get("active") \
            and state.get("started_ts") else None
        since_poll = round(now - state["last_poll_ts"], 1) \
            if state.get("active") and state.get("last_poll_ts") \
            else None
        warning = None
        if not state.get("active"):
            warning = "NO ACTIVE OPERATOR - do not trigger a call"
        elif since_poll is not None and since_poll > POLL_STALE_S:
            warning = (f"POLL STALE {since_poll}s - operator stopped "
                       "polling mid-call; resume heard.json reads "
                       "back-to-back, never end turn")
        return {**state,
                "active_age_s": round(age, 1) if age else None,
                "since_last_poll_s": since_poll, "warning": warning}
    _atomic_write_json(STATE, state)
    return state

# -------------------------------------------------------------- latency

_STAGE_KEYS = ["detect_s", "compose_s", "render_first_s",
               "render_total_s", "copy_s", "ack_s", "total_s",
               "first_byte_s"]

def log_latency(record: dict) -> dict:
    record = {"ts": time.time(), **record}
    stages = [record[k] for k in
              ("detect_s", "compose_s", "render_first_s", "copy_s")
              if isinstance(record.get(k), (int, float))]
    if "total_s" not in record and len(stages) >= 2:
        record["total_s"] = round(sum(stages), 3)
        record["total_is_estimate"] = True
    with LATENCY.open("a") as f:
        f.write(json.dumps(record) + "\n")
    return record

def _pct(sorted_vals, q):
    if not sorted_vals:
        return None
    idx = min(len(sorted_vals) - 1,
              max(0, int(round(q * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]

def latency_summary() -> dict:
    if not LATENCY.exists():
        return {"records": 0}
    rows, corrupt = [], 0
    for line in LATENCY.read_text().splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            corrupt += 1
    out = {"records": len(rows), "corrupt_lines": corrupt}
    for k in _STAGE_KEYS:
        vals = sorted(r[k] for r in rows
                      if isinstance(r.get(k), (int, float)))
        if vals:
            out[k] = {"n": len(vals), "p50": _pct(vals, 0.5),
                      "p95": _pct(vals, 0.95), "max": vals[-1],
                      "mean": round(sum(vals) / len(vals), 3)}
    hits = [r["cache_hits"] for r in rows
            if isinstance(r.get("cache_hits"), (int, float))]
    parts = [r["parts"] for r in rows
             if isinstance(r.get("parts"), (int, float))]
    if hits and parts and sum(parts):
        out["reuse_rate"] = round(sum(hits) / sum(parts), 3)
    out["failed_parts_total"] = sum(
        r.get("failed_parts", 0) for r in rows
        if isinstance(r.get("failed_parts"), (int, float)))
    return out

# ------------------------------------------------------------ benchmark

def benchmark(texts, workers_list=(1, 2, 4), render_real=False) -> dict:
    out = {"split": [], "render": []}
    for t in texts:
        t0 = time.perf_counter()
        for _ in range(2000):
            parts = split_reply(t)
        out["split"].append({
            "text": t[:60], "parts": parts,
            "us_per_call": round((time.perf_counter() - t0) / 2000
                                 * 1e6, 1)})
    if render_real:
        for w in workers_list:
            for i, t in enumerate(texts):
                r = render(f"bench-{w}-{i}", t,
                           Path(f"/tmp/op-bench-w{w}-{i}"), workers=w,
                           cache_dir=None, log=False)
                out["render"].append({
                    "workers": w, "text": t[:60],
                    "render_first_s": r["render_first_s"],
                    "render_total_s": r["render_total_s"],
                    "sources": r["sources"]})
    return out

# ------------------------------------------------------------------ CLI

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "render"):
        s = sub.add_parser(name)
        s.add_argument("--turn-id", required=True)
        s.add_argument("--text", required=True)
        s.add_argument("--out", default="/tmp/twin-call-reply")
        s.add_argument("--only", choices=["first", "rest"])
        s.add_argument("--budget-s", type=float)
        s.add_argument("--precached-on-mac", action="store_true")
        s.add_argument("--stream-commits", action="store_true",
                       help="print each commit as a flushed JSON line "
                            "the moment it is ready")
    s = sub.add_parser("heard")
    s.add_argument("--json", required=True)
    s = sub.add_parser("session")
    s.add_argument("action",
                   choices=["start", "poll", "handled", "end", "check"])
    s.add_argument("--turn-id")
    s.add_argument("--baseline")
    s.add_argument("--call-id")
    s = sub.add_parser("ack")
    s.add_argument("--history", help="say_audio_ack_history.jsonl path")
    s.add_argument("--latest", help="say_audio_ack.json path")
    s.add_argument("--expected", default="",
                   help="comma-separated expected part ids")
    s = sub.add_parser("latency")
    s.add_argument("--record")
    s.add_argument("--summary", action="store_true")
    s = sub.add_parser("openers")
    s.add_argument("--precache", action="store_true",
                   help="render missing opener/recovery lines VM-side")
    s = sub.add_parser("benchmark")
    s.add_argument("--render-real", action="store_true")
    a = ap.parse_args()
    if a.cmd == "plan":
        print(json.dumps(plan(a.turn_id, a.text), indent=2))
    elif a.cmd == "render":
        cb = None
        if a.stream_commits:
            def cb(commit):
                print(json.dumps({"commit_ready": commit}),
                      flush=True)
        print(json.dumps(render(
            a.turn_id, a.text, Path(a.out), only=a.only,
            budget_s=a.budget_s, precached_on_mac=a.precached_on_mac,
            on_commit=cb), indent=2))
    elif a.cmd == "heard":
        state = _load_state()
        print(json.dumps(classify_heard(
            json.loads(a.json), set(state.get("handled", []))),
            indent=2))
    elif a.cmd == "session":
        print(json.dumps(session(a.action, turn_id=a.turn_id,
                                 baseline=a.baseline,
                                 call_id=a.call_id), indent=2))
    elif a.cmd == "ack":
        rows = []
        if a.history and Path(a.history).exists():
            for line in Path(a.history).read_text().splitlines():
                try: rows.append(json.loads(line))
                except Exception: pass
        if not rows and a.latest and Path(a.latest).exists():
            try: rows = [json.loads(Path(a.latest).read_text())]
            except Exception: rows = []
        print(json.dumps(ack_status(
            rows, [x for x in a.expected.split(",") if x]), indent=2))
    elif a.cmd == "latency":
        print(json.dumps(latency_summary() if a.summary
                         else log_latency(json.loads(a.record)),
                         indent=2))
    elif a.cmd == "openers":
        print(json.dumps(precache_openers() if a.precache
                         else opener_status(), indent=2))
    elif a.cmd == "benchmark":
        texts = [
            "Yes. Example University starts on February fifteen, so "
            "arrive early for orientation.",
            "Good question. Quantum tunnelling is when a "
            "particle passes through a barrier it should not cross, "
            "because its wave spreads out.",
            "Photosynthesis converts sunlight, water and carbon "
            "dioxide into glucose and oxygen inside chloroplasts. "
            "That is why plants need light to grow properly."]
        print(json.dumps(benchmark(texts,
                                   render_real=a.render_real),
                         indent=2))

if __name__ == "__main__":
    main()
