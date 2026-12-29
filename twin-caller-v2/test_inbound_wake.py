import importlib.util, json, os, pathlib, sys, tempfile
os.environ["TWIN_WAKE_NTFY_TOPIC"]="test-topic-0123456789abcdef"
spec=importlib.util.spec_from_file_location("daemon", pathlib.Path(__file__).with_name("daemon.py"))
m=importlib.util.module_from_spec(spec); sys.modules["daemon"]=m; spec.loader.exec_module(m)
sent={}
class R:
 def read(self): return b"ok"
def opener(req, timeout=0):
 sent["url"]=req.full_url; sent["body"]=json.loads(req.data); return R()
with tempfile.TemporaryDirectory() as d:
 assert m.notify_inbound_wake(base=pathlib.Path(d), opener=opener)
 assert sent["url"].endswith("/test-topic-0123456789abcdef")
 assert sent["body"]["event"]=="inbound_pin_verified" and "pin" not in json.dumps(sent["body"]).lower().replace("pin_verified","")
 assert json.loads((pathlib.Path(d)/"inbound_wake.json").read_text())["wake_id"]==sent["body"]["wake_id"]
os.environ.pop("TWIN_WAKE_NTFY_TOPIC")
with tempfile.TemporaryDirectory() as d:
 assert m.notify_inbound_wake(base=pathlib.Path(d), opener=opener) is False
print("INBOUND_WAKE PASS")
