#!/usr/bin/env python3
import asyncio, hashlib, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import call_operator as op
import daemon as d

def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond: raise SystemExit(1)

FAKE_MP3 = b"ID3" + b"\x00" * 3000
TMP = Path("/tmp/test-call-operator"); TMP.mkdir(exist_ok=True)
op.STATE = TMP / "state.json"; op.LATENCY = TMP / "latency.jsonl"
for f in (op.STATE, op.LATENCY): f.unlink(missing_ok=True)

# --- split: clause-aware, abbreviations, markdown, overflow ---
parts = op.split_reply("Yes Example University starts February fifteen. Bring your student card and arrive early for orientation week events.")
check("split 2 parts", len(parts) == 2)
long = op.split_reply(" ".join(["word"]*40) + ".")
check("long chunked <=14 words, no content lost",
      all(len(p.split()) <= 14 for p in long)
      and sum(len(p.split()) for p in long) == 40)
check("cap 4 parts", len(op.split_reply("One. Two. Three. Four. Five.")) == 4)
photo = op.split_reply("Photosynthesis converts sunlight, water and carbon dioxide into glucose and oxygen inside chloroplasts. That is why plants need light.")
check("clause-aware first cut (not 'into.')",
      photo[0].endswith("glucose,") and len(photo[0].split()) <= 10)
check("abbrev/decimal not split",
      op.split_reply("Dr. Smith said e.g. this works at 3.5 percent. Really?")
      == ["Dr. Smith said e.g. this works at 3.5 percent.", "Really?"])
check("markdown/url cleaned",
      op.split_reply("**Yes**. See [the guide](https://example.com/x) now.")
      == ["Yes.", "See the guide now."])
check("question mark preserved",
      op.split_reply("Do you want the short version or the full explanation of how this works today?")[-1].endswith("?"))
check("repeated sentence deduped",
      op.split_reply("Yes. Yes. That works.")
      == ["Yes.", "That works."])
p = op.plan("t9", "One. Two. Three. Four. Five. Six.", precache_dirs=[])
check("overflow reported, never silent",
      p["truncated"] and "Five." in p["overflow_text"] and "warning" in p)
p = op.plan("t9", "Yes. That works.", precache_dirs=[])
check("plan ids/final", p["parts"][0]["final"] is False and p["parts"][-1]["final"] is True
      and all(x["id"].startswith("muse-t9-") for x in p["parts"]))

# --- precache fixture ---
pre = TMP / "precache"; pre.mkdir(exist_ok=True)
def add_precache(text):
    digest = hashlib.sha256(text.encode()).hexdigest()[:8]
    eid = f"muse-precache-test-{digest}"
    (pre / f"{eid}.mp3").write_bytes(FAKE_MP3)
    (pre / f"{eid}.precache.json").write_text(json.dumps({
        "id": eid, "kind": "precache", "turn_id": None, "text": text,
        "audio_file": f"audio_inbox/{eid}.mp3", "format": "mp3",
        "bytes": len(FAKE_MP3),
        "sha256": hashlib.sha256(FAKE_MP3).hexdigest(),
        "part_index": 0, "final": True,
        "created_ts": time.time(), "expires_ts": time.time() + 86400}))
    return eid
yes_id = add_precache("Yes.")
add_precache("Okay.")
check("plan annotates precache hit",
      op.plan("t1", "Yes. Novel bit here.", [pre])["parts"][0]["precached"])
st = op.opener_status([pre])
check("opener status missing list",
      "Good question." in st["missing"]
      and "Yes." not in st["missing"])

# --- render with fake streaming renderer ---
calls = []
def fake_renderer(delays=None, fail_substr=None, fail_once=None):
    def render(text, deadline):
        calls.append(text)
        if fail_substr and fail_substr in text:
            time.sleep((delays or {}).get(text, 0))
            raise RuntimeError("synth boom")
        if fail_once and fail_once in text and calls.count(text) == 1:
            raise RuntimeError("transient")
        time.sleep((delays or {}).get(text, 0.01))
        return FAKE_MP3, {"first_byte_s": 0.005, "total_s": 0.01,
                          "bytes": len(FAKE_MP3)}
    return render

# stream commits: part 0 ready while part 1 still rendering
seen_commits = []
r = op.render("ts1", "Short answer here. A much longer second part follows after that.",
              TMP / "r1", precache_dirs=[], cache_dir=None, log=False,
              renderer=fake_renderer(delays={
                  "A much longer second part follows after that.": 0.4}),
              on_commit=lambda c: seen_commits.append(
                  (c["label"], time.monotonic())))
check("stream commit order first->rest",
      [c["label"] for c in r["commits"]] == ["first", "rest"]
      and r["render_first_s"] < r["render_total_s"] - 0.2)
check("on_commit fired during render", len(seen_commits) == 2)
check("copy plan commit last per commit",
      all(c["copy_plan"][-1].get("commit") for c in r["commits"]))

# precache reuse: no synth for part 0, fresh audio name (daemon
# deletes say audio after playback; precache basename must survive)
calls.clear()
r = op.render("ts2", "Yes. A novel explanation follows here.",
              TMP / "r2", precache_dirs=[pre], cache_dir=None, log=False,
              renderer=fake_renderer())
