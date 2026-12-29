#!/usr/bin/env python3
import hashlib, json, tempfile, time
from pathlib import Path
import fast_operator as f

n = 0
def check(name, cond):
    global n; n += 1
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name

check("fact school", f.fact_match("What's my school name?")
      == "Example Senior High School.")
check("fact units", "maths" in f.fact_match("name of the units?"))
check("fact mum", f.fact_match("what's my mom's name?") == "Example Mum.")
check("novel no fact", f.fact_match("why is the sky blue?") is None)
check("shorten preamble", f.shorten(
    "Good question. The sky looks blue because air scatters "
    "blue light more than other colours, which is called Rayleigh "
    "scattering and happens all day.")
    .startswith("The sky looks blue"))
check("shorten merges ack polarity, keeps answer",
      f.shorten("Yes. Extra detail here.") == "Yes, Extra detail here."
      and f.shorten("Yes. Example University starts February fifteenth.")
      == "Yes, Example University starts February fifteenth."
      and f.shorten("No. You do not need your card tomorrow.")
      .startswith("No, You do not"))
check("shorten word cap", len(f.shorten(
    " ".join(["word"] * 30) + ".").split()) <= 15)
h = {"turn_id": "t1", "text": "What's my school name?",
     "needs_brain": True, "ts": time.time(),
     "deadline_ts": time.time() + 25}
d = f.detect(h)
check("detect fact", d["fact_answer"] is not None)
check("detect fast", d["detect_ms"] < 50)
h2 = {**h, "turn_id": "t2", "text": "why is the sky blue?"}
check("detect novel compose",
      f.detect(h2)["next"] == "compose_one_sentence_then_answer")
# answer with fake renderer: novel = audio+manifest = 2 writes
def fake(text, deadline):
    return b"ID3" + b"x" * 2000, {"first_byte_s": 0.01}
with tempfile.TemporaryDirectory() as td:
    r = f.answer("t3", "Air scatters blue light most. "
                 "Long extra explanation follows here.", td,
                 precached_on_mac=False, renderer=fake)
    check("novel 2 writes", r["mac_writes"] == 2)
    check("novel short", "extra" not in r["short_text"])
# watcher emits new turn only
with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "heard.json"
    p.write_text(json.dumps({"turn_id": "a", "text": "hi",
                             "needs_brain": True}))
    ev = f.watch(p, seconds=0.3)
    check("watch one event", len(ev) == 1 and ev[0]["turn_id"] == "a")
print(f"ALL PASS {n} checks")

# --- aggressive cycle: fact guards, expiry, one-part, garble, sim ---
import call_operator as op
for q in ("what's my friend's name? I forgot", "how old is my brother?",
          "should I change my uni course?", "call my mum please",
          "what was my workout PR today?", "when does school start?",
          "what is my dad's name?", "is my old phone better?",
          "am i in perth?"):
    check(f"fact guard no false hit: {q}", f.fact_match(q) is None)
check("fact expiry driving/github",
      f.fact_match("when is my driving test?",
                   now=f._utc(2026, 12, 30)) is None
      and f.fact_match("github check", now=f._utc(2026, 12, 30))
      is None)
check("all fact answers one sentence",
      all(len(op._sentences(a)) == 1 for _, a, _ in f.FACTS))
check("shorten keeps question mark + negation",
      f.shorten("Do you want the short version or the full "
                "explanation of how this works today please?").endswith("?")
      and "not" in f.shorten(
          "You should train today because resting again will not "
          "help your progress this week at all."))
plan14 = f.answer_plan(
    "t14", "Example Course starts February fifteenth at Example University Campus "
    "campus with orientation the week before classes begin.",
    precached_on_mac=False)
check("14-word answer single part 2 writes",
      len(plan14["parts"]) == 1
      and plan14["estimated_mac_writes"] == 2)
for txt, kind in (("[Music]", "non_speech"), ("uh", "filler_only"),
                  ("thanks for watching", "hallucination"),
                  ("...", "empty"),
                  ("So now, it would be...", "incomplete")):
    c = op.classify_heard({"turn_id": "g", "text": txt,
                           "needs_brain": True, "ts": time.time(),
                           "deadline_ts": time.time() + 25}, set())
    check(f"garbled {txt}", c["action"] == "garbled_recover"
          and c["garbled_kind"] == kind)
c = op.classify_heard({"turn_id": "g", "text": "Thank you.",
                       "needs_brain": True, "ts": time.time(),
                       "deadline_ts": time.time() + 25}, set())
check("thank you is ack not garble",
      c["action"] == "reply_now" and c["novel"]["kind"] == "ack"
      and c["max_reply_sentences"] == 1 and c["max_reply_words"] == 14)
