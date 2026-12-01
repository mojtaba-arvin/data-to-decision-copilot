from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from d2d.core.journal_quiescence import (
    inspect_windows_acknowledgement_acl,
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
        timeout=15,
        check=True,
    )
    operator_sid = operator_sid_result.stdout.strip()
    reader_sid = "S-1-5-18"  # Local System, used as a read-only service identity in this drill.
    for arguments in (
        ["/reset"],
        ["/inheritance:r"],
        ["/grant:r", f"*{operator_sid}:(F)"],
        ["/grant:r", "*S-1-5-32-544:(F)"],
        ["/grant:r", f"*{reader_sid}:(R)"],
    ):
        subprocess.run(
            ["icacls.exe", str(acknowledgement), *arguments],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )

    snapshot = inspect_windows_acknowledgement_acl(acknowledgement)
    validate_windows_acl_snapshot(snapshot, [reader_sid])
    # Hosted Windows runners commonly create files owned by Administrators.
    # The policy intentionally accepts either the invoking operator or that
    # built-in group as owner, while requiring an explicit operator write ACE.
    assert snapshot.owner_sid in {operator_sid, "S-1-5-32-544"}
    assert snapshot.current_user_sid == operator_sid
    assert snapshot.protected is True
    assert snapshot.regular_file is True
    assert all(not entry.inherited for entry in snapshot.entries)


@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows ACL APIs")
def test_native_windows_acl_inspection_rejects_reparse_point(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (target / "target.json").write_text("{}", encoding="utf-8")
    junction = tmp_path / "ack-junction"
    environment = os.environ.copy()
    environment["D2D_JUNCTION_PATH"] = str(junction)
    environment["D2D_JUNCTION_TARGET"] = str(target)
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (
                "New-Item -ItemType Junction -Path $env:D2D_JUNCTION_PATH "
                "-Target $env:D2D_JUNCTION_TARGET | Out-Null"
            ),
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
        env=environment,
    )
    assert result.returncode == 0, (
        "Windows runner could not create a junction for the reparse-point test: "
        f"{result.stderr or result.stdout}"
    )

    with pytest.raises(PermissionError, match="cannot inspect Windows acknowledgement ACL"):
        inspect_windows_acknowledgement_acl(junction)
