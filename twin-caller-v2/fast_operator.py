#!/usr/bin/env python3
"""Fast mode for twin caller operator (VM side, offline).

Goal: any question answered faster + normal. Bottleneck audit
2026-12-28 live test: daemon local turns instant; brain turns =
parent poll detect (tool round trips, gaps missed turns 11-12)
+ compose + TTS render (~0.7-2.1s/part measured) + sequential
VM->Mac file copies (2-5 writes/reply). Software here attacks
every stage except parent compose, which no script can do:

  detect   classify + fact-bank match + opener commit plan in one
           call; opener is ONE say.json write (precached on Mac)
           so first words play while answer renders/copies
  answer   shorten to ONE sentence (<=14 words target), render
           parallel, copy plan minimised (fact/opener hits = 1
           write, novel = audio+manifest, 2 writes)
  facts    personal fact bank, answers pre-rendered VM-side into
           operator_precache; deploy live-load = precached_on_mac
  watch    50ms mtime watcher for a local heard.json mirror;
           emits new turns only (simulation/VM mirror use)
  latency  stage timings logged per turn

Honest limits: no Muse voice/API/socket route is exposed to this
VM (docs/voice.md: voice conversation lives in Muse apps, does
not dial; no phone number). Mac heard.json is only reachable via
parent device tool polling - watcher cannot read Mac directly.
Parent must still stay polling whole call and compose answers.
"""
import argparse, json, re, time
from pathlib import Path
import call_operator as op

HERE = Path(__file__).parent
# Fact bank: EXPLICIT identity/schedule questions only. The old
# keyword patterns answered wrongly in free convo ("what's my
# friend's name" -> "User Example", "how old is my brother" ->
# "Seventeen", "call my mum" -> "Example Mum", workout PR -> Workout A).
# Anything not matching exactly goes to the brain. Dated facts carry
# a valid-until (Example City epoch); after it they fall through to brain
# instead of answering stale. Answers are ONE sentence each.
import datetime as _dt
def _utc(y, mo, d, h=0, mi=0):
    return _dt.datetime(y, mo, d, h, mi,
                        tzinfo=_dt.timezone(_dt.timedelta(hours=8))
                        ).timestamp()
FACTS = [
    (r"what(?:'s| is)? (?:my|the) school|which school|school name|"
     r"where did i go to school",
     "Example Senior High School.", None),
    (r"what(?:'s| is)? my (?:course|degree)|which (?:course|uni)|"
     r"what am i studying|where am i studying|"
     r"when does (?:my )?(?:course|uni|uniready) start",
     "Example Course at Example University, starts February fifteenth.",
     _utc(2027, 2, 15)),
    (r"what(?: are)? my units|name of (?:the|my) units|which units|"
     r"what units am i (?:doing|taking)",
     "Communication, academic writing, maths, and science.",
     _utc(2027, 7, 1)),
    (r"(?:mum|mom|mother)(?:'s)? name|"
     r"what(?:'s| is) my (?:mum|mom|mother) called",
     "Example Mum.", None),
    (r"where does my (?:dad|father) work|"
     r"what does my (?:dad|father) do(?: for work)?",
     "Family details are not configured.", None),
    (r"what(?:'s| is) my (?:workout|gym routine|training split)|"
     r"which workout",
     "Workout A only, consistent not PRs.",
     _utc(2027, 1, 1)),
    (r"when are (?:my )?certificates|"
     r"certificate (?:days|times|schedule)",
     "Certificates Monday, Wednesday, Friday at twelve.",
     _utc(2027, 1, 1)),
    (r"when is my (?:driving test|pda)|"
     r"driving test (?:when|time|where)",
     "Driving test Tuesday ten thirty-five at Success.",
     _utc(2026, 12, 29, 10, 35)),
    (r"github (?:check|student)|copilot (?:student|check|unlocked)",
     "GitHub check tonight, Copilot Student if unlocked.",
     _utc(2026, 12, 29)),
    (r"what(?:'s| is) my playlist|dumbo chill sleep playlist",
     "Dumbo chill sleep, weekly add Mondays.", None),
    (r"where do i live|what city do i live in",
     "Example City, Western Australia.", None),
    (r"how old am i|what(?:'s| is) my age",
     "Seventeen.", _utc(2027, 1, 1)),
    (r"what(?:'s| is) my (?:full )?name",
     "User Example.", None),
    (r"how tall am i|what(?:'s| is) my height",
     "About one eighty centimetres.", None),
    (r"what languages do i speak|do i speak arabic",
     "English.", None),
    (r"what does my brother play",
     "Family details are not configured.", None),
    (r"when is class registration|when do classes open",
     "Class registration opens January sixth.", _utc(2027, 1, 7)),
    (r"when is census", "Census date is March twelfth.",
     _utc(2027, 3, 13)),
    (r"what gym do i go to|which gym", "Example Gym.",
     _utc(2027, 7, 1)),
    (r"how much do i weigh|what(?:'s| is) my weight",
     "Around sixty kilos, food is the bottleneck.",
     _utc(2027, 2, 1)),
    (r"what(?:'s| is) my favou?rite song",
     "Example Song.", _utc(2027, 4, 1)),
    (r"what(?:'s| is) my github",
     "GitHub github_example one, Student Copilot is active.", None),
    (r"what(?:'s| is) my minecraft name",
     "Game name is not configured.", None),
    (r"when is the egypt trip",
     "Travel details are not configured.", _utc(2027, 8, 1)),
    (r"what car do i want", "Hatchback, eleven to twelve thousand.",
     _utc(2028, 1, 1)),
    (r"where do i work", "Work details are not configured.", _utc(2027, 4, 1)),
    (r"why is the sky blue",
     "Air scatters blue light more than other colours.", None),
]
OPENERS_FAST = ["Got it.", "Good question.",
                "Okay.", "Yes.", "No."]

