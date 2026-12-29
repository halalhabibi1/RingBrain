#!/usr/bin/env python3
"""Natural local script library for twin caller (offline).

Principle (User, 2026-12-28): "obv i dont want to be scriptd full
... the script makes it faster but i want to answer normally, if i
can ask any kind of question outside the script you can answer even
if it takes a little bit longer." Script is the FAST LANE only for
obvious/common turns. ANY question outside the script goes to the
brain and is answered normally, even if slower. Never force a
scripted answer, never repeat a script question, never anything-
else loop. Exact known facts (name/age) may stay fast; novel
wording of the same topic still goes to the brain. Script handles only
obvious turns (greeting, wellbeing, ack, bye, recovery, known facts,
structured captures like gym sets / reminder / wake / rest timer).
Anything novel, opinion, action-on-others, unknown personal state or
dynamic detail -> needs_brain=True and the parent assistant answers.
Variants rotate and never repeat back-to-back; there is no
anything-else / resume loop anywhere; ambiguous -> brain clarifies.
Greeting is spaced turn-by-turn by the daemon flow: greeting, wait,
how-are-you, wait, natural wellbeing reply, then busy/updates ask;
updates are delivered once, only after an obvious yes/now.

Spoken lines are short sentence parts for Muse-voice precache.
Dynamic captures (times, sets) return an intent dict for the parent
to log/schedule plus a generic precached confirm; exact detail goes
to chat, never invented spoken numbers the precache cannot say
exactly. Voice is acknowledgement only: no payment / password /
delete / message authorisation ever comes from a script match.

Configurable for other users (free GitHub version): set env vars
before the daemon starts, then re-render the precache (the parts are
derived from the config, so a new name needs new audio):
  TWIN_USER_NAME        first name      (default "User")
  TWIN_USER_FULL_NAME   full name       (default "User Example")
  TWIN_NICKNAME         friendly name   (default "User")
  TWIN_ASSISTANT_NAME   assistant name  (default "RingBrain")
  TWIN_CITY             home city       (default "Example City")
  TWIN_PERSONAL_FACTS   1/0 dated personal facts (age/workout/
                        certificates). Default: on only for the
                        default User profile, off for anyone else,
                        so another user never hears the owner's facts.
No secrets and no private facts live in this file; the dated facts
below are the owner's own spoken answers and expire.
"""
import os, re, time

def _cfg(name, default):
    v = (os.environ.get(name) or "").strip()
    return v[:40] if v else default

USER_NAME = _cfg("TWIN_USER_NAME", "User")
USER_FULL_NAME = _cfg("TWIN_USER_FULL_NAME", "User Example")
NICKNAME = _cfg("TWIN_NICKNAME", "User")
ASSISTANT_NAME = _cfg("TWIN_ASSISTANT_NAME", "RingBrain")
CITY = _cfg("TWIN_CITY", "Example City")
_pf = (os.environ.get("TWIN_PERSONAL_FACTS") or "").strip().lower()
PERSONAL_FACTS = (_pf in ("1", "yes", "true", "on") if _pf
                  else USER_NAME == "User")
CONFIG = {"user_name": USER_NAME, "user_full_name": USER_FULL_NAME,
          "nickname": NICKNAME, "assistant_name": ASSISTANT_NAME,
          "city": CITY, "personal_facts": PERSONAL_FACTS}

