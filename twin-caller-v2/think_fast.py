#!/usr/bin/env python3
"""Thinking-route shortcuts for twin caller (offline, VM side).

Honest scope: code cannot speed the parent model's thinking itself.
It removes thinking where thinking is not needed:
  precomputed  likely questions with safe, dated answers -> 0 compose
  templates    compose = fill one slot, not write from zero
  fact bank    via fast_operator.detect (already 1-write answers)
  poll plan    tight back-to-back heard.json reads, no gaps
  opener       daemon precached "Got it, friend." at ~1.2s caps
               perceived silence while the real answer routes
  render       one sentence, parallel/cache via fast_operator.answer
               (novel = 2 Mac writes, precache hit = 1)
Anything not precomputed/fact still needs parent compose; the plan
says so and gives the template + word cap instead of pretending.
"""
import argparse, json, re, time
import fast_operator as f
import call_operator as op

# One-slot templates: parent picks shape, fills {slot} only.
TEMPLATES = {
    "yes": "Yes, {slot}.",
    "no": "No, {slot}.",
    "status": "Got it, {slot}.",
    "explain": "{slot}.",
    "defer": "I do not know yet, I will check in chat.",
    "clarify": "Which one, give me a clue.",
    "remind": "Yes, I will set that up and confirm in chat.",
    "check_chat": "I will check that in chat, one minute.",
}
MAX_WORDS = 14

# Precomputed likely answers. General knowledge (timeless) + a few
# dated personal clarifications. Expiry = Example City epoch or None.
# Explicit patterns only, same false-hit discipline as FACTS:
# opinion/action/personal-unknown questions must NOT match.
PRECOMPUTED = [
    (r"why is the sky blue",
     "Air scatters blue light more than other colours.", None),
    (r"what is photosynthesis|how do plants make food",
     "Plants turn sunlight, water and air into food and oxygen.", None),
    (r"explain gravity|what is gravity",
     "Gravity pulls things toward each other, strongest near Earth.", None),
    (r"how does wi-?fi work",
     "Your router sends data as radio waves to your phone.", None),
    (r"what(?:'s| is) my friend(?:'s)? name",
     "Which friend, give me a clue.", None),
    # remind never zero-composes a promise: brain schedules first.

    (r"can you hear me", "Yes, I can hear you.", None),
    (r"^are you (?:there|awake|online|working)[?.! ]*$",
     "Yes, I am here.", None),
    (r"what time is it|what(?:'s| is) the time",
     None, None),  # dynamic: daemon local clock, never canned
]
# Patterns that look precomputable but must go to brain (guard list
# documented for tests): opinion, action, unknown personal state.
BRAIN_ONLY_EXAMPLES = [
    "should I train legs tomorrow?", "call my mum please",
    "what was my workout PR today?", "how old is my brother?",
    "should I change my uni course?", "am I in Example City?",
]

def precomputed_match(text, now=None):
    t = " ".join((text or "").lower().replace("\u2019", "'").split())
    if len(t.split()) > 10 or re.search(
            r"\b(should|better|tomorrow|don't|do not|not|his|her|"
            r"brother|friend's|remind|call|send|add)\b", t):
        # friend-name clarify is the one allowed friend pattern
        if "friend" not in t:
            return None
    now = time.time() if now is None else now
    for pat, ans, valid_until in PRECOMPUTED:
        if ans is None:
            continue
        if valid_until is not None and now > valid_until:
            continue
        if re.search(pat, t):
            return ans
    return None

def fill_template(shape, slot=""):
    tpl = TEMPLATES.get(shape, TEMPLATES["explain"])
    slot = " ".join((slot or "").strip().rstrip(".").split())
    out = tpl.format(slot=slot) if "{slot}" in tpl else tpl
    return f.shorten(out, MAX_WORDS)

_INTENT = [
    (r"^(should|can|could|do|does|is|are|will) i\b", "explain"),
    (r"^remind me\b", "remind"),
    (r"^(why|how|what|explain)\b", "explain"),
    (r"^(when|where|who|which)\b", "explain"),
]
def template_for(text):
    t = " ".join((text or "").lower().split())
    for pat, shape in _INTENT:
        if re.search(pat, t):
            return shape
    return "status"