_FACT_REJECT = re.compile(
    r"\b(do not|don't|dont|never|should|cancelled|canceled|"
    r"really|add|call|send|remind|change|delete|bad|good|"
    r"opinion|think|why|how come|better|tomorrow|due|pr|codes|"
    r"his|her|brother|friend|turning|mascot|drop|next)\b"
    r"|\band\b.*\b(what|where|when|who|how)\b")

def fact_match(text, now=None):
    t = " ".join((text or "").lower().replace("\u2019", "'")
                 .split()).strip(" ?.")
    t = (t.replace("whats ", "what's ").replace("mums ", "mum's ")
         .replace("moms ", "mom's "))
    # Fact lane is exact-question only: negation, opinion, action
    # or a second question attached goes to the brain, even though
    # the substring pattern matches ("don't tell me my school",
    # "what does my dad do for fun", "certificates cancelled").
    if not t or len(t.split()) > 10 or _FACT_REJECT.search(t):
        return None
    if "for fun" in t or "in arabic" in t:
        return None
    now = time.time() if now is None else now
    for pat, ans, valid_until in FACTS:
        if valid_until is not None and now > valid_until:
            continue
        if re.search(pat, t):
            return ans
    return None

_ACK_ONLY = re.compile(
    r"^(yes|no|yeah|yep|nope|okay|ok|got it|good question|"
    r"here is the thing|right|sure)(,? friend)?[.!]?$", re.I)
_PREAMBLE = re.compile(
    r"^(okay|got it|good question|here is|so|well)[,. ]", re.I)
_NEG = {"not", "never", "no", "n't", "cannot", "can't", "won't",
        "don't", "doesn't", "isn't", "aren't"}

def shorten(text, max_words=14):
    """ONE sentence, answer-first. An ack-only first sentence
    ('Yes, friend.') used to swallow the real answer sentence;
    now polarity is merged into the answer ('Yes, Example University starts
    ...'). Pure preamble is dropped. Truncation preserves ?/!
    and never silently drops a negation in the dropped tail."""
    cleaned = op.clean_spoken(text)
    sents = op._sentences(cleaned)
    if not sents:
        return ""
    prefix = ""
    if len(sents) > 1 and _ACK_ONLY.match(sents[0].strip()):
        head = sents[0].strip().rstrip(".!").lower()
        if head.startswith(("yes", "yeah", "yep")):
            prefix = "Yes, "
        elif head.startswith(("no", "nope")):
            prefix = "No, "
        sents = sents[1:]
    elif len(sents) > 1 and _ACK_ONLY.match(sents[0].strip()):
        sents = sents[1:]
    s = sents[0]
    # Never drop a second sentence carrying negation/condition:
    # "Yes, you can go. But not tomorrow." must not flip meaning.
    if len(sents) > 1 and re.search(
            r"\b(not|never|no|but|unless|only if|except|without|"
            r"instead|before|after|cancelled|canceled)\b",
            sents[1].lower()):
        tail = sents[1].strip().rstrip(".!?")
        tail = re.sub(r"^(but|however),?\s+", "", tail, flags=re.I)
        s = (s.rstrip(".!?") + ", but "
             + tail[:1].lower() + tail[1:] + ".")
    if prefix and s:
        s = prefix + s  # keep case: proper nouns survive
    end = s[-1] if s and s[-1] in ".!?" else "."
    words = s.rstrip(".!?").split()
    if len(words) > max_words:
        cut = op._cut_point(words, 6, max_words, max_words)
        dropped = {w.lower().strip(",;:") for w in words[cut:]}
        if dropped & _NEG:
            # Keep through the negation + 2 words, cap be damned:
            # a flipped meaning is worse than 2 extra words.
            idx = next(i for i in range(cut, len(words))
                       if words[i].lower().strip(",;:") in _NEG)
            cut = min(len(words), idx + 3)
        words = words[:cut]
    s = " ".join(words).rstrip(",;:") + end
    return s

