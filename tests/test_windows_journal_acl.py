from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from d2d.core.journal_quiescence import (
    _windows_ack_acl,
    validate_windows_acl_snapshot,
)


@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows ACL APIs")
def test_native_windows_acknowledgement_acl_is_restricted_and_reader_is_read_only(
    tmp_path: Path,
) -> None:
    acknowledgement = tmp_path / "maintenance-ack.json"
    acknowledgement.write_text("{}", encoding="utf-8")
    operator_sid_result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value",
        ],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    operator_sid = operator_sid_result.stdout.strip()
    reader_sid = "S-1-5-18"  # Local System, used as a read-only service identity in this drill.
    subprocess.run(
        [
            "icacls.exe",
            str(acknowledgement),
            "/inheritance:r",
            "/grant:r",
            f"*{operator_sid}:(F)",
            "*S-1-5-32-544:(F)",
            f"*{reader_sid}:(R)",
        ],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )

    snapshot = _windows_ack_acl(acknowledgement)
    validate_windows_acl_snapshot(snapshot, [reader_sid])
    assert snapshot.owner_sid == operator_sid
    assert snapshot.current_user_sid == operator_sid
    assert snapshot.protected is True
    assert snapshot.regular_file is True
    assert all(not entry.inherited for entry in snapshot.entries)


@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows ACL APIs")
def test_native_windows_acl_inspection_rejects_reparse_point(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    junction = tmp_path / "ack-junction"
    subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "New-Item -ItemType Junction -Path $env:D2D_JUNCTION -Target $env:D2D_TARGET | Out-Null",
        ],
        env={
            **__import__("os").environ,
            "D2D_JUNCTION": str(junction),
            "D2D_TARGET": str(target),
        },
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )

    with pytest.raises(PermissionError, match="cannot inspect Windows acknowledgement ACL"):
        _windows_ack_acl(junction)
