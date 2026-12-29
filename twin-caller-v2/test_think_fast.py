#!/usr/bin/env python3
import hashlib, json, tempfile, time
from pathlib import Path
import think_fast as t
import fast_operator as f
import call_operator as op

n = 0
def check(name, cond):
    global n; n += 1
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name

def heard(text):
    return {"turn_id": "x", "text": text, "needs_brain": True,
            "ts": time.time(), "deadline_ts": time.time() + 25}

check("precomputed sky", "scatters" in t.precomputed_match(
    "why is the sky blue?"))
check("precomputed friend clarify", "Which friend" in
      t.precomputed_match("what's my friend's name? I forgot"))
for q in t.BRAIN_ONLY_EXAMPLES:
    check(f"brain-only no canned: {q}",
          t.precomputed_match(q) is None and f.fact_match(q) is None)
check("dynamic time never canned",
      t.precomputed_match("what time is it?") is None)
_cache_dir = Path(tempfile.mkdtemp(prefix="think-fast-precache-"))
_old_precache_dirs = op.DEFAULT_PRECACHE_DIRS
_fact_answer = f.fact_match("What's my school name?")
_cache_audio = b"ID3" + b"x" * 3000
_cache_id = "fixture-" + hashlib.sha256(_fact_answer.encode()).hexdigest()[:8]
(_cache_dir / f"{_cache_id}.mp3").write_bytes(_cache_audio)
(_cache_dir / f"{_cache_id}.precache.json").write_text(json.dumps({
    "id": _cache_id, "text": _fact_answer, "audio_file": f"{_cache_id}.mp3",
    "bytes": len(_cache_audio),
    "sha256": hashlib.sha256(_cache_audio).hexdigest()}))
op.DEFAULT_PRECACHE_DIRS = [_cache_dir]
op._PRECACHE_CACHE.clear()
p = t.think_plan(heard("What's my school name?"), precached_on_mac=True)
check("fact zero compose 1 write",
      p["route"] == "fact_zero_compose"
      and p["compose_assumed_s"] == 0.0
      and p["answer_plan"]["estimated_mac_writes"] == 1
      and p["answer_plan"]["all_precached"])
p = t.think_plan(heard("why is the sky blue?"))
check("precomputed zero compose one sentence",
      p["route"] == "precomputed_zero_compose"
      and len(op._sentences(p["answer"])) == 1
      and len(p["answer"].split()) <= 14)
p = t.think_plan(heard("should I train legs tomorrow?"))
check("novel template fill, compose honest None",
      p["route"] == "template_fill" and p["template"] == "explain"
      and p["compose_assumed_s"] is None
      and "cannot speed" in p["honest"])
check("fill one sentence capped",
      len(op._sentences(t.fill_template(
          "yes", "if your legs feel recovered and you slept well "
                 "last night and ate enough protein today friend"))) == 1)
check("defer template no slot needed",
      "check in chat" in t.fill_template("defer"))
check("all templates one sentence",
      all(len(op._sentences(t.fill_template(s, "slot here"))) == 1
          for s in t.TEMPLATES))
check("all precomputed one sentence <=14w",
      all(len(op._sentences(a)) == 1 and len(a.split()) <= 14
          for _, a, _ in t.PRECOMPUTED if a))
b = t.latency_budget()
check("budget ordering zero<template<old",
      b["zero_compose_fact_ready_s"]
      < b["template_novel_answer_ready_s"]
      < b["old_novel_answer_ready_s"]
      and b["first_word_opener_s"] == 1.2)
check("poll plan tight no sleep",
      "no sleep" in t.POLL_PLAN["loop"])
bench = t.bench(500)
check("think_plan fast <5ms", bench["think_plan_ms_per_call"] < 5)
op.DEFAULT_PRECACHE_DIRS = _old_precache_dirs
op._PRECACHE_CACHE.clear()
print(f"ALL PASS {n} checks bench={bench} budget={b}")