check("precache part not re-rendered",
      r["sources"][0] == "precache" and "Yes." not in calls)
check("reused audio under fresh name",
      yes_id not in r["copy_plan"][0]["mac_path"])

# all-precached fast path only when verified on Mac
calls.clear()
r = op.render("ts3", "Yes. Okay.", TMP / "r3",
              precache_dirs=[pre], cache_dir=None, log=False,
              precached_on_mac=True, renderer=fake_renderer())
check("all-precached text mode, zero render",
      r["mode"] == "text_precached" and not calls
      and r["copy_plan"][0]["mac_path"].endswith("say.json"))
r = op.render("ts3b", "Yes. Okay.", TMP / "r3b",
              precache_dirs=[pre], cache_dir=None, log=False,
              renderer=fake_renderer())
check("without on-mac proof, audio mode", r["mode"] == "audio")

# cache: second render of same novel text hits VM cache
calls.clear(); cache = TMP / "cache"
import shutil; shutil.rmtree(cache, ignore_errors=True)
shutil.rmtree(TMP / "op_precache", ignore_errors=True)
for turn in ("tc1", "tc2"):
    r = op.render(turn, "A completely novel sentence for caching.",
                  TMP / turn, precache_dirs=[], cache_dir=cache,
                  log=False, renderer=fake_renderer())
check("render cache hit second time",
      r["sources"][0] == "cache" and len(calls) == 1)

# retry once on fast transient failure
r = op.render("tr1", "Retry this novel line please.", TMP / "r4",
              precache_dirs=[], cache_dir=None, log=False,
              renderer=fake_renderer(fail_once="Retry"))
check("bounded retry succeeds", r["part_timings"][0]["attempts"] == 2)

# partial failure after stream commit: closer closes turn, drop named
r = op.render("tf1", "First part fine. This part will fail badly.",
              TMP / "r5", precache_dirs=[pre], cache_dir=None, log=False,
              renderer=fake_renderer(
                  fail_substr="fail badly",
                  delays={"This part will fail badly.": 0.3}))
check("partial failure dropped_texts named",
      r["dropped_texts"] == ["This part will fail badly."])
last = json.loads(Path(r["commits"][-1]["copy_plan"][-1]["vm_path"]).read_text())
check("final-fix closer part 1 final",
      last["part_index"] == 1 and last["final"] is True
      and last["text"] == "Okay.")

# part 0 fails, rest succeeds: renumbered contiguous from 0
r = op.render("tf2", "Boom goes first. Second part survives fine.",
              TMP / "r6", precache_dirs=[], cache_dir=None, log=False,
              renderer=fake_renderer(fail_substr="Boom"))
batch = json.loads(Path(r["commits"][-1]["copy_plan"][-1]["vm_path"]).read_text())
check("renumbered after part0 failure",
      batch["part_index"] == 0 and batch["final"] is True
      and "Second part" in batch["text"])
try:
    op.render("tf3", "Boom only line.", TMP / "r7", precache_dirs=[],
              cache_dir=None, log=False,
              renderer=fake_renderer(fail_substr="Boom"))
    check("all-fail raises", False)
except RuntimeError:
    check("all-fail raises", True)

# --- true streaming capture: bad magic + stall abort fast ---
bad = TMP / "fake_tts_bad.py"
bad.write_text("#!/usr/bin/env python3\nimport sys; sys.stdin.read();"
               " sys.stdout.buffer.write(b'NOPE'+b'x'*3000)\n")
bad.chmod(0o755)
real_tts, op.TTS = op.TTS, str(bad)
try:
    op._tts_stream("hello", deadline_s=5)
    check("bad magic rejected", False)
except RuntimeError:
    check("bad magic rejected", True)
slow = TMP / "fake_tts_slow.py"
slow.write_text("#!/usr/bin/env python3\nimport sys,time;"
                " sys.stdin.read(); time.sleep(30)\n")
slow.chmod(0o755)
op.TTS = str(slow)
t0 = time.monotonic()
try:
    op._tts_stream("hello", deadline_s=10, stall_s=0.5)
    check("stall aborted", False)
except TimeoutError:
    check("stall aborted fast", time.monotonic() - t0 < 3)
op.TTS = real_tts

# --- precache_openers renders only missing, then nothing ---
out_pre = TMP / "op_precache"
r = op.precache_openers(out=out_pre, precache_dirs=[pre, out_pre],
                        renderer=fake_renderer())
check("precache_openers rendered missing only",
      not r["errors"] and len(r["rendered"]) >= 8
      and "Yes." in r["already_precached"])
r2 = op.precache_openers(out=out_pre, precache_dirs=[pre, out_pre],
                         renderer=fake_renderer())
check("precache_openers idempotent", r2["rendered"] == [])

# --- heard classification: novel, urgency, garbled, skew ---
now = time.time()
c = op.classify_heard({"turn_id": "a", "text": "What is quantum tunnelling?",
                       "needs_brain": True, "ts": now, "deadline_ts": now+25}, set(), now)