lines = [op.classify_heard(
    {"turn_id": "g", "text": "uh", "needs_brain": True,
     "ts": time.time(), "deadline_ts": time.time() + 25,
     "garbled_streak": i}, set()) for i in range(3)]
check("garbled escalation ends loop",
      [x["recovery_text"] for x in lines] == op.RECOVERY_LINES
      and lines[-1]["end_after"] is True)
_cache_dir = Path(tempfile.mkdtemp(prefix="fast-operator-precache-"))
_old_precache_dirs = op.DEFAULT_PRECACHE_DIRS
op.DEFAULT_PRECACHE_DIRS = [_cache_dir]
_cache_text = op.RECOVERY_LINES[0]
_cache_audio = b"ID3" + b"x" * 3000
_cache_id = "fixture-" + hashlib.sha256(_cache_text.encode()).hexdigest()[:8]
(_cache_dir / f"{_cache_id}.mp3").write_bytes(_cache_audio)
(_cache_dir / f"{_cache_id}.precache.json").write_text(json.dumps({
    "id": _cache_id, "text": _cache_text, "audio_file": f"{_cache_id}.mp3",
    "bytes": len(_cache_audio),
    "sha256": hashlib.sha256(_cache_audio).hexdigest()}))
op._PRECACHE_CACHE.clear()
d = f.detect({**h, "turn_id": "tg", "text": "[Music]"},
             precached_on_mac=True)
check("detect garbled recovery one write with precache fixture",
      d["next"] == "speak_recovery_one_write"
      and d["answer_plan"]["estimated_mac_writes"] == 1
      and d["answer_plan"]["all_precached"])
d = f.detect({**h, "turn_id": "te", "text": "hi",
              "ts": time.time() - 30,
              "deadline_ts": time.time() - 5})
check("detect expired do not send",
      d["next"] == "do_not_send_stay_polling")
check("novel hint one sentence",
      "ONE sentence" in op.novel_hint("why is the sky blue?")["shape"])
sim = f.latency_sim()
check("sim v3 routes + one sentence + max 2 writes",
      sim["routes"]["local"] == 9
      and sim["all_answers_one_sentence"]
      and sim["max_writes"] == 2
      and sum(1 for r in sim["v3_rows"]
              if r["route"] != "local") == 4)
check("sim first word opener-capped, novel slower than fact",
      sim["brain_first_word_s"]["p95"] <= 1.2
      and sim["novel_answer_ready_s"]["p50"]
      > sim["fact_answer_ready_s"]["p50"])
# Fact lane exact-question only (cycle2): negation/opinion/action/
# second question attached goes brain, never canned fact.
for q in ["don't tell me my school name",
          "what does my dad do for fun",
          "when are certificates cancelled",
          "how old am I really",
          "what is my name and where do I live",
          "github student pack is bad"]:
    check(f"fact reject {q!r}", f.fact_match(q) is None)
for q in ["what's my school name", "what does my dad do for work",
          "when are certificates", "where do I live"]:
    check(f"fact keep {q!r}", f.fact_match(q) is not None)
# Audit cycle2 operator guards
import think_fast as _tf, call_operator as _op, time as _time
for q in ["which units should I drop?","what's my workout PR today?",
          "what is my school's mascot?"]:
    check(f"fact guard {q!r}", f.fact_match(q) is None)
for q in ["whats my name","what is my mums name"]:
    check(f"fact variant {q!r}", f.fact_match(q) is not None)
check("precomputed remind brain",
      _tf.precomputed_match("remind me later what I said") is None)
check("precomputed are-you-working brain",
      _tf.precomputed_match("are you working on my homework?") is None)
check("shorten keeps negation",
      "not tomorrow" in f.shorten("Yes, you can go. But not tomorrow."))
check("clean symbols", "less than" in _op.clean_spoken("under <5")
      and "times" in _op.clean_spoken("3 * 4"))
check("plan overlong", _op.plan("t"," ".join(["w"]*44),
      single_part=True)["overlong"])
check("garble you valid", _op.garbled_kind("you") is None)
check("classify end beats handled",
      _op.classify_heard({"turn_id":"y","local_action":"end_converse"},
                         {"y"})["action"]=="end")
check("classify late expired",
      _op.classify_heard({"turn_id":"x","text":"hi","needs_brain":True,
        "ts":_time.time(),"deadline_ts":_time.time()+0.5},
        set())["action"]=="expired_recover")
op.DEFAULT_PRECACHE_DIRS = _old_precache_dirs
op._PRECACHE_CACHE.clear()
print(f"AGGRESSIVE CYCLE PASS {n} checks total")
