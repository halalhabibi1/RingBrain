#!/usr/bin/env python3
"""Focused inbound SIP identity checks; stdlib only."""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import daemon as d


def check(name, condition):
    print(("PASS" if condition else "FAIL"), name)
    if not condition:
        raise SystemExit(1)


trusted_sender = {
    "sipFrom": "sip:user_example@sip.linphone.org",
    "sipHeaders": {
        "p-AsSeRtEd-IdEnTiTy": "<sip:user_example@sip.linphone.org>"
    },
}

check("fails closed unless trusted PAI enabled",
      not d.is_trusted_user_sender(trusted_sender))
check("exact trusted PAI and From allowed",
      d.is_trusted_user_sender(trusted_sender, trusted_pai=True))
check("From alone cannot authorize inbound call",
      not d.is_trusted_user_sender(
          {"sipFrom": "sip:user_example@sip.linphone.org"},
          trusted_pai=True))
check("different asserted identity rejected",
      not d.is_trusted_user_sender({
          **trusted_sender,
          "sipHeaders": {
              "P-Asserted-Identity": "sip:attacker@sip.linphone.org"}},
          trusted_pai=True))
check("different From rejected despite asserted identity",
      not d.is_trusted_user_sender({
          **trusted_sender,
          "sipFrom": "sip:attacker@sip.linphone.org"},
          trusted_pai=True))
check("duplicate asserted identity headers rejected",
      not d.is_trusted_user_sender({
          **trusted_sender,
          "sipHeaders": {
              "P-Asserted-Identity": "sip:user_example@sip.linphone.org",
              "p-asserted-identity": "sip:attacker@sip.linphone.org"}},
          trusted_pai=True))
check("comma-joined PAI user+attacker rejected",
      not d.is_trusted_user_sender({
          **trusted_sender,
          "sipHeaders": {
              "P-Asserted-Identity":
                  "<sip:user_example@sip.linphone.org>, "
                  "<sip:attacker@sip.linphone.org>"}},
          trusted_pai=True))
check("comma-joined PAI attacker+user rejected",
      not d.is_trusted_user_sender({
          **trusted_sender,
          "sipHeaders": {
              "P-Asserted-Identity":
                  "<sip:attacker@sip.linphone.org>, "
                  "<sip:user_example@sip.linphone.org>"}},
          trusted_pai=True))
check("tel: PAI rejected",
      not d.is_trusted_user_sender({
          **trusted_sender,
          "sipHeaders": {
              "P-Asserted-Identity": "<tel:+user_example>"}},
          trusted_pai=True))
check("single exact PAI still passes after comma guard",
      d.is_trusted_user_sender({
          **trusted_sender,
          "sipHeaders": {
              "P-Asserted-Identity":
                  "<sip:user_example@sip.linphone.org>"}},
          trusted_pai=True))
check("event log keys omit SIP identity values",
      d.event_data_keys({
          "sipFrom": "sip:user_example@sip.linphone.org",
          "sipHeaders": {"P-Asserted-Identity":
                         "sip:attacker@sip.linphone.org"},
          "code": 603}) == ["code", "sipFrom", "sipHeaders"]
      and "user_example" not in repr(d.event_data_keys(trusted_sender))
      and d.event_data_keys("603 Decline") == ["<str>"]
      and d.event_data_keys(None) == ["<NoneType>"])
check("live timezone defaults to Example City, never UTC",
      d.LOCAL_TIMEZONE == "UTC")


def _timezone_in_subprocess(value):
    env = {k: v for k, v in os.environ.items()
           if k not in ("TWIN_TIMEZONE", "TWIN_TRUSTED_SIP_PAI")}
    if value is not None:
        env["TWIN_TIMEZONE"] = value
    proc = subprocess.run(
        [sys.executable, "-c",
         "import daemon; print(daemon.LOCAL_TIMEZONE)"],
        cwd=str(Path(__file__).parent), env=env,
        capture_output=True, text=True, timeout=60)
    return proc


_bad_tz = _timezone_in_subprocess("Bogus/Zone")
check("invalid TWIN_TIMEZONE falls back to Example City with warning",
      _bad_tz.returncode == 0
      and _bad_tz.stdout.strip().splitlines()[-1] == "UTC"
      and "ENV_WARN TWIN_TIMEZONE='Bogus/Zone' invalid"
      in _bad_tz.stdout)
_good_tz = _timezone_in_subprocess("UTC")
check("valid TWIN_TIMEZONE is kept",
      _good_tz.returncode == 0
      and _good_tz.stdout.strip().splitlines()[-1] == "UTC")
check("PAI header configured for exposure",
      set(d.SIP_EXPOSE_HEADERS) == {"P-Asserted-Identity","Remote-Party-ID","P-Preferred-Identity","Identity"})

diagnostic = d.inbound_identity_diagnostics(trusted_sender)
check("identity diagnostics report only safe header metadata",
      diagnostic["header_names"] == ["p-AsSeRtEd-IdEnTiTy"]
      and diagnostic["pai_present"] and diagnostic["pai_matches"]
      and diagnostic["identity_present"]["P-Asserted-Identity"]
      and not diagnostic["identity_present"]["Remote-Party-ID"])
check("identity diagnostics omit SIP identity values",
      "sip:user_example" not in repr(diagnostic))
bad_diagnostic = d.inbound_identity_diagnostics({
    **trusted_sender,
    "sipHeaders": {"P-Asserted-Identity": "sip:attacker@sip.linphone.org"},
})
check("identity diagnostics flag mismatched PAI without its value",
      bad_diagnostic["pai_present"] and not bad_diagnostic["pai_matches"]
      and "sip:attacker" not in repr(bad_diagnostic))
