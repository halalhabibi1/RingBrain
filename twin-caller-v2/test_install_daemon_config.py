#!/usr/bin/env python3
"""Verify the installer launchd environment without running the installer."""
import plistlib
from pathlib import Path


script = Path(__file__).with_name("install_daemon_v2.sh").read_text()
marker = '/bin/cat > "$PLIST" <<\'PLISTEOF\'\n'
assert marker in script, "installer plist template was not found"
template = script.split(marker, 1)[1].split("\nPLISTEOF\n", 1)[0]
plist = plistlib.loads(template.encode())
environment = plist["EnvironmentVariables"]

assert environment.get("TWIN_TIMEZONE") == "UTC", (
    "installer must set TWIN_TIMEZONE=UTC")
assert "TWIN_TRUSTED_SIP_PAI" not in environment, (
    "installer must keep trusted PAI disabled by default")
print("PASS installer sets UTC timezone and leaves trusted PAI disabled")
