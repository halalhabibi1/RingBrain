#!/usr/bin/env python3
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
os.environ.pop("TWIN_INBOUND_PIN_SHA256", None)
import daemon as d
def check(n,c):
    print(("PASS" if c else "FAIL"),n)
    if not c: raise SystemExit(1)
check("headers widened", d.SIP_EXPOSE_HEADERS==("P-Asserted-Identity","Remote-Party-ID","P-Preferred-Identity","Identity"))
diag=d.inbound_identity_diagnostics({"sipHeaders":{"Remote-Party-ID":"<sip:x@y>","Identity":"abc"}})
check("diag booleans only", diag["identity_present"]["Remote-Party-ID"] and diag["identity_present"]["Identity"] and not diag["pai_present"] and "sip:x" not in repr(diag) and "abc" not in repr(diag))
check("extract spoken", d.extract_pin_digits("one two three four")=="1234")
check("extract mixed", d.extract_pin_digits("oh 5 six 7")=="0567")
salt="a"*32; stored=(salt,d.pin_hash_value("7391",salt))
check("verify ok", d.verify_inbound_pin("7391",stored))
check("verify wrong", not d.verify_inbound_pin("7392",stored))
check("verify no stored", not d.verify_inbound_pin("7391",None))
hz={"sipFrom":"sip:user_example@sip.linphone.org"}
check("no pin fail-closed", d.inbound_admission(hz,False,None)==(False,False,"pin_not_configured"))
check("pin gate admit", d.inbound_admission(hz,False,stored)==(True,True,"pin_gate"))
check("attacker from reject", not d.inbound_admission({"sipFrom":"sip:evil@sip.linphone.org"},False,stored)[0])
check("lockout reject", d.inbound_admission(hz,False,stored,lockout_until=200,now=100)[2]=="pin_lockout")
check("spoof suffix reject", not d.inbound_admission({"sipFrom":"sip:user_example@sip.linphone.org.evil.com"},False,stored)[0])
with tempfile.TemporaryDirectory() as td:
    Path(td,"inbound_pin.sha256").write_text(f"{salt}:{stored[1]}\n")
    check("load hash file", d.load_inbound_pin_hash(Path(td))==stored)
    check("missing hash None", d.load_inbound_pin_hash(Path(td)/"nope") is None)
print("ALL PASS")
