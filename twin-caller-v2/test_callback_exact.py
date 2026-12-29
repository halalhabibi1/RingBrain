import datetime, importlib.util, json, pathlib, sys, tempfile
from zoneinfo import ZoneInfo
spec=importlib.util.spec_from_file_location("daemon", pathlib.Path(__file__).with_name("daemon.py"))
m=importlib.util.module_from_spec(spec); sys.modules["daemon"]=m; spec.loader.exec_module(m)
now=datetime.datetime(2026,12,29,15,0,tzinfo=ZoneInfo("UTC"))
r=m.explicit_callback("Okay, can you call me after five minutes?", now)
assert r and r[0]=="Okay, I will call you in five minutes.", r
assert r[1]["call_at"].startswith("2026-12-29T15:05") and r[1]["scheduled"] is True
assert m.explicit_callback("call me in 10 minutes", now)[1]["call_at"].startswith("2026-12-29T15:10")
assert m.explicit_callback("don't call me in five minutes", now) is None
assert m.explicit_callback("why didn't you call me after five minutes", now) is None
assert m.explicit_callback("what is my name", now) is None
# free-state flow emits intent immediately, no confirm roundtrip
f=m.LocalFlow(["RingBrain here."]); f.state="free"
res=f.handle("call me after five minutes", now=now)
assert res["intent"]["call_at"].startswith("2026-12-29T15:05") and not res["needs_brain"], res
res=f.handle("no cancel it actually", now=now)
assert res["intent"]["kind"]=="callback_cancel", res
# scheduler decisions: wake 45s early, fire at X, grace X+3, drop after
sched={"call_at":"2026-12-29T15:05:00+00:00","wake_sent":False,"fired":False}
t=datetime.datetime(2026,12,29,15,5,tzinfo=ZoneInfo("UTC")).timestamp()
assert m.callback_due_action(sched,t-60)=="wait"
assert m.callback_due_action(sched,t-45)=="wake"
assert m.callback_due_action({**sched,"wake_sent":True},t-10)=="wait"
assert m.callback_due_action(sched,t)=="fire"
assert m.callback_due_action(sched,t+180)=="fire"
assert m.callback_due_action(sched,t+181)=="drop"
assert m.callback_due_action({**sched,"fired":True},t)=="done"
with tempfile.TemporaryDirectory() as d:
    base=pathlib.Path(d)
    assert m.save_callback_schedule(r[1],base=base)
    saved=json.loads((base/"callback_schedule.json").read_text())
    assert saved["dedupe_key"]==r[1]["dedupe_key"] and saved["fired"] is False
    assert m.clear_callback_schedule(base=base)
    assert not (base/"callback_schedule.json").exists()
print("CALLBACK_EXACT PASS")
