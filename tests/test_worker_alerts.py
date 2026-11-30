from __future__ import annotations

import json

from d2d.alerts import build_alert_payload


def test_worker_failure_alert_payload_is_bounded_and_redacted() -> None:
    payload = build_alert_payload(
        {
            "event": "query_worker_failed",
            "failure": "malformed_response",
            "error_type": "JSONDecodeError",
            "duration_seconds": 0.12549,
            "response_bytes": 128,
            "stderr_bytes": 32,
            "sql": "SELECT private_customer_data",
            "catalog_path": "/private/customer/catalog.duckdb",
            "stderr": "bearer-secret",
        }
    )
    assert payload["severity"] == "critical"
    assert payload["context"] == {
        "failure": "malformed_response",
        "error_type": "JSONDecodeError",
        "duration_seconds": 0.125,
        "response_bytes": 128,
        "stderr_bytes": 32,
    }
    encoded = json.dumps(payload)
    assert "private_customer_data" not in encoded
    assert "/private/customer" not in encoded
    assert "bearer-secret" not in encoded
    assert len(encoded.encode("utf-8")) <= 4096


def test_subsystem_alert_payload_is_bounded_and_excludes_exception_details() -> None:
    payload = build_alert_payload(
        {
            "event": "catalog_open_failed",
            "component": "duckdb_catalog",
            "error_type": "OSError",
            "exception": "private path /srv/customer/catalog.duckdb",
            "credentials": "secret",
        }
    )
    assert payload["severity"] == "critical"
    assert payload["context"] == {
        "component": "duckdb_catalog",
        "error_type": "OSError",
    }
    encoded = json.dumps(payload)
    assert "/srv/customer" not in encoded
    assert "secret" not in encoded
    assert len(encoded.encode("utf-8")) <= 4096
