#!/bin/bash
# Set inbound PIN locally on Mac. PIN never leaves Mac, never printed,
# stored only as salted sha256 hash mode 600. Run in Terminal:
#   /bin/bash ~/Desktop/twin-caller/set_inbound_pin.sh
set -e
DIR=/Users/YOUR_USERNAME/Desktop/twin-caller
printf "Choose 4-8 digit PIN (not 1234, not repeated): "
read -s PIN; echo
printf "Again: "
read -s PIN2; echo
if [ "$PIN" != "$PIN2" ]; then echo "PIN_MISMATCH nothing saved"; exit 1; fi
PIN="$PIN" DIR="$DIR" /usr/bin/python3 - <<'PYEOF'
import hashlib, os, re, secrets, sys
pin = os.environ["PIN"]
if not re.fullmatch(r"\d{4,8}", pin):
    print("PIN_REJECT need 4-8 digits"); sys.exit(1)
weak = {"1234","123456","0000","1111","2222","3333","4444","5555",
        "6666","7777","8888","9999","4321","654321"}
if pin in weak or len(set(pin)) == 1:
    print("PIN_REJECT too weak, pick another"); sys.exit(1)
salt = secrets.token_hex(16)
h = hashlib.sha256(f"{salt}:{pin}".encode()).hexdigest()
path = os.path.join(os.environ["DIR"], "inbound_pin.sha256")
with open(path, "w") as f:
    f.write(f"{salt}:{h}\n")
os.chmod(path, 0o600)
print("PIN_SAVED hash only, inbound PIN gate armed after installer rerun")
PYEOF
