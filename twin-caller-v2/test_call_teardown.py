#!/usr/bin/env python3
"""Delayed teardown tests for trigger and inbound call admission."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import daemon as d


def check(name, condition):
    print(("PASS" if condition else "FAIL"), name)
    if not condition:
        raise SystemExit(1)


async def delayed_hangup_case(reason):
    state = {"call_state": "in_call", "active_seq": 7}
    hangup_started = asyncio.Event()
    finish_hangup = asyncio.Event()
    second_dials = []

    def set_state(value):
        state["call_state"] = value

    async def hangup(_reason):
        hangup_started.set()
        await finish_hangup.wait()

    async def close_call(reason):
        state["active_seq"] = None
        d.begin_call_teardown(state, reason, set_state)
        await hangup(reason)

    teardown = asyncio.create_task(close_call(reason))
    await hangup_started.wait()
    check("closing state blocks trigger and inbound",
          not d.call_admission_open(state))

    # These are the same admission predicate used by both production paths.
    for source in ("trigger", "inbound"):
        if d.call_admission_open(state):
            second_dials.append(source)
    check("no second dial while hangup is delayed", second_dials == [])

    # The SIP-ended handler is what releases closing state; hangup return
    # by itself must not make another call admissible.
    finish_hangup.set()
    await teardown
    check("hangup completion alone remains closed",
          not d.call_admission_open(state))
    state["call_state"] = "idle"  # on_dialout_stopped/on_dialin_stopped
    check("SIP-ended event reopens admission",
          d.call_admission_open(state))


async def main():
    for reason in ("converse_done", "no_answer_ring_timeout",
                   "incall_watchdog"):
        await delayed_hangup_case(reason)

    state = {
        "call_state": "closing", "active_seq": 7, "state_since": 100.0,
        "last_outcome": "incall_watchdog", "ringing": True,
        "barge_audio": b"stale", "barge_pending": True,
    }

    def set_state(value):
        state["call_state"] = value
        state["state_since"] = 115.0

    check("closing deadline does not expire early",
          not d.expire_closing_call(state, 114.9, 15, set_state))
    check("late answered event cannot start during closing",
          not d.call_answer_admissible(state))
    check("missing ended event expires closing state",
          d.expire_closing_call(state, 115.0, 15, set_state))
    check("closing expiry preserves outcome and reopens admission",
          state["last_outcome"] == "incall_watchdog"
          and d.call_admission_open(state))
    check("late answered event cannot start from idle",
          not d.call_answer_admissible(state))
    check("closing expiry clears stale call data",
          not state["ringing"] and state["barge_audio"] is None
          and not state["barge_pending"])

    check("answer event starts only while dialing",
          d.call_answer_admissible(
              {"call_state": "dialing", "active_seq": None}))


asyncio.run(main())