def detect(heard, handled=(), precached_on_mac=False):
    """One-call detect: classification + fact hit + write plan.
    Garbled turns get a precached recovery plan (1 write); expired
    turns get do-not-send; neither falls into compose."""
    t0 = time.perf_counter()
    cls = op.classify_heard(heard, set(handled))
    action = cls.get("action")
    fact = fact_match(heard.get("text", "")) \
        if action == "reply_now" else None
    nxt = {"reply_now": "answer_fact_one_write" if fact else
           "compose_one_sentence_then_answer",
           "garbled_recover": "speak_recovery_one_write",
           "expired_recover": "do_not_send_stay_polling",
           "skip_local": "daemon_answered_stay_polling",
           "skip": "already_handled_stay_polling",
           "end": "stop_polling"}.get(action, "stay_polling")
    out = {"classification": cls, "fact_answer": fact,
           "detect_ms": round((time.perf_counter() - t0) * 1000, 2),
           "next": nxt}
    if fact:
        out["answer_plan"] = answer_plan(heard["turn_id"], fact,
                                         precached_on_mac)
    elif action == "garbled_recover":
        out["answer_plan"] = answer_plan(
            heard["turn_id"], cls["recovery_text"], precached_on_mac)
    return out

def answer_plan(turn_id, text, precached_on_mac=False):
    short = shorten(text)
    p = op.plan(turn_id, short, single_part=True)
    writes = 1 if (p["all_precached"] and precached_on_mac) \
        else len(p["parts"]) + 1
    return {"short_text": short, "parts": p["parts"],
            "all_precached": p["all_precached"],
            "estimated_mac_writes": writes}

def answer(turn_id, text, out, precached_on_mac=False, renderer=None):
    """Shorten + render. Fact/precache hit = 1 Mac write total."""
    t0 = time.monotonic()
    short = shorten(text) or "Say that again."
    r = op.render(turn_id, short, Path(out), workers=4,
                  precached_on_mac=precached_on_mac,
                  renderer=renderer, log=False, single_part=True)
    r["short_text"] = short
    r["mac_writes"] = len(r["copy_plan"])
    r["fast_total_s"] = round(time.monotonic() - t0, 3)
    op.log_latency({"turn_id": turn_id, "mode": "fast_" + r["mode"],
                    "mac_writes": r["mac_writes"],
                    "render_first_s": r.get("render_first_s"),
                    "fast_total_s": r["fast_total_s"]})
    return r

def prerender_facts():
    """Render fact answers + fast openers into operator_precache
    VM-side (deploy live-load later, not here)."""
    texts = sorted({a for _, a, _ in FACTS} | set(OPENERS_FAST)
                   | set(op.RECOVERY_LINES) | {op.RECOVERY,
                   "Anytime."})
    index = op.load_precache_index()
    missing = [t for t in texts if t not in index]
    rendered = []
    for text in missing:
        slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]
        import hashlib
        digest = hashlib.sha256(text.encode()).hexdigest()[:8]
        entry_id = f"muse-precache-{slug}-{digest}"
        part = {"part_index": 0, "final": True, "text": text,
                "id": entry_id}
        manifest, timing, audio = op._render_part(
            part, op.OPERATOR_PRECACHE, "precache", kind="precache",
            ttl=30 * 86400, precache_index=index, cache_dir=None)
        mp = op.OPERATOR_PRECACHE / f"{entry_id}.precache.json"
        op._atomic_write_json(mp, {**manifest,
                                   "audio_file": Path(audio).name})
        rendered.append({"text": text, "timing": timing,
                         "audio": audio, "manifest": str(mp)})
    return {"already": [t for t in texts if t in index],
            "rendered": rendered,
            "note": "VM-side only. Deploy = live-load audio then "
                    ".precache.json per line, verify ack precached "
                    "and precache_missing=0 before dialling."}

