#!/usr/bin/env python3
"""Exercise the actual launchd LaunchDaemon lifecycle on a disposable macOS host."""

from __future__ import annotations

import grp
import os
import plistlib
import pwd
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "contrib/macos/com.data-to-decision-copilot.storage-monitor.plist"


def _run(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        arguments,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _ensure_service_identity() -> tuple[int, int, bool, bool]:
    user_created = False
    group_created = False
    try:
        user = pwd.getpwnam("_d2d")
    except KeyError:
        user = None
    try:
        group = grp.getgrnam("_d2d")
    except KeyError:
        group = None
    if (user is None) != (group is None):
        raise RuntimeError("partial _d2d account/group already exists; refusing to mutate it")
    if user is not None and group is not None:
        if user.pw_gid != group.gr_gid:
            raise RuntimeError("_d2d user does not have the _d2d primary group")
        if user.pw_shell != "/usr/bin/false" or user.pw_dir != "/var/empty":
            raise RuntimeError("_d2d must be a non-login service account with /var/empty home")
        return user.pw_uid, group.gr_gid, user_created, group_created

    used_uids = {item.pw_uid for item in pwd.getpwall()}
    used_gids = {item.gr_gid for item in grp.getgrall()}
    uid = next(candidate for candidate in range(60000, 65000) if candidate not in used_uids)
    gid = next(candidate for candidate in range(60000, 65000) if candidate not in used_gids)
    try:
        _run("dscl", ".", "-create", "/Groups/_d2d")
        group_created = True
        _run("dscl", ".", "-create", "/Groups/_d2d", "PrimaryGroupID", str(gid))
        _run("dscl", ".", "-create", "/Groups/_d2d", "RealName", "D2D Storage Monitor")
        _run("dscl", ".", "-create", "/Users/_d2d")
        user_created = True
        for attribute, value in (
            ("UniqueID", str(uid)),
            ("PrimaryGroupID", str(gid)),
            ("UserShell", "/usr/bin/false"),
            ("NFSHomeDirectory", "/var/empty"),
            ("RealName", "D2D Storage Monitor"),
            ("GeneratedUID", str(uuid4()).upper()),
            ("Password", "*"),
            ("IsHidden", "1"),
        ):
            _run("dscl", ".", "-create", "/Users/_d2d", attribute, value)
        _run("dscl", ".", "-append", "/Groups/_d2d", "GroupMembership", "_d2d")
    except Exception:
        if user_created:
            subprocess.run(
                ["dscl", ".", "-delete", "/Users/_d2d"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        if group_created:
            subprocess.run(
                ["dscl", ".", "-delete", "/Groups/_d2d"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        raise
    return uid, gid, user_created, group_created


def main() -> None:
    if os.uname().sysname != "Darwin":
        raise RuntimeError("native launchd smoke test must run on macOS")
    if os.geteuid() != 0:
        raise RuntimeError("native launchd smoke test must run as root")
    if os.environ.get("D2D_RUN_NATIVE_SERVICE_TESTS") != "1":
        raise RuntimeError("set D2D_RUN_NATIVE_SERVICE_TESTS=1 to enable system service changes")
    if not TEMPLATE.is_file():
        raise FileNotFoundError(TEMPLATE)

    uid, gid, user_created, group_created = _ensure_service_identity()
    temporary_root: Path | None = None
    label = f"com.data-to-decision-copilot.storage-monitor.ci.{uuid4().hex[:12]}"
    plist_path = Path("/Library/LaunchDaemons") / f"{label}.plist"
    bootstrapped = False
    try:
        temporary_root = Path(tempfile.mkdtemp(prefix="d2d-launchd-smoke-", dir="/tmp"))
        os.chown(temporary_root, uid, gid)
        os.chmod(temporary_root, 0o700)
        started = temporary_root / "started"
        stopped = temporary_root / "stopped"
        document = plistlib.loads(TEMPLATE.read_bytes())
        document["Label"] = label
        document["UserName"] = "_d2d"
        document["GroupName"] = "_d2d"
        document["ProgramArguments"] = [
            "/bin/sh",
            "-c",
            (
                f'echo started > "{started}"; '
                f'trap \'echo stopped > "{stopped}"; exit 0\' TERM; '
                "while :; do /bin/sleep 1; done"
            ),
        ]
        document["WorkingDirectory"] = str(temporary_root)
        document["StandardOutPath"] = str(temporary_root / "stdout.log")
        document["StandardErrorPath"] = str(temporary_root / "stderr.log")
        plist_path.write_bytes(plistlib.dumps(document, fmt=plistlib.FMT_XML, sort_keys=True))
        os.chown(plist_path, 0, 0)
        os.chmod(plist_path, 0o644)
        _run("plutil", "-lint", str(plist_path))
        _run("launchctl", "bootstrap", "system", str(plist_path))
        bootstrapped = True
        _run("launchctl", "print", f"system/{label}")

        deadline = time.monotonic() + 30
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.25)
        if not started.exists():
            raise RuntimeError("launchd did not start the service process")
        _run("launchctl", "bootout", f"system/{label}")
        bootstrapped = False

        deadline = time.monotonic() + 15
        while not stopped.exists() and time.monotonic() < deadline:
            time.sleep(0.25)
        if not stopped.exists():
            raise RuntimeError("launchd bootout did not deliver a graceful stop")
        print("PASS: native launchd bootstrap, identity, and graceful bootout")
    finally:
        if bootstrapped:
            subprocess.run(
                ["launchctl", "bootout", f"system/{label}"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        plist_path.unlink(missing_ok=True)
        if temporary_root is not None:
            shutil.rmtree(temporary_root, ignore_errors=True)
        if user_created:
            subprocess.run(
                ["dscl", ".", "-delete", "/Users/_d2d"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        if group_created:
            subprocess.run(
                ["dscl", ".", "-delete", "/Groups/_d2d"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )


if __name__ == "__main__":
    main()
