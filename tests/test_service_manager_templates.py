from __future__ import annotations

import plistlib
import xml.etree.ElementTree as ET
from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_launchd_monitor_template_is_non_secret_and_least_privilege() -> None:
    path = ROOT / "contrib/macos/com.data-to-decision-copilot.storage-monitor.plist"
    document = plistlib.loads(path.read_bytes())

    assert document["Label"] == "com.data-to-decision-copilot.storage-monitor"
    assert document["UserName"] == "_d2d"
    assert document["GroupName"] == "_d2d"
    assert document["RunAtLoad"] is True
    assert document["KeepAlive"] == {"SuccessfulExit": False}
    assert document["ThrottleInterval"] == 5
    assert document["ExitTimeOut"] == 5
    assert document["Umask"] == 0o077
    arguments = document["ProgramArguments"]
    assert arguments[:3] == ["/opt/d2d/venv/bin/d2d", "doctor", "--watch"]
    assert "--worker-event-log" in arguments
    assert "alert-webhook-url" not in " ".join(arguments)
    assert "password" not in str(document).lower()
    assert "token" not in str(document).lower()


def test_windows_monitor_template_uses_virtual_service_identity_and_bounded_logs() -> None:
    path = ROOT / "contrib/windows/d2d-storage-monitor.xml"
    root = ET.fromstring(path.read_text(encoding="utf-8"))

    assert root.findtext("id") == "D2DStorageMonitor"
    assert root.findtext("startmode") == "Automatic"
    assert root.findtext("stoptimeout") == "5 sec"
    assert root.find("onfailure") is not None
    assert root.findtext("serviceaccount/username") == ".\\d2d-monitor"
    assert root.findtext("serviceaccount/prompt") == "console"
    assert root.findtext("executable", "").endswith("Scripts\\d2d.exe")
    assert "doctor --watch" in root.findtext("arguments", "")
    assert root.findtext("logpath") == "C:\\ProgramData\\d2d\\logs"
    assert root.findtext("log/sizeThreshold") == "1048576"
    assert root.findtext("log/keepFiles") == "3"
    assert root.find("serviceaccount/password") is None
    assert "password" not in path.read_text(encoding="utf-8").lower()
    assert "token" not in path.read_text(encoding="utf-8").lower()