POLL_PLAN = {
    "loop": "back-to-back heard.json reads, no sleep, no other "
            "tool, no chat text between polls",
    "on_local": "mark handled, poll again immediately, no compose",
    "on_brain": "think_plan first (0 compose if fact/precomputed), "
                "else fill template slot, one sentence <=14 words",
    "on_answer": "fast_operator.answer, copy audio then manifest, "
                 "resume polling immediately, never wait for ack",
    "opener_s": 1.0,
    "never": "end turn mid-call; multi-sentence compose; "
             "status polling inside turn loop",
}

def think_plan(heard, handled=(), precached_on_mac=False):
    """Full zero/low-compose plan for one heard turn."""
    t0 = time.perf_counter()
    d = f.detect(heard, handled, precached_on_mac)
    action = d["classification"].get("action")
    text = heard.get("text", "")
    pre = precomputed_match(text) if action == "reply_now" \
        and not d["fact_answer"] else None
    if d["fact_answer"]:
        route, compose = "fact_zero_compose", 0.0
        answer = d["fact_answer"]
    elif pre:
        route, compose, answer = "precomputed_zero_compose", 0.0, pre
    elif action == "garbled_recover":
        route, compose = "recovery_zero_compose", 0.0
        answer = d["classification"]["recovery_text"]
    elif action == "reply_now":
        route, compose, answer = "template_fill", None, None
    else:
        route, compose, answer = action or "stay_polling", 0.0, None
    plan = None
    if answer:
        plan = f.answer_plan(heard["turn_id"], answer, precached_on_mac)
    return {
        "route": route,
        "answer": answer,
        "answer_plan": plan,
        "template": template_for(text) if route == "template_fill"
                    else None,
        "template_text": TEMPLATES.get(template_for(text))
                         if route == "template_fill" else None,
        "max_words": MAX_WORDS,
        "compose_assumed_s": compose,
        "poll_plan": POLL_PLAN,
        "detect": d,
        "plan_ms": round((time.perf_counter() - t0) * 1000, 2),
        "honest": "Zero-compose only for fact/precomputed/recovery. "
                  "Template fill still needs parent slot thinking; "
                  "code cannot speed model thinking itself.",
    }

def latency_budget(poll_old=1.5, poll_tight=0.4, compose_old=2.5,
                   compose_template=1.0, render=0.9, copy_write=0.35,
                   stt=1.0):
    """Modelled budget, assumptions explicit. Zero-compose removes
    compose entirely; template fill only shrinks it (assumed)."""
    def total(poll, compose, writes):
        return round(stt + poll + compose
                     + (0 if writes == 1 else render)
                     + writes * copy_write, 2)
    return {
        "assumptions_s": {"stt_endpoint": stt, "poll_old": poll_old,
                          "poll_tight": poll_tight,
                          "compose_old": compose_old,
                          "compose_template_assumed": compose_template,
                          "render_cold": render,
                          "copy_per_write": copy_write},
        "old_novel_answer_ready_s": total(poll_old, compose_old, 2),
        "template_novel_answer_ready_s":
            total(poll_tight, compose_template, 2),
        "zero_compose_fact_ready_s": total(poll_tight, 0.0, 1),
        "first_word_opener_s": 1.2,
        "note": "Model, not live evidence. Compose/poll are parent "
                "stages; tight polling + zero-compose routes are "
                "the only levers code/protocol can pull.",
    }

def bench(n=2000):
    heard = {"turn_id": "b", "text": "why is the sky blue?",
             "needs_brain": True, "ts": time.time(),
             "deadline_ts": time.time() + 25}
    t0 = time.perf_counter()
    for _ in range(n):
        think_plan(heard)
    ms = (time.perf_counter() - t0) * 1000 / n
    return {"think_plan_ms_per_call": round(ms, 3), "calls": n}

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("plan"); s.add_argument("--json", required=True)
    s = sub.add_parser("fill")
    s.add_argument("--shape", required=True)
    s.add_argument("--slot", default="")
    sub.add_parser("budget"); sub.add_parser("bench")
    sub.add_parser("templates")
    a = ap.parse_args()
    if a.cmd == "plan":
        print(json.dumps(think_plan(json.loads(a.json)), indent=2))
    elif a.cmd == "fill":
        print(json.dumps({"text": fill_template(a.shape, a.slot)}))
    elif a.cmd == "budget":
        print(json.dumps(latency_budget(), indent=2))
    elif a.cmd == "bench":
        print(json.dumps(bench(), indent=2))
    elif a.cmd == "templates":
        print(json.dumps(TEMPLATES, indent=2))

if __name__ == "__main__":
    main()