def watch(path, seconds=5.0, poll_s=0.05, baseline=None):
    """Emit new turn_ids from a local heard.json mirror."""
    p, seen, events = Path(path), baseline, []
    end = time.monotonic() + seconds
    last_mtime = None
    while time.monotonic() < end:
        try:
            m = p.stat().st_mtime_ns
        except Exception:
            m = None
        if m != last_mtime:
            try:
                h = json.loads(p.read_text())
            except Exception:
                h = None  # partial write: retry next poll, not lost
            if h is not None:
                last_mtime = m
                key = (h.get("turn_id"), h.get("text"),
                       h.get("needs_brain"))
                if key != seen and h.get("turn_id") != baseline:
                    seen = key
                    events.append({"turn_id": h.get("turn_id"),
                                   "text": h.get("text"),
                                   "needs_brain": h.get("needs_brain")})
        time.sleep(poll_s)
    return events

# ---------------------------------------------------------- latency sim

# Exact 2026-12-28 v3 transcript (test_daemon_v2). Routing is the
# daemon's proven result: local turns never reach the operator;
# brain turns are indexes 2, 9, 10, 11. Brain answers below are the
# one-sentence shapes the parent would compose (simulated compose).
V3_TRANSCRIPT = [
    ("How are you?", "local", None),
    ("I'm pretty good.", "local", None),
    ("One or two.", "brain",
     "One or two what, say it again."),
    ("So now, it would be...", "local", None),
    ("Now.", "local", None),
    ("Now.", "local", None),
    ("Go back later.", "local", None),
    ("Hello?", "local", None),
    ("Yes.", "local", None),
    ("Uh, yeah, what's my friend's name? I forgot.", "brain",
     "Which friend, give me a clue."),
    ("Yeah, what was my PR for the gym today?", "brain",
     "I do not have today's PR logged."),
    ("Yeah, I want you to tell me who is to respond faster, "
     "because this is slow.", "brain",
     "Me, one sentence answers from now."),
    ("No, thank you.", "local", None),
]
_RANDOM_POOL = [
    ("What's my school name?", None),
    ("How old am I?", None),
    ("What are my units?", None),
    ("Why is the sky blue?",
     "Air scatters blue light more than other colours."),
    ("Should I train legs tomorrow?",
     "Yes, if your legs feel recovered."),
    ("What is photosynthesis?",
     "Plants turn sunlight, water and air into food and oxygen."),
    ("Can you remind me at eight?",
     "Yes, I will set that up and confirm in chat."),
    ("How does Wi-Fi work?",
     "Your router sends data as radio waves to your phone."),
    ("What's my friend's name?", "Which friend, give me a clue."),
    ("What was my gym PR?", "I do not have that PR logged."),
    ("uh", None), ("[Music]", None), ("thanks for watching", None),
    ("Thank you.", "Anytime."),
    ("Explain gravity simply.",
     "Gravity pulls things toward each other, strongest near Earth."),
    ("When does my course start?", None),
]