check("novel question reply_now", c["action"] == "reply_now" and c["seconds_left"] > 24)
check("novel guidance explain, no canned answer",
      c["novel"]["kind"] == "explain" and c["render_budget_s"] > 20)
check("opinion guidance",
      op.novel_hint("Should I take the job?")["kind"] == "opinion")
check("local skip", op.classify_heard({"turn_id": "b", "needs_brain": False}, set(), now)["action"] == "skip_local")
check("handled skip", op.classify_heard({"turn_id": "a", "needs_brain": True}, {"a"}, now)["action"] == "skip")
check("expired recover", op.classify_heard({"turn_id": "c", "needs_brain": True,
      "deadline_ts": now-1}, set(), now)["action"] == "expired_recover")
check("end", op.classify_heard({"turn_id": "d", "local_action": "end_converse"}, set(), now)["action"] == "end")
check("garbled recover not invented answer",
      op.classify_heard({"turn_id": "e", "text": "[inaudible]",
                         "needs_brain": True, "deadline_ts": now+20},
                        set(), now)["action"] == "garbled_recover")
crit = op.classify_heard({"turn_id": "f", "text": "Why is the sky blue?",
                          "needs_brain": True, "deadline_ts": now+4},
                         set(), now)
check("critical urgency caps words/budget",
      crit["urgency"] == "critical" and crit["max_reply_words"] == 8
      and crit["render_budget_s"] == 1.0)
skew = op.classify_heard({"turn_id": "g", "text": "When is gym?",
                          "needs_brain": True, "ts": now+999,
                          "deadline_ts": now+9999}, set(), now)
check("clock skew cannot inflate budget", skew["seconds_left"] <= 25)

# --- session poll discipline ---
op.session("start", baseline="base", call_id="c1")
op.session("poll", turn_id="base")
op.session("handled", turn_id="a")
chk = op.session("check")
check("session active, handled, no warning",
      chk["active"] and chk["handled"] == ["a"] and chk["warning"] is None
      and chk["poll_count"] == 1)
state = json.loads(op.STATE.read_text())
state["last_poll_ts"] = time.time() - 30
op.STATE.write_text(json.dumps(state))
check("stale poll warned", "POLL STALE" in op.session("check")["warning"])
op.STATE.write_text("{corrupt")
check("corrupt state recovered, no crash",
      op.session("check")["warning"] is not None)
op.session("end")
check("ended session warns", "NO ACTIVE" in op.session("check")["warning"])

# --- daemon batch/drain contract (unchanged daemon interface) ---
check("batch parse", len(d.parse_say_audio_batch({"id": "b1", "parts": [{"id": "x"}, {"id": "y"}]})) == 2)
check("single parse", len(d.parse_say_audio_batch({"id": "x"})) == 1)
check("part wait >=20 default", d.PART_WAIT_SECS >= 20)
async def drain_test():
    q = asyncio.Queue()
    q.put_nowait(("t1", "second.", 2, True, None))
    q.put_nowait(("t1", "first.", 1, False, None))
    q.put_nowait(("t1", "first dup.", 1, False, None))
    q.put_nowait(("other", "keep.", 0, True, None))
    got = await d.drain_say_audio_parts(q, "t1", False, wait_secs=2)
    return got, q.qsize()
got, left = asyncio.run(drain_test())
check("drain sorted deduped", [t for t, _ in got] == ["first.", "second."])
check("other turn untouched in queue", left == 2)

# --- latency summary: percentiles, estimate, corrupt tolerance ---
op.LATENCY.unlink(missing_ok=True)
op.log_latency({"turn_id": "a", "detect_s": 0.5, "compose_s": 2.0,
                "render_first_s": 1.0, "copy_s": 0.5,
                "render_total_s": 1.2, "parts": 2, "cache_hits": 1})
op.log_latency({"turn_id": "b", "render_total_s": 0.8, "total_s": 3.0,
                "parts": 2, "cache_hits": 2, "failed_parts": 1})
with op.LATENCY.open("a") as f: f.write("{broken\n")
s = op.latency_summary()
check("latency summary p50/p95/corrupt/reuse",
      s["records"] == 2 and s["corrupt_lines"] == 1
      and s["render_total_s"]["max"] == 1.2
      and s["total_s"]["p95"] == 4.0 and s["reuse_rate"] == 0.75
      and s["failed_parts_total"] == 1)
# --- cycle3 ack resolution: rejection wins over played ---
_r = op.ack_status([{"id": "p1", "status": "rejected",
                     "reason": "sha256_mismatch", "ack_seq": 1},
                    {"id": "p0", "status": "played", "ack_seq": 2}],
                   ["p0", "p1"])
check("ack rejection wins recover", _r["action"] == "recover"
      and _r["rejected"][0]["id"] == "p1")
check("ack duplicate benign",
      op.ack_status([{"id": "x", "status": "rejected",
                      "reason": "duplicate"}])["action"] == "wait")
check("ack missing waits",
      op.ack_status([], ["p0"])["action"] == "wait")
check("ack played done",
      op.ack_status([{"id": "p0", "status": "played"}],
                    ["p0"])["action"] == "done")

print("ALL PASS")