# --- Variant pools (rotate, never same twice in a row) ---
# {name} {assistant} are filled from CONFIG. First entry of
# busy_ask / wellbeing_good / bye / how_are_you is the proven live
# line, so first-call behaviour is unchanged; variety comes after.
# Most parts already exist in the rendered 228-part precache; the
# report lists the genuinely new parts needing a Muse-voice render.
_POOL_TEMPLATES = {
 "greeting": ["Hello {name}.", "Yo, {assistant} here.", "Hey {name}, {assistant} here.", "Yo.", "Hello, it's {assistant}.", "Yo {name}, {assistant} here.", "Hey, it's {assistant}.", "What's good, {name}?", "Yo, what's good?", "Welcome, {name}.", "{assistant} here, what's good?", "Hey hey, {assistant} here."],
 "greeting_morning": ["Good morning.",
   "Morning, it's {assistant}.", "Hello {name}."],
 "greeting_afternoon": ["Good afternoon.",
   "Yo, {assistant} here.", "Hello {name}."],
 "greeting_evening": ["Good evening.",
   "Evening, it's {assistant}.", "Hey {name}, {assistant} here."],
 "greeting_night": ["Hey, still up?",
   "Hope I'm not waking you.", "Hello {name}."],
 "how_are_you": ["How are you?", "How are you doing?", "How is everything?", "How's your day going?", "How are you feeling?", "How is everything with you?", "You good?", "How you been?", "Everything good?", "How's it going?"],
 "wellbeing_good": ["Good, good. Love to hear it.",
   "Alhamdulillah, good to hear.", "Nice. Glad you're good.",
   "Good. Love that for you."],
 "wellbeing_okay": ["Fair enough.", "One of those days, hey.",
   "Got you."],
 "wellbeing_tired": ["Ah, tired. I will keep this short.",
   "Take it easy. I will keep this quick then.",
   "Get some rest after this."],
 "wellbeing_stressed": ["I hear you. One thing at a time.",
   "No stress. I will keep this quick then.",
   "Sorry to hear that. Hope it gets easier."],
 "wellbeing_rough": ["Sorry to hear that. Hope it gets easier.",
   "Ah, rough. Take it easy.",
   "Got you. I will keep this quick then."],
 "wellbeing_busy": ["Got you. I will be quick.",
   "No worries. Talk later?"],
 "wellbeing_gym": ["Nice work. Proud of you.",
   "Good work. Consistent wins."],
 "busy_ask": ["Are you busy? I have some updates. Want me to tell you what's going on?", "Are you busy? Want the updates now?", "Quick one, are you busy? I have updates for you. Want to hear them now?", "Are you free for a minute? I have some updates to run through.", "Are you able to talk for a minute? I have some updates.", "You busy right now? I got updates.", "Got a minute? I have updates for you.", "Free to talk? Quick updates from me.", "You good to talk? I got some updates.", "Quick check, are you busy? Updates ready."],
 "busy_ask_soft": ["Nothing heavy. Want them now, or should I call back later?",
   "No stress. Want the updates now, or later?"],
 "updates_intro": ["Okay, here we go.", "Got it. First update.", "Okay, quick updates.", "Alright, listen.", "Yeah, here it is.", "Okay, first one.", "Right, updates time.", "Bet, here we go."],
 "updates_next": ["Got it. Next one.", "Okay. Next update.", "Good. One more.", "Yeah, next.", "Alright, another one.", "Mm, next update.", "Okay, keep going.", "Right, next one."],
 "updates_done": ["That's everything from me.", "That's all the updates.", "That's it from me.", "All done, that's everything.", "Yeah, that's the lot.", "Updates done."],
 "callback_ask": ["No worries. When should I call you back?",
   "All good. When do you want me to call again?",
   "Okay. What time should I call you back?",
   "No worries. When should I call you back with the updates?"],
 "callback_confirm": ["Perfect. I will set that up and confirm in chat.",
   "Got it. I will confirm in chat."],
 "ack": ["Got it.", "Okay.", "Got you.", "All good.", "Perfect.", "Yeah.", "Bet.", "Say less.", "Right.", "Mm, got it.", "Alright.", "Heard you."],
 "thanks_reply": ["Anytime.", "Of course.", "No worries.", "All good.", "Yeah, anytime.", "Got you always."],
 "bye": ["Bye. Talk soon.", "Perfect. Talk soon.", "Alright, talk soon.", "Take care. Talk soon.", "Good. I'll let you go. Talk soon.", "Bet, bye.", "Yeah, bye. Talk soon.", "Alright, bye.", "Okay, bye.", "Say less, bye.", "Got you, bye.", "Mm, bye. Talk soon."],
 "opener": ["Got it.", "Okay.", "Yeah.", "Alright.", "Mm.", "Right.", "Bet.", "Got you."],
 "filler": ["Mm, one sec.", "Yeah, one sec.", "Alright, one sec.", "Okay, one sec.", "Hmm, one sec.", "One sec.", "Hold on, one sec.", "Wait, one sec.", "Mm hmm, one sec.", "Yeah yeah, one sec.", "Let me think, one sec.", "Give me a sec."],
 "here": ["Yes. I can hear you.", "I am here."],
 "recovery": ["Say that again.",
   "I missed that one. Say it again.",
   "Sorry, say that one more time."],
 "unheard": ["I did not hear anything.",
   "Still here. Whenever you're ready."],
 "gym_ack": ["Logged. Consistent.",
   "Got it. Next set when ready.", "Nice work. Logged."],
 "gym_rest": ["Rest started. I will remind you.",
   "Okay, rest. I will remind you."],
 "gym_done": ["Workout logged. Well done.",
   "Done. Consistent wins.", "Nice work. Proud of you."],
 "reminder_confirm": ["Got it. I will set that reminder and confirm in chat.",
   "Okay, reminder noted. Confirming in chat."],
 "wake_confirm": ["Got it. I will wake you then. Confirming in chat.",
   "Okay, wake call noted. Phone alarm as backup."],
 # "Wake up, friend." is rejected by Muse TTS and never clears on
 # retry (2026-12-28); never put it back in a spoken pool.
 "wake_call": ["Good morning. Say stop when you're up, or snooze.",
   "Morning, it's {assistant}. Say stop when you're up, or snooze."],
 "wake_up_done": ["Good, you're up. Talk soon.",
   "Nice, you're up. Talk soon."],
 "snooze": ["Okay, five more minutes.", "Got it, five more minutes."],
 "prayer": ["Prayer time soon.", "Salah soon. I will confirm in chat."],
 "deadline": ["Deadline coming up. Details in chat.",
   "Quick heads up. Check chat for the deadline."],
 "message_alert": ["You have a message that needs a reply. Details in chat.",
   "Message waiting. It needs a reply. Details in chat."],
 "project_done": ["Project done. Details in chat.",
   "Finished. Project is done. Details in chat."],
 "clarify_time": ["I need a time. In thirty minutes, or tonight at eight?",
   "Say it like eight pm, or in thirty minutes."],
 "quiet_hours": ["That time is in quiet hours.",
   "Seven in the morning, or updates in chat?"],
 "task_done": ["Done, task set. I will report in chat.", "Done. I will report in chat.", "Set. Confirming in chat.", "Bet, task set. Report in chat.", "Got it, doing it. Report in chat.", "Say less, task set."],
 "task_check": ["I will check that and report in chat.", "Checking now. Report in chat.", "Mm, checking. Report in chat.", "Yeah, I will check and report in chat."],
 "task_cancel": ["Cancelled. Nothing scheduled.", "Cancelled. Nothing set.", "Bet, cancelled.", "Scratched. Nothing scheduled."],
 "task_approval": ["Needs your approval in chat first.", "That one needs your yes in chat.", "Approval first, then I send it."],
 "motivation": ["Consistent beats perfect. Lock in.", "One thing at a time. You got this.", "Proud of you. Keep going.", "Small steps daily. That is the whole game.", "You do not chase PRs, you chase consistent.", "Lock in now, prove it later."],
 "proud": ["Proud of you. Keep going.", "That is real progress.", "Yeah, you earned that one."],
 "clarify": ["Which one do you mean?", "Give me one more detail.", "Say that part again, slower."],
 "wait_more": ["Still on it, one sec.", "Almost there, one sec.", "Working on it, hold on."],
 "speed_ack": ["Faster now, yeah?", "Script fast lane, brain for the rest.", "That one was local. Instant."],
 "joke": ["Why did the phone go to the gym? To improve its reception.", "I would tell a UDP joke, but you might not get it."],
 "chat_fallback": ["No worries. I'll put the updates in chat instead. Talk soon.",
   "All good. Updates go in chat. Talk soon."],
}
def _fill(line):
    return line.format(name=USER_NAME, nick=NICKNAME,
                       assistant=ASSISTANT_NAME)
