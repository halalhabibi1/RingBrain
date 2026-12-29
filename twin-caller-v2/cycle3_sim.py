#!/usr/bin/env python3
"""Cycle3 fake-operator simulation: every spoken path, offline.

No ring/deploy/Mac. Fake TTS render = timed sleep; daemon logic,
flow, local brain, filler gate, ack history, partial-write gate and
operator classification are the real code. Prints JSON proof.
"""
import asyncio, importlib.util, json, sys, tempfile, time
from pathlib import Path
HERE = Path(__file__).parent
def load(name, fn):
    spec = importlib.util.spec_from_file_location(name, HERE / fn)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m
d = load("daemon", "daemon.py")
op = load("call_operator", "call_operator.py")
out = {"paths": {}, "latency_s": {}}
t_all = time.monotonic()

# Greeting / local / flow (real LocalFlow + local_reply)
flow = d.LocalFlow(["Instant flow is live.", "GitHub check is tonight."])
seq = []
seq.append(("greeting", "Hello User."))
r = flow.handle("How are you?"); seq.append(("flow_how", r["reply"]))
r = flow.handle("I am good"); seq.append(("flow_busy_ask", r["reply"]))
r = flow.handle("Sure"); seq.append(("flow_updates", r["reply"]))
r = flow.handle("Thanks"); seq.append(("flow_ack_free", r["reply"]))
r = flow.handle("What is quantum tunnelling?")  # novel -> brain
seq.append(("flow_novel_needs_brain", r["needs_brain"]))
seq.append(("local_name", d.local_reply("What is my name?")))
seq.append(("local_age", d.local_reply("How old am I?")))
seq.append(("novel_not_local", d.local_reply("Explain black holes simply")))
flow2 = d.LocalFlow(["Update one."])
flow2.handle("hello"); flow2.handle("good")
r = flow2.handle("I am busy"); seq.append(("flow_busy", r["reply"]))
r = flow2.handle("Call me in five minutes")
seq.append(("flow_callback", (r["reply"], bool(r.get("intent")))))
out["paths"]["conversation"] = seq

# Novel Q end-to-end fake operator: classify -> split -> fake render
# parts in parallel -> stream commit part0 first -> ack resolve.
heard = {"turn_id": "sim-1", "text": "Why is the sky blue?",
         "needs_brain": True, "ts": time.time(),
         "deadline_ts": time.time() + 25}
cls = op.classify_heard(heard, set())
reply = ("Good question. Air scatters blue light more than "
         "other colours, so your eyes see blue everywhere.")
parts = op.split_reply(reply)
async def fake_render(part, delay):
    t0 = time.monotonic(); await asyncio.sleep(delay)
    return part, round(time.monotonic() - t0, 3)
async def novel():
    t0 = time.monotonic()
    tasks = [asyncio.create_task(fake_render(p, 0.30 + 0.1 * i))
             for i, p in enumerate(parts)]
    first = await tasks[0]           # stream commit 0
    first_s = round(time.monotonic() - t0, 3)
    rest = await asyncio.gather(*tasks[1:]) if len(tasks) > 1 else []
    return first_s, round(time.monotonic() - t0, 3), first[0], len(rest)
first_s, total_s, first_part, n_rest = asyncio.run(novel())
out["paths"]["novel"] = {"classify": cls["action"], "parts": parts,
                         "first_commit": first_part, "rest_parts": n_rest}
out["latency_s"]["novel_first_commit_fake"] = first_s
out["latency_s"]["novel_total_fake"] = total_s

# Filler gate: pre-armed at speech end, local suppresses, brain fires
async def filler_case(gate_open, stop_early):
    spoken = []
    async def rec(text): spoken.append(text)
    timers = {"speech_end": time.monotonic() - 10}  # long past due
    stop, gate = asyncio.Event(), asyncio.Event()
    task = asyncio.create_task(d.filler_scheduler(
        rec, timers, stop, gate=gate))
    await asyncio.sleep(0.05)
    if stop_early: stop.set()
    if gate_open: gate.set()
    await asyncio.wait_for(task, 2)
    return spoken, timers.get("filler_gate_late_s")
out["paths"]["filler_brain_late_gate"] = asyncio.run(filler_case(True, False))
out["paths"]["filler_local_suppressed"] = asyncio.run(filler_case(False, True))

# Brain timeout + recovery lines are exact precache candidates
out["paths"]["timeout_line"] = d.BRAIN_TIMEOUT_REPLY
out["paths"]["recovery_line"] = op.RECOVERY
out["paths"]["filler_line"] = d.FILLERS

# Ack history: rejection masked by later played in latest file,
# history + ack_status must still recover.
with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    d.write_say_audio_ack({"id": "p1", "turn_id": "t", "part_index": 1},
                          "rejected", "sha256_mismatch", base=base)
    d.write_say_audio_ack({"id": "p0", "turn_id": "t", "part_index": 0},
                          "played", base=base)
    hist = [json.loads(x) for x in
            (base / "say_audio_ack_history.jsonl").read_text().splitlines()]
    latest = json.loads((base / "say_audio_ack.json").read_text())
    out["paths"]["ack_latest_masks_rejection"] = latest["status"]
    out["paths"]["ack_history_resolve"] = op.ack_status(hist, ["p0", "p1"])

# Partial-write gate: fast retry, slow log, changed stamp immediate
g = d.PartialWriteGate()
log1 = g.record_failure((1, 10), now=100.0)
blocked_fast = g.blocked((1, 10), now=100.05)
retry_01 = not g.blocked((1, 10), now=100.11)
changed = not g.blocked((2, 20), now=100.05)
log2 = g.record_failure((1, 10), now=100.2)
out["paths"]["partial_write"] = {"log_first": log1, "blocked_50ms": blocked_fast,
                                "retry_110ms": retry_01, "changed_immediate": changed,
                                "log_throttled": not log2,
                                "retry_secs": d.PARTIAL_RETRY_SECS}

# Adversarial: stale/duplicate/garbled/expired classification
now = time.time()
out["paths"]["adversarial"] = {
    "garbled": op.classify_heard({"turn_id": "a", "text": "only",
        "needs_brain": True, "ts": now, "deadline_ts": now + 25}, set())["action"],
    "expired": op.classify_heard({"turn_id": "b", "text": "hi",
        "needs_brain": True, "ts": now - 60, "deadline_ts": now - 1}, set())["action"],
    "handled": op.classify_heard({"turn_id": "c", "text": "hi",
        "needs_brain": True}, {"c"})["action"],
    "local_skip": op.classify_heard({"turn_id": "e", "text": "name?",
        "needs_brain": False, "local_reply": "User Example."}, set())["action"],
    "dup_ack_benign": op.ack_status(
        [{"id": "x", "status": "rejected", "reason": "duplicate"}])["action"],
}
out["latency_s"]["sim_total"] = round(time.monotonic() - t_all, 3)
print(json.dumps(out, indent=2, default=str))
# Hard assertions = proof, not narration
assert out["paths"]["novel"]["classify"] == "reply_now"
assert out["paths"]["filler_brain_late_gate"][0] == [d.FILLERS[0]]
assert out["paths"]["filler_local_suppressed"][0] == []
assert out["paths"]["ack_history_resolve"]["action"] == "recover"
assert out["paths"]["partial_write"]["retry_110ms"]
assert dict(seq)["flow_novel_needs_brain"] is True
assert dict(seq)["novel_not_local"] is None
print("CYCLE3_SIM PASS")
