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
    assert "--journal-archive-dir" in arguments
    assert "/var/lib/d2d/journal-archive" in arguments
    assert "alert-webhook-url" not in " ".join(arguments)
    assert "password" not in str(document).lower()
    assert "token" not in str(document).lower()


def test_windows_monitor_template_uses_localservice_and_bounded_logs() -> None:
    path = ROOT / "contrib/windows/d2d-storage-monitor.xml"
    root = ET.fromstring(path.read_text(encoding="utf-8"))

    assert root.findtext("id") == "D2DStorageMonitor"
    assert root.findtext("startmode") == "Automatic"
    assert root.findtext("stoptimeout") == "5 sec"
    assert root.find("onfailure") is not None
    assert root.findtext("serviceaccount/domain") == "NT AUTHORITY"
    assert root.findtext("serviceaccount/user") == "LocalService"
    assert root.findtext("autoRefresh") == "false"
    assert root.findtext("executable", "").endswith("Scripts\\d2d.exe")
    assert "doctor --watch" in root.findtext("arguments", "")
    assert "--journal-archive-dir" in root.findtext("arguments", "")
    assert "C:\\ProgramData\\d2d\\journal-archive" in root.findtext("arguments", "")
    assert root.findtext("logpath") == "C:\\ProgramData\\d2d\\logs"
    assert root.findtext("log/sizeThreshold") == "1048576"
    assert root.findtext("log/keepFiles") == "3"
    assert root.find("serviceaccount/password") is None
    assert root.find("serviceaccount/username") is None
    assert root.find("serviceaccount/prompt") is None
    assert "password" not in path.read_text(encoding="utf-8").lower()
    assert "token" not in path.read_text(encoding="utf-8").lower()



def test_windows_installer_pins_wrapper_and_checks_service_identity() -> None:
    script = (ROOT / "contrib/windows/install-storage-monitor.ps1").read_text(
        encoding="utf-8"
    )
    assert "v2.14.2" in script
    assert "77bc980a0ad882ada588d7682ad4281fcdf4a540e6dd599e35d3a28d1f622448" in script
    assert "Get-FileHash" in script
    assert "S-1-5-19" in script
    assert 'Join-Path $dataDirectoryFullPath "journal-archive"' in script
    assert 'icacls.exe $archiveDirectory /grant:r' in script
    assert 'Assert-RestrictedServiceConfigPath -Path $archiveDirectory' in script
    assert "Win32_Service" in script
    assert "LocalService" in script
    assert "Assert-RestrictedServiceConfigPath" in script
    assert "S-1-5-32-544" in script
    assert "Program Files" in script
    assert "/inheritance:r" not in script
    assert '($serviceSid + ":(OI)(CI)RX")' in script


def test_native_service_smokes_cover_launchd_identity_and_windows_scm() -> None:
    launchd = (ROOT / "scripts/native_launchd_smoke.py").read_text(encoding="utf-8")
    windows = (ROOT / "scripts/native_winsw_smoke.ps1").read_text(encoding="utf-8")
    assert '"UserName"] = "_d2d"' in launchd
    assert '"GroupName"] = "_d2d"' in launchd
    assert '"bootstrap", "system"' in launchd
    assert '"bootout", f"system/{label}"' in launchd
    assert "D2D_RUN_NATIVE_SERVICE_TESTS" in launchd
    assert "WinSW-x64.exe" in windows
    assert "S-1-5-19" in windows
    assert "start-count.txt" in windows
    assert "exit 1" in windows
    assert "uninstall" in windows
