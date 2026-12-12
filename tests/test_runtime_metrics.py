from __future__ import annotations

import pytest

import d2d.runtime_metrics as runtime_metrics
from d2d.runtime_metrics import TenantRuntimeMetrics, collect_process_metrics


def test_tenant_runtime_metrics_tracks_active_completed_failed_and_denied_requests() -> None:
    metrics = TenantRuntimeMetrics("tenant-a")
    metrics.begin_request()
    assert metrics.snapshot()["active_requests"] == 1

    metrics.finish_request("completed", 12.5)
    metrics.begin_request()
    metrics.finish_request("budget_denied", 3.5)
    metrics.record_budget_denial()

    report = metrics.snapshot()
    assert report["status"] == "measured"
    assert report["tenant_id"] == "tenant-a"
    assert report["active_requests"] == 0
    assert report["queued_requests"] == 0
    assert report["queue_policy"] == "non_blocking_reject"
    assert report["total_requests"] == 3
    assert report["completed_requests"] == 1
    assert report["failed_requests"] == 1
    assert report["budget_denials"] == 2
    assert report["query_duration_ms"] == {
        "count": 2,
        "total": 16.0,
        "mean": 8.0,
        "max": 12.5,
    }
    assert "question" not in report
    assert "principal_id" not in report


def test_tenant_runtime_metrics_rejects_unbalanced_completion() -> None:
    metrics = TenantRuntimeMetrics("tenant-a")
    with pytest.raises(RuntimeError, match="unbalanced"):
        metrics.finish_request("completed", 1.0)


def test_process_metrics_have_stable_redacted_schema() -> None:
    report = collect_process_metrics()

    assert report["schema_version"] == 1
    assert report["scope"] == "process"
    assert report["cpu_time_seconds"]["status"] == "measured"
    assert report["cpu_percent"]["status"] == "unavailable"
    assert report["runtime"]["python_version"]["status"] == "measured"
    assert report["runtime"]["image_digest"]["status"] in {"measured", "unavailable"}
    assert report["rss_current_bytes"]["status"] in {"measured", "unavailable"}
    assert report["rss_peak_bytes"]["status"] in {"measured", "unavailable"}
    assert report["thread_count"]["status"] == "measured" or (
        report["thread_count"]["status"] == "unavailable"
    )
    assert report["process_count"]["status"] in {"measured", "unavailable"}
    assert report["container_limits"]["cpu_limit_cores"]["status"] in {
        "measured", "unavailable"
    }
    if runtime_metrics.sys.platform == "linux":
        assert report["rss_current_bytes"]["status"] == "measured"
        assert report["rss_peak_bytes"]["status"] == "measured"
        assert report["thread_count"]["status"] == "measured"
        assert report["process_count"]["status"] == "measured"
    assert "command_line" not in report
    assert "environment" not in report


def test_non_linux_process_metrics_degrade_without_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime_metrics.sys, "platform", "darwin")
    report = collect_process_metrics()

    assert report["rss_current_bytes"]["status"] == "unavailable"
    assert report["process_count"]["status"] == "unavailable"
    assert report["thread_count"]["status"] == "measured"
