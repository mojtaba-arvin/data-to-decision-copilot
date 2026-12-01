from __future__ import annotations

import os
import socket
import subprocess
import tempfile
from pathlib import Path

import duckdb

from d2d.core.isolated_query_executor import IsolatedDuckDBQueryExecutor


def _probe(image: str, arguments: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "run", "--rm", "--network=none", "--read-only",
         "--user", "65534:65534", "--cap-drop=ALL",
         "--security-opt=no-new-privileges:true", "--entrypoint", "python",
         image, "-c", *arguments],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def main() -> None:
    image = os.environ.get("D2D_SANDBOX_IMAGE", "")
    if not image.startswith("sha256:") or len(image) != 71:
        raise RuntimeError("D2D_SANDBOX_IMAGE must contain the immutable local image ID")
    with tempfile.TemporaryDirectory(prefix="d2d-sandbox-smoke-") as directory:
        root = Path(directory)
        root.chmod(0o755)
        catalog = root / "catalog.duckdb"
        connection = duckdb.connect(str(catalog))
        connection.execute("CREATE TABLE facts (value INTEGER)")
        connection.execute("INSERT INTO facts VALUES (42)")
        connection.close()
        catalog.chmod(0o444)

        executor = IsolatedDuckDBQueryExecutor(catalog, container_image=image)
        import asyncio

        result = asyncio.run(executor.execute("SELECT value FROM facts"))
        assert result.columns == ("value",)
        assert result.rows == ((42,),)

        secret = Path(tempfile.gettempdir()) / f"d2d-sandbox-secret-{os.getpid()}.txt"
        secret.write_text("host-only secret", encoding="utf-8")
        try:
            file_probe = _probe(image, [f"from pathlib import Path; Path({str(secret)!r}).read_text()"])
            assert file_probe.returncode != 0, "container unexpectedly read an unrelated host file"
        finally:
            secret.unlink(missing_ok=True)

        network_probe = _probe(
            image,
            ["import socket; socket.create_connection(('1.1.1.1', 443), timeout=2)"],
        )
        assert network_probe.returncode != 0, "container unexpectedly reached the public network"

    print("PASS: Docker worker query, exact read-only catalog mount, host-file denial, and network denial")


if __name__ == "__main__":
    main()