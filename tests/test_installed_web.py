from __future__ import annotations

import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from d2d.api import create_server
from d2d.application import build_service
from d2d.demo import create_demo_catalog


def test_installed_browser_shell_is_public_but_api_remains_authenticated(
    tmp_path: Path,
) -> None:
    token = "test-token-" + ("x" * 32)
    catalog = create_demo_catalog(tmp_path / "catalog.duckdb")
    service = build_service(
        catalog_path=str(catalog),
        evidence_path=str(tmp_path / "evidence.sqlite"),
        history_path=str(tmp_path / "history.sqlite"),
        trace_path=str(tmp_path / "traces.sqlite"),
    )
    server = create_server(service, host="127.0.0.1", port=0, bearer_token=token)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urlopen(base + "/", timeout=5) as response:
            html = response.read().decode("utf-8")
            assert response.status == 200
            assert response.headers.get_content_type() == "text/html"
            assert response.headers["Cache-Control"] == "no-cache"
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            assert "default-src 'self'" in response.headers["Content-Security-Policy"]
            assert "api-token" in html
            assert "Authorization" in html
            assert "localStorage" not in html
            assert "sessionStorage" not in html
            assert "document.cookie" not in html

        try:
            urlopen(base + "/v1/schema", timeout=5)
        except HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError("API data route must require the bearer token")

        request = Request(
            base + "/v1/schema",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urlopen(request, timeout=5) as response:
            assert response.status == 200

        try:
            urlopen(
                Request(
                    base + "/%2e%2e/%2e%2e/pyproject.toml",
                    headers={"Authorization": f"Bearer {token}"},
                ),
                timeout=5,
            )
        except HTTPError as exc:
            assert exc.code == 404
        else:
            raise AssertionError("encoded traversal must not expose repository files")

        request = Request(base + "/", method="PUT")
        try:
            urlopen(request, timeout=5)
        except HTTPError as exc:
            assert exc.code == 405
            assert exc.headers["Allow"] == "GET, POST"
        else:
            raise AssertionError("unsupported methods must be rejected")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        service.close()


def test_browser_asset_is_part_of_installed_package() -> None:
    import d2d.api

    asset = Path(d2d.api.__file__).with_name("web") / "index.html"
    assert asset.is_file()
    assert "Data-to-Decision Copilot" in asset.read_text(encoding="utf-8")