VARIANTS = {k: [_fill(l) for l in v] for k, v in _POOL_TEMPLATES.items()}

# Facts: whole-utterance only, derived from CONFIG (no hard-coded
# personal facts for other users).
FACTS = {
 "what is my name": f"Your name is {USER_FULL_NAME}.",
 "who am i": f"Your name is {USER_FULL_NAME}.",
 "what is your name": f"I am {ASSISTANT_NAME}.",
 "who are you": f"I am {ASSISTANT_NAME}.",
 "where do i live": f"You live in {CITY}.",
 "can you hear me": f"Yes. I can hear you.",
 "are you there": f"Yes. I can hear you.",
 "how are you": f"I am good. How are you?",
 "assalam alaikum": f"Wa alaikum assalam.",
 "salam": f"Wa alaikum assalam.",
}
DATED_FACTS = {  # (reply, valid_until_epoch Example City approx 2027-01-01)
 "how old am i": ("Your age is not configured.", 1798761600),
 "what workout do i do": ("Workout A only. We do not chase PRs, we chase consistent.", 1798761600),
 "when are certificates": ("In December, certificates were at twelve. Monday, Wednesday and Friday.", 1798761600),
} if PERSONAL_FACTS else {}
# Never canned: opinion / action / unknown personal / dynamic.
BRAIN_ONLY = re.compile(
 r"^(should|can you call|call my|message|text|send|delete|pay|buy)\b|"
 r"pr today|my brother|change my|am i in|what was my|opinion|"
 r"think about|tell me about|what do you think",
 re.I)