def latency_sim(seed=28, random_turns=40, stt_s=1.0, opener_s=1.2,
                poll_s=1.5, compose_s=2.5, render_s=0.9,
                copy_write_s=0.35, precached_on_mac=True):
    """Offline latency model. MEASURED here: detect time, fact/
    garble routing, part count, Mac-write count, one-sentence
    shape. ASSUMED (parameters, not live evidence): endpoint+STT,
    parent poll gap, parent compose, cold TTS render, per-write
    device copy. First word on brain turns is the daemon precached
    opener; answer_ready is when the real answer can start."""
    import random as _random
    rng = _random.Random(seed)
    turns = [(t, route, ans, "v3") for t, route, ans in V3_TRANSCRIPT]
    for _ in range(random_turns):
        q, ans = rng.choice(_RANDOM_POOL)
        turns.append((q, "brain", ans, "random"))
    rows = []
    for i, (text, route, composed, src) in enumerate(turns):
        heard = {"turn_id": f"sim-{i}", "text": text,
                 "needs_brain": route == "brain",
                 "ts": time.time(), "deadline_ts": time.time() + 25}
        d = detect(heard, precached_on_mac=precached_on_mac)
        cls = d["classification"]["action"]
        if route == "local":
            rows.append({"src": src, "text": text, "route": "local",
                         "writes": 0, "first_word_s": round(stt_s, 2),
                         "answer_ready_s": round(stt_s, 2),
                         "answer": None})
            continue
        if cls == "garbled_recover":
            kind, answer = "garbled", d["classification"]["recovery_text"]
            compose = 0.0
        elif d["fact_answer"]:
            kind, answer, compose = "fact", d["fact_answer"], 0.0
        else:
            kind, answer, compose = "novel", composed, compose_s
        plan_ = answer_plan(f"sim-{i}", answer, precached_on_mac)
        writes = plan_["estimated_mac_writes"]
        # Seeded jitter around the assumed stage means, so p50/p95
        # show spread instead of one constant repeated.
        render = 0.0 if writes == 1 else render_s * rng.uniform(0.6, 1.4)
        ready = (stt_s * rng.uniform(0.7, 1.3)
                 + poll_s * rng.uniform(0.2, 1.8)
                 + d["detect_ms"] / 1000
                 + compose * rng.uniform(0.5, 1.5)
                 + render + writes * copy_write_s * rng.uniform(0.5, 1.5))
        rows.append({"src": src, "text": text, "route": kind,
                     "writes": writes,
                     "first_word_s": round(min(opener_s, ready), 2),
                     "answer_ready_s": round(ready, 2),
                     "answer": plan_["short_text"],
                     "one_sentence": len(op._sentences(
                         plan_["short_text"])) == 1})
    def stats(key, subset):
        vals = sorted(r[key] for r in subset)
        return {"p50": op._pct(vals, 0.5), "p95": op._pct(vals, 0.95),
                "max": vals[-1]} if vals else None
    brain = [r for r in rows if r["route"] != "local"]
    return {"assumptions": {"stt_s": stt_s, "opener_s": opener_s,
                            "poll_s": poll_s, "compose_s": compose_s,
                            "render_s": render_s,
                            "copy_write_s": copy_write_s,
                            "precached_on_mac": precached_on_mac},
            "turns": len(rows),
            "routes": {k: sum(1 for r in rows if r["route"] == k)
                       for k in ("local", "fact", "novel", "garbled")},
            "brain_first_word_s": stats("first_word_s", brain),
            "brain_answer_ready_s": stats("answer_ready_s", brain),
            "novel_answer_ready_s": stats(
                "answer_ready_s",
                [r for r in rows if r["route"] == "novel"]),
            "fact_answer_ready_s": stats(
                "answer_ready_s",
                [r for r in rows if r["route"] == "fact"]),
            "max_writes": max(r["writes"] for r in rows),
            "all_answers_one_sentence": all(
                r.get("one_sentence", True) for r in rows),
            "v3_rows": [r for r in rows if r["src"] == "v3"],
            "jitter": "seeded uniform multipliers (mean 1x): stt "
                      "0.7-1.3x, poll 0.2-1.8x, compose 0.5-1.5x, "
                      "render 0.6-1.4x, copy 0.5-1.5x",
            "note": "Model, not live evidence. Poll+compose are the "
                    "unbounded parent stages; opener caps perceived "
                    "silence, it does not speed the answer itself."}


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("detect"); s.add_argument("--json", required=True)
    s = sub.add_parser("answer")
    s.add_argument("--turn-id", required=True)
    s.add_argument("--text", required=True)
    s.add_argument("--out", default="/tmp/twin-fast-reply")
    s.add_argument("--not-precached-on-mac", action="store_true")
    s = sub.add_parser("shorten"); s.add_argument("--text", required=True)
    s = sub.add_parser("facts")
    s.add_argument("--prerender", action="store_true")
    s = sub.add_parser("sim")
    s.add_argument("--seed", type=int, default=28)
    s.add_argument("--random-turns", type=int, default=40)
    s.add_argument("--compose-s", type=float, default=2.5)
    s.add_argument("--poll-s", type=float, default=1.5)
    s = sub.add_parser("watch")
    s.add_argument("--path", required=True)
    s.add_argument("--seconds", type=float, default=5.0)
    a = ap.parse_args()
    if a.cmd == "detect":
        print(json.dumps(detect(json.loads(a.json)), indent=2))
    elif a.cmd == "answer":
        print(json.dumps(answer(a.turn_id, a.text, a.out,
                                not a.not_precached_on_mac), indent=2))
    elif a.cmd == "shorten":
        print(json.dumps({"short": shorten(a.text)}))
    elif a.cmd == "facts":
        print(json.dumps(prerender_facts() if a.prerender else
                         {"facts": FACTS}, indent=2))
    elif a.cmd == "sim":
        print(json.dumps(latency_sim(
            seed=a.seed, random_turns=a.random_turns,
            compose_s=a.compose_s, poll_s=a.poll_s), indent=2))
    elif a.cmd == "watch":
        print(json.dumps(watch(a.path, a.seconds), indent=2))

if __name__ == "__main__":
    main()
