#!/usr/bin/env python3
import random, script_library as sl
P=F=0
def ck(name, cond):
    global P,F
    P,F = P+(1 if cond else 0), F+(0 if cond else 1)
    if not cond: print("FAIL", name)
s=sl.ScriptSession()
# exact obvious
for txt,act in [("hello","greeting"),("thank you","ack"),("bye","end_converse"),
 ("can you hear me","fact"),("what is my name","fact"),("snooze","snooze"),
 ("chest press 12 reps 3 sets","gym_log"),("rest for two minutes","rest_timer"),
 ("remind me at eight","reminder"),("wake me at seven","wake_set"),
 ("workout done","gym_done"),("[Music]","recovery")]:
    r=sl.match(txt,s); ck(txt, r["action"]==act and not r["needs_brain"] and r["reply"])
ck("gym intent", sl.match("lat pulldown 10 reps 3 sets",s)["intent"]["reps"]==10)
ck("rest secs", sl.match("rest for 90 seconds",s)["intent"]["seconds"]==90)
# novel/opinion/action/dynamic -> brain
for txt in ["should I train legs tomorrow?","call my mum please",
 "what was my PR today?","when is Fajr?","when is my driving test?",
 "why is the sky blue?","tell me about Friend B","what do you think about uni?",
 "delete that file","am I in Example City?","random question xyz"]:
    ck("brain:"+txt, sl.match(txt,s)["needs_brain"])
# dated fact expiry
ck("dated ok", not sl.match("how old am i",s,now=1798000000)["needs_brain"])
ck("dated expired", sl.match("how old am i",s,now=1800000000)["needs_brain"])
# rotation no back-to-back repeat, all pools
for pool in sl.VARIANTS:
    ss=sl.ScriptSession(); seq=[ss.pick(pool) for _ in range(12)]
    ck("rotate "+pool, all(a!=b for a,b in zip(seq,seq[1:])))
# random convo: never crash, brain or reply, no anything-else loop line
random.seed(7); words="gym uni friend mum update busy later now yes no maybe food sleep prayer".split()
for _ in range(300):
    txt=" ".join(random.choices(words,k=random.randint(1,6)))
    r=sl.match(txt,sl.ScriptSession())
    ck("rand", r["needs_brain"] or bool(r["reply"]))
    if r["reply"]: ck("no loop", "anything else" not in r["reply"].lower())

# --- 2026-12-28 better-script pass: mood, greeting, config ---
for txt,pool in [("I am pretty good","wellbeing_good"),
 ("good but tired","wellbeing_tired"),("I am stressed","wellbeing_stressed"),
 ("not good","wellbeing_rough"),("I am okay","wellbeing_okay"),
 ("just finished gym","wellbeing_gym")]:
    ck("wellbeing "+txt, sl.classify_wellbeing(txt)==pool)
ck("wellbeing long -> brain", sl.classify_wellbeing(
  "I am good but my friend said something weird at uni today") is None)
ck("wellbeing question -> brain", sl.classify_wellbeing("am I good?") is None)
for txt in ["I am tired","I am stressed","hey twin","friend","what"]:
    r=sl.match(txt,sl.ScriptSession())
    ck("match natural "+txt, not r["needs_brain"] and bool(r["reply"]))
ck("busy -> callback ask", sl.match("I am busy",sl.ScriptSession())["action"]=="callback_ask")
ck("gym weight intent", sl.match("chest press 36 kilos 12 reps 3 sets",
  sl.ScriptSession())["intent"]["weight_kg"]==36)
ck("rest ninety", sl.match("rest ninety seconds",sl.ScriptSession())["intent"]["seconds"]==90)
for hour,pool in [(7,"greeting_morning"),(13,"greeting_afternoon"),
 (19,"greeting_evening"),(23,"greeting_night"),(None,"greeting")]:
    ck(f"greeting pool {hour}", sl.greeting_pool(hour)==pool)
ck("greeting wake", sl.greeting_pool(7,"wake")=="wake_call")
ck("no TTS-rejected wake line", all("wake up, friend" not in l.lower()
  for l in sl.precache_lines()))
ck("config defaults", sl.CONFIG["user_name"]=="User"
  and sl.CONFIG["nickname"]=="User" and sl.CONFIG["assistant_name"]=="RingBrain")
# Other-user config: fresh interpreter with env, personal facts off
import os, subprocess, sys, json as _json
_env=dict(os.environ, TWIN_USER_NAME="Alex", TWIN_USER_FULL_NAME="Alex Smith",
  TWIN_NICKNAME="mate", TWIN_ASSISTANT_NAME="buddy", TWIN_CITY="Sydney")
_out=subprocess.run([sys.executable,"-c",
  "import script_library as sl, json; print(json.dumps({"
  "'cfg':sl.CONFIG,'name':sl.match('what is my name')['reply'],"
  "'age_brain':sl.match('how old am i')['needs_brain'],"
  "'greet':sl.VARIANTS['greeting'][0],'parts':len(sl.precache_lines())}))"],
  capture_output=True,text=True,env=_env)
_r=_json.loads(_out.stdout.strip().splitlines()[-1])
ck("other user config", _r["cfg"]["user_name"]=="Alex"
  and _r["name"]=="Your name is Alex Smith."
  and _r["age_brain"] is True and _r["greet"]=="Hello Alex.")

# Script = fast lane only: ANY outside-script question, however
# naturally phrased, goes to brain even if slower. Never forced.
for txt in ["what name did my parents give me","how old am i really",
 "what school did i go to","what course am i doing","why is the sky blue",
 "how do i get better at maths","what should i eat after gym",
 "i am good at maths","i am tired because i slept late",
 "good but my shoulder hurts","i feel stressed about uni",
 "what is chest press good for","remind me why i started gym",
 "wake me up when i am rich","thanks but why","nice what about tomorrow",
 "perfect can you explain that","do you remember my friend",
 "when is my next class","can you help me plan tomorrow",
 "i am busy thinking about uni","later i want to talk about money",
 "what is my name and where do i live","tell me something interesting"]:
    ck("outside-script brain: "+txt, sl.match(txt,sl.ScriptSession())["needs_brain"])
# Exact obvious facts stay fast lane
for txt in ["what is my name","how old am i","can you hear me"]:
    ck("fast-lane fact: "+txt, not sl.match(txt,sl.ScriptSession(),now=1798000000)["needs_brain"])
# Wellbeing negation scope (cycle2 audit)
for txt,pool in [("not bad","wellbeing_okay"),("not great","wellbeing_rough"),
 ("not fine","wellbeing_rough"),("not happy","wellbeing_rough"),
 ("not really good","wellbeing_rough"),("not tired","wellbeing_okay"),
 ("not stressed","wellbeing_okay"),("not sad","wellbeing_okay"),
 ("not okay","wellbeing_rough"),("not good","wellbeing_rough")]:
    ck("wellbeing negation "+txt, sl.classify_wellbeing(txt)==pool)
# precache plan
lines=sl.precache_lines(); ck("precache dedupe", len(lines)==len({l.lower() for l in lines}))
plan=sl.render_plan(existing=lines[:10])
ck("render plan", plan["to_render_count"]==len(lines)-10)
ck("parts short", all(len(l)<=90 for l in lines))
print(f"script_library {P} PASS, {F} FAIL, precache_parts={len(lines)}")
raise SystemExit(1 if F else 0)