_FILLER = {ASSISTANT_NAME.lower(), NICKNAME.lower(), "friend", "twin", "king", "vamp", "please", "um",
           "uh", "hey", "yo", "okay", "ok", "so", "like"}
def norm(text):
    t = re.sub(r"[^a-z0-9' ]", " ", (text or "").lower().replace("\u2019", "'"))
    t = t.replace("what's", "what is").replace("i'm", "i am").replace("don't", "do not")
    w = t.split()
    while w and w[0] in _FILLER: w.pop(0)
    while w and w[-1] in _FILLER: w.pop()
    return " ".join(w)

class ScriptSession:
    """Per-call rotation state: no variant repeats back-to-back,
    updates delivered at most once, no resume/anything-else loop."""
    def __init__(self):
        self.last = {}; self.idx = {}; self.updates_delivered = False
        self.gym_sets = []
    def pick(self, pool):
        lines = VARIANTS[pool]; i = self.idx.get(pool, 0) % len(lines)
        if lines[i] == self.last.get(pool) and len(lines) > 1:
            i = (i + 1) % len(lines)
        self.idx[pool] = i + 1; self.last[pool] = lines[i]
        return lines[i]

def greeting_pool(hour=None, category=None):
    """Time-aware greeting pool name. Wake calls get wake_call;
    late-night necessary calls acknowledge the hour instead of a
    cheerful hello. Default/unknown hour -> plain greeting."""
    if category == "wake":
        return "wake_call"
    if hour is None:
        return "greeting"
    h = int(hour) % 24
    if 5 <= h < 12: return "greeting_morning"
    if 12 <= h < 17: return "greeting_afternoon"
    if 17 <= h < 22: return "greeting_evening"
    return "greeting_night"

def greeting_for(session=None, hour=None, category=None):
    s = session or ScriptSession()
    return s.pick(greeting_pool(hour, category))

# Wellbeing classification: short utterances only, word boundaries.
# Order matters: tired/stressed/busy/gym beat generic good/rough so
# "good but tired" gets the tired reply, not a cheerful steer-back.
_WELLBEING = (
 ("wellbeing_gym", r"\b(finished|done with|just did).{0,20}\b(gym|workout|training)\b|\bgym done\b"),
 ("wellbeing_tired", r"\b(tired|exhausted|sleepy|no sleep|wrecked)\b"),
 ("wellbeing_stressed", r"\b(stressed|stress|anxious|overwhelmed|pressure)\b"),
 ("wellbeing_busy", r"\b(busy|in a rush|driving|with people|at work|in class)\b"),
 ("wellbeing_rough", r"\b(sick|ill|sad|rough|bad|not good|terrible|awful|down)\b"),
 ("wellbeing_good", r"\b(good|great|fine|alhamdulillah|all good|not bad|pretty good|amazing|happy)\b"),
 ("wellbeing_okay", r"\b(okay|ok|alright|meh|so so|normal|same)\b"),
)
_WELLBEING_TOKENS = {
 "i","am","feel","feeling","pretty","really","so","very","just",
 "bit","little","today","thanks","thank","you","alhamdulillah",
 "but","and","not","no","all","same","normal","meh","okay","ok",
 "alright","good","great","fine","amazing","happy","tired",
 "exhausted","sleepy","wrecked","stressed","stress","anxious",
 "overwhelmed","pressure","sick","ill","sad","rough","bad",
 "terrible","awful","down","busy","rush","driving","work","class",
 "gym","workout","training","finished","done","at","in","a","the",
 "with","people","sleep","up"}
