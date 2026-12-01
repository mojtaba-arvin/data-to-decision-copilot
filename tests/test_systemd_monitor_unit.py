from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_systemd_storage_monitor_is_unprivileged_and_read_only() -> None:
    unit = (ROOT / "contrib" / "systemd" / "d2d-storage-monitor.service").read_text(
        encoding="utf-8"
    )
    assert "User=d2d" in unit
    assert "Group=d2d" in unit
    assert "ProtectSystem=strict" in unit
    assert "ProtectHome=true" in unit
    assert "PrivateNetwork=true" in unit
    assert "RestrictAddressFamilies=AF_UNIX" in unit
    assert "PYTHONDONTWRITEBYTECODE=1" in unit
    assert "NoNewPrivileges=true" in unit
    assert "CapabilityBoundingSet=" in unit
    assert "SystemCallFilter=@system-service" in unit
    assert "ReadWritePaths=" not in unit


def test_systemd_storage_monitor_uses_foreground_watch_and_journald() -> None:
    unit = (ROOT / "contrib" / "systemd" / "d2d-storage-monitor.service").read_text(
        encoding="utf-8"
    )
    assert "doctor --watch" in unit
    assert "--journal-archive-dir ${D2D_JOURNAL_ARCHIVE_DIR}" in unit
    assert "Restart=on-failure" in unit
    assert "KillSignal=SIGINT" in unit
    assert "StandardOutput=journal" in unit
    assert "StandardError=journal" in unit


def test_systemd_environment_template_contains_paths_not_credentials() -> None:
    environment = (
        ROOT / "contrib" / "systemd" / "storage-monitor.env.example"
    ).read_text(encoding="utf-8")
    for name in (
        "D2D_CATALOG",
        "D2D_EVIDENCE_DB",
        "D2D_HISTORY_DB",
        "D2D_TRACE_DB",
        "D2D_JOURNAL_ARCHIVE_DIR",
        "D2D_INTERVAL_SECONDS",
    ):
        assert f"{name}=" in environment
    assert "TOKEN" not in environment
    assert "PASSWORD" not in environment