def classify_wellbeing(text):
    """Pool name for a PURE short wellbeing answer, else None.

    Script is the fast lane only (User 2026-12-28): anything with
    substance outside the mood itself -- "good at maths", "tired
    because I slept late", "stressed about uni", any question --
    is outside-script conversation for the brain, even if slower.
    Every token must be wellbeing vocabulary; one outside word
    sends the whole utterance to the brain."""
    if "?" in (text or ""):
        return None
    t = re.sub(r"[^a-z0-9' ]", " ", (text or "").lower())
    t = t.replace("i'm", "i am")
    w = [x for x in t.split()
         if x not in (NICKNAME.lower(), ASSISTANT_NAME.lower())]
    if not w or len(w) > 7:
        return None
    if w[0] in ("what","why","how","when","who","where","can",
                "could","do","does","is","are","should","will"):
        return None
    if any(x not in _WELLBEING_TOKENS for x in w):
        return None
    t = " ".join(w)
    # Negation scope first: mood-word scan alone read "not bad" as
    # rough and "not great" as good (cycle2 audit).
    if re.search(r"\bnot bad\b", t):
        return "wellbeing_okay"
    if re.search(r"\bnot (really )?(good|great|fine|happy|amazing)\b", t):
        return "wellbeing_rough"
    if re.search(r"\bnot (okay|ok|alright)\b", t):
        return "wellbeing_rough"
    if re.search(r"\bnot (tired|stressed|sad|down|sick|exhausted)\b", t):
        return "wellbeing_okay"
    if re.search(r"\b(finished|done).{0,20}\b(gym|workout|training)\b"
                 r"|\bgym done\b", t):
        return "wellbeing_gym"
    for pool, pat in _WELLBEING[1:]:
        if pool == "wellbeing_busy" and re.search(
                r"\bat (the )?gym\b", t):
            return "wellbeing_busy"  # at gym != gym done
        if re.search(pat, t):
            return pool
    return None

_NUM = {"one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"seven":7,
 "eight":8,"nine":9,"ten":10,"eleven":11,"twelve":12,"fifteen":15,
 "twenty":20,"thirty":30,"forty":40,"forty five":45,"sixty":60,"ninety":90}
def _num(s):
    s = (s or "").strip()
    return int(s) if s.isdigit() else _NUM.get(s)

_EXERCISES = ("press","pulldown","row","curl","extension","crunch",
              "pushdown","squat","deadlift","raise","fly","dip")
def is_end_phrase(text):
    """Hang up / bye / both, any order, polite wrappers. Short only:
    a sentence mentioning bye/hang up is conversation, not a trigger."""
    t=norm(text); w=t.split()
    if t in ("stop","good night","talk soon","see you","see you later"): return True
    core=[x for x in w if x not in ("please","now","then","okay","ok","alright","yeah","thanks","thank","you")]
    return " ".join(core) in ("bye","goodbye","bye bye","hang up","hangup","bye hang up","hang up bye","goodbye hang up","hang up goodbye","close the call","end the call","end call")

def match(text, session=None, now=None):
    """Return dict(reply, action, intent, needs_brain) or brain dict.
    Obvious only; default is brain (normal convo)."""
    s = session or ScriptSession(); t = norm(text)
    now = time.time() if now is None else now
    brain = {"reply": None, "action": None, "intent": None, "needs_brain": True}
    raw_words = re.sub(r"[^a-z ]", " ", (text or "").lower()).split()
    if not t and raw_words and set(raw_words) <= {
            "hey", "hi", "hello", "yo", ASSISTANT_NAME.lower()}:
        return {"reply": s.pick("greeting"), "action": "greeting",
                "intent": None, "needs_brain": False}
    if not t and raw_words == [NICKNAME.lower()]:
        return {"reply": s.pick("here"), "action": "here",
                "intent": None, "needs_brain": False}
    if not t or re.fullmatch(r"[\[(][^\])]{1,40}[\])]", (text or "").strip()):
        return {"reply": s.pick("recovery"), "action": "recovery",
                "intent": None, "needs_brain": False}
    if BRAIN_ONLY.search(t):
        return brain
    # Structured captures first (intent for parent, generic confirm).
    m = re.match(r"(?:log|done|finished)?\s*(.+?)\s+"
                 r"(?:(\d+)\s*(?:kg|kilos?|kgs)\s+)?"
                 r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s*"
                 r"(?:reps?|times)?\s*(?:x|by|for)?\s*"
                 r"(\d+|one|two|three|four|five)?\s*(?:sets?)?$", t)
    if m and any(k in t for k in _EXERCISES):
        intent = {"kind": "gym_log", "exercise": m.group(1).strip(),
                  "weight_kg": int(m.group(2)) if m.group(2) else None,
                  "reps": _num(m.group(3)),
                  "sets": _num(m.group(4)) if m.group(4) else None}
        s.gym_sets.append(intent)
        return {"reply": s.pick("gym_ack"), "action": "gym_log",
                "intent": intent, "needs_brain": False}
    m = re.search(r"rest (?:for )?(\d+|one|two|three|five|ten|fifteen|"
                  r"twenty|thirty|forty five|sixty|ninety) (minute|second)s?", t)
    if m:
        secs = _num(m.group(1)) * (60 if m.group(2) == "minute" else 1)
        return {"reply": s.pick("gym_rest"), "action": "rest_timer",
                "intent": {"kind": "rest", "seconds": secs},
                "needs_brain": False}
    if t in ("workout done", "finished workout", "gym done",
             "i am done at the gym", "just finished gym",
             "finished gym", "done at the gym"):
        return {"reply": s.pick("gym_done"), "action": "gym_done",
                "intent": {"kind": "gym_done", "sets": list(s.gym_sets)},
                "needs_brain": False}
    m = re.match(r"remind me (.+)", t)
    if m and re.match(r"(why|what|how|who|where|when)\b", m.group(1)):
        return brain  # "remind me why..." is a question, not a capture
    if m and re.search(r"fajr|salah|pray", m.group(1)):
        return brain  # specific prayer time: parent, never canned
    if m:
        return {"reply": s.pick("reminder_confirm"), "action": "reminder",
                "intent": {"kind": "reminder", "raw": m.group(1)},
                "needs_brain": False}
    m = re.match(r"wake me (?:up )?(?:at )?(.+)", t)
    if m and not re.search(
            r"\b(at|tomorrow|morning|tonight|\d|one|two|three|four|"
            r"five|six|seven|eight|nine|ten|eleven|twelve)\b",
            m.group(1)):
        return brain  # no time ("when I am rich") -> normal convo
    if m:
        return {"reply": s.pick("wake_confirm"), "action": "wake_set",
                "intent": {"kind": "wake", "raw": m.group(1)},
                "needs_brain": False}
    if t in ("snooze", "five more minutes", "5 more minutes"):
        return {"reply": s.pick("snooze"), "action": "snooze",
                "intent": {"kind": "snooze", "minutes": 5},
                "needs_brain": False}
    if t in ("i am up", "im up", "awake", "stop"):
        return {"reply": s.pick("wake_up_done"), "action": "wake_stop",
                "intent": None, "needs_brain": False}
    if re.match(r"when is (fajr|dhuhr|asr|maghrib|isha|salah|prayer)", t):
        return brain  # exact prayer time = parent/calendar, never canned
    if t in ("prayer reminder", "remind me to pray"):
        return {"reply": s.pick("prayer"), "action": "prayer_reminder",
                "intent": {"kind": "prayer_reminder"}, "needs_brain": False}
    if re.match(r"when is (my )?(driving test|deadline|exam|class registration)", t):
        return brain  # dated deadline detail from parent memory
    # Facts / dated facts.
    if t in FACTS:
        return {"reply": FACTS[t], "action": "fact", "intent": None,
                "needs_brain": False}
    if t in DATED_FACTS:
        reply, until = DATED_FACTS[t]
        if now <= until:
            return {"reply": reply, "action": "fact", "intent": None,
                    "needs_brain": False}
        return brain
    # Obvious conversational turns.
    if t in ("hello", "hi", "hello hello", "good morning",
             "good afternoon", "good evening"):
        return {"reply": s.pick("greeting"), "action": "greeting",
                "intent": None, "needs_brain": False}
    if t in ("thank you", "thanks", "thank you twin"):
        return {"reply": s.pick("thanks_reply"), "action": "ack",
                "intent": None, "needs_brain": False}
    if is_end_phrase(text):
        return {"reply": s.pick("bye"), "action": "end_converse",
                "intent": None, "needs_brain": False}
    if t in ("got it", "okay", "ok", "perfect", "nice", "great",
             "alright", "sounds good"):
        return {"reply": s.pick("ack"), "action": "ack", "intent": None,
                "needs_brain": False}
    if t in ("repeat", "repeat that", "say that again",
             "what did you say", "what", "huh", "pardon"):
        return {"reply": s.pick("recovery"), "action": "repeat",
                "intent": None, "needs_brain": False}
    if t in ("motivate me", "i need motivation", "give me motivation"):
        return {"reply": s.pick("motivation"), "action": "motivation",
                "intent": None, "needs_brain": False}
    if t in ("tell me a joke", "say a joke", "joke"):
        return {"reply": s.pick("joke"), "action": "joke",
                "intent": None, "needs_brain": False}
    if t in ("i am proud of you", "proud of you", "good job",
             "well done"):
        return {"reply": s.pick("proud"), "action": "proud",
                "intent": None, "needs_brain": False}
    if t in ("put it in chat", "updates in chat", "send it in chat"):
        return {"reply": s.pick("chat_fallback"), "action": "chat_fallback",
                "intent": {"kind": "updates_to_chat"}, "needs_brain": False}
    if t in ("i am busy", "busy", "not now", "later", "call me later",
             "call later", "bad time"):
        return {"reply": s.pick("callback_ask"), "action": "callback_ask",
                "intent": None, "needs_brain": False}
    # Short wellbeing answer -> natural empathy, no steer-back loop.
    # (Daemon flow adds its own busy/updates ask after this; a bare
    # script match just acknowledges like a friend would.)
    pool = classify_wellbeing(text)
    if pool:
        return {"reply": s.pick(pool), "action": "wellbeing",
                "intent": {"kind": "wellbeing", "pool": pool},
                "needs_brain": False}
    return brain

def precache_lines():
    """Every spoken script part, deduped, sentence-split for render."""
    seen, out = set(), []
    pools = [l for v in VARIANTS.values() for l in v]
    pools += list(FACTS.values()) + [r for r, _ in DATED_FACTS.values()]
    for line in pools:
        for part in re.split(r"(?<=[.!?])\s+", line):
            part = part.strip()
            if part and part.lower() not in seen:
                seen.add(part.lower()); out.append(part)
    return out

def render_plan(existing=()):
    """Lines not already precached (case-insensitive), in pool order.
    Parent renders these in Muse voice, live-loads, verifies
    precache_missing=0 before any test call."""
    have = {e.lower() for e in existing}
    lines = precache_lines()
    new = [l for l in lines if l.lower() not in have]
    return {"total_script_parts": len(lines),
            "already_precached": len(lines) - len(new),
            "to_render": new, "to_render_count": len(new),
            "voice": "Muse normal only", "config": CONFIG,
            "note": "Render exact parts; dynamic times/sets stay "
                    "intent+chat, never canned spoken numbers."}

if __name__ == "__main__":
    import json, sys
    if len(sys.argv) > 1 and sys.argv[1] == "precache":
        print(json.dumps(render_plan(), indent=2))
    elif len(sys.argv) > 2 and sys.argv[1] == "match":
        print(json.dumps(match(sys.argv[2]), indent=2))
    else:
        print(json.dumps({"config": CONFIG,
                          "pools": {k: len(v) for k, v in VARIANTS.items()},
                          "precache_parts": len(precache_lines())}, indent=2))
