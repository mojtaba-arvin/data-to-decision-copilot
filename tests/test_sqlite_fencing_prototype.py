from __future__ import annotations

import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest


def _initialize(path: Path) -> None:
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE tenant_fence (
                tenant_id TEXT PRIMARY KEY,
                generation INTEGER NOT NULL CHECK (generation > 0)
            );
            CREATE TABLE durable_mutation (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                owner TEXT NOT NULL,
                generation INTEGER NOT NULL
            );
            INSERT INTO tenant_fence(tenant_id, generation)
            VALUES ('tenant-a', 1);
            """
        )


def _advance_owner(path: Path, owner: str, generation: int) -> None:
    """Prototype: advance the fence and write in the same SQLite transaction."""
    with sqlite3.connect(path, isolation_level=None, timeout=5) as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            "SELECT generation FROM tenant_fence WHERE tenant_id = ?",
            ("tenant-a",),
        ).fetchone()
        assert current is not None
        if generation <= int(current[0]):
            connection.execute("ROLLBACK")
            raise ValueError("generation must increase monotonically")
        connection.execute(
            "UPDATE tenant_fence SET generation = ? WHERE tenant_id = ?",
            (generation, "tenant-a"),
        )
        connection.execute(
            "INSERT INTO durable_mutation(owner, generation) VALUES (?, ?)",
            (owner, generation),
        )
        connection.execute("COMMIT")


def test_stale_independent_process_is_rejected_after_new_generation_commits(
    tmp_path: Path,
) -> None:
    """A paused generation-1 owner cannot append after generation 2 is accepted."""
    database = tmp_path / "fenced.sqlite"
    ready = tmp_path / "stale-owner-ready"
    resume = tmp_path / "resume-stale-owner"
    result = tmp_path / "stale-owner-result"
    _initialize(database)

    stale_script = """
import sqlite3
import sys
import time
from pathlib import Path

database, ready, resume, result = map(Path, sys.argv[1:])
Path(ready).touch()
deadline = time.monotonic() + 10
while not resume.exists() and time.monotonic() < deadline:
    time.sleep(0.01)
if not resume.exists():
    raise SystemExit("timed out waiting to resume stale owner")
with sqlite3.connect(database, isolation_level=None, timeout=5) as connection:
    connection.execute("BEGIN IMMEDIATE")
    row = connection.execute(
        "SELECT generation FROM tenant_fence WHERE tenant_id = ?",
        ("tenant-a",),
    ).fetchone()
    if row is None or int(row[0]) != 1:
        connection.execute("ROLLBACK")
        Path(result).write_text("rejected", encoding="utf-8")
    else:
        connection.execute(
            "INSERT INTO durable_mutation(owner, generation) VALUES (?, ?)",
            ("stale-owner", 1),
        )
        connection.execute("COMMIT")
        Path(result).write_text("committed", encoding="utf-8")
"""

    process = subprocess.Popen(
        [sys.executable, "-c", stale_script, str(database), str(ready), str(resume), str(result)]
    )
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists(), "stale process did not reach its pause point"

        # New ownership is durably accepted before the stale process resumes.
        _advance_owner(database, "new-owner", 2)
        resume.touch()

        assert process.wait(timeout=10) == 0
        assert result.read_text(encoding="utf-8") == "rejected"
        with sqlite3.connect(database) as connection:
            rows = connection.execute(
                "SELECT owner, generation FROM durable_mutation ORDER BY sequence"
            ).fetchall()
            current = connection.execute(
                "SELECT generation FROM tenant_fence WHERE tenant_id = ?",
                ("tenant-a",),
            ).fetchone()
        assert rows == [("new-owner", 2)]
        assert current == (2,)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_fence_generation_cannot_be_reused_or_moved_back(tmp_path: Path) -> None:
    database = tmp_path / "fenced.sqlite"
    _initialize(database)
    _advance_owner(database, "new-owner", 2)

    with pytest.raises(ValueError, match="increase monotonically"):
        _advance_owner(database, "stale-owner", 1)
    with pytest.raises(ValueError, match="increase monotonically"):
        _advance_owner(database, "same-generation-owner", 2)

    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT generation FROM tenant_fence WHERE tenant_id = ?",
            ("tenant-a",),
        ).fetchone() == (2,)
        assert connection.execute(
            "SELECT owner, generation FROM durable_mutation"
        ).fetchall() == [("new-owner", 2)]



def test_new_generation_cannot_advance_while_stale_write_transaction_holds_lock(
    tmp_path: Path,
) -> None:
    """SQLite serializes a held stale write before a newer generation can commit."""
    database = tmp_path / "serialized.sqlite"
    stale_ready = tmp_path / "stale-ready"
    resume_stale = tmp_path / "resume-stale"
    stale_result = tmp_path / "stale-result"
    new_owner_started = tmp_path / "new-owner-started"
    new_owner_result = tmp_path / "new-owner-result"
    _initialize(database)

    stale_script = """
import sqlite3
import sys
import time
from pathlib import Path

database, ready, resume, result = map(Path, sys.argv[1:])
with sqlite3.connect(database, isolation_level=None, timeout=5) as connection:
    connection.execute("BEGIN IMMEDIATE")
    row = connection.execute(
        "SELECT generation FROM tenant_fence WHERE tenant_id = ?",
        ("tenant-a",),
    ).fetchone()
    if row is None or int(row[0]) != 1:
        raise SystemExit("unexpected initial generation")
    ready.touch()
    deadline = time.monotonic() + 10
    while not resume.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not resume.exists():
        raise SystemExit("timed out waiting to resume stale owner")
    connection.execute(
        "INSERT INTO durable_mutation(owner, generation) VALUES (?, ?)",
        ("stale-owner", 1),
    )
    connection.execute("COMMIT")
    result.write_text("committed", encoding="utf-8")
"""

    new_owner_script = """
import sqlite3
import sys
from pathlib import Path

database, started, result = map(Path, sys.argv[1:])
started.touch()
with sqlite3.connect(database, isolation_level=None, timeout=5) as connection:
    connection.execute("BEGIN IMMEDIATE")
    row = connection.execute(
        "SELECT generation FROM tenant_fence WHERE tenant_id = ?",
        ("tenant-a",),
    ).fetchone()
    if row is None or int(row[0]) != 1:
        raise SystemExit("new owner did not observe serialized generation 1")
    connection.execute(
        "UPDATE tenant_fence SET generation = 2 WHERE tenant_id = ?",
        ("tenant-a",),
    )
    connection.execute(
        "INSERT INTO durable_mutation(owner, generation) VALUES (?, ?)",
        ("new-owner", 2),
    )
    connection.execute("COMMIT")
    result.write_text("committed", encoding="utf-8")
"""

    stale = subprocess.Popen(
        [sys.executable, "-c", stale_script, str(database), str(stale_ready),
         str(resume_stale), str(stale_result)]
    )
    new_owner = None
    try:
        deadline = time.monotonic() + 5
        while not stale_ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert stale_ready.exists(), "stale writer did not acquire its transaction"

        new_owner = subprocess.Popen(
            [sys.executable, "-c", new_owner_script, str(database),
             str(new_owner_started), str(new_owner_result)]
        )
        deadline = time.monotonic() + 5
        while not new_owner_started.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert new_owner_started.exists(), "new owner did not start"
        time.sleep(0.1)
        assert not new_owner_result.exists(), (
            "new generation committed while the stale write transaction held the lock"
        )

        resume_stale.touch()
        assert stale.wait(timeout=10) == 0
        assert new_owner.wait(timeout=10) == 0
        assert stale_result.read_text(encoding="utf-8") == "committed"
        assert new_owner_result.read_text(encoding="utf-8") == "committed"

        with sqlite3.connect(database) as connection:
            rows = connection.execute(
                "SELECT owner, generation FROM durable_mutation ORDER BY sequence"
            ).fetchall()
            current = connection.execute(
                "SELECT generation FROM tenant_fence WHERE tenant_id = ?",
                ("tenant-a",),
            ).fetchone()
        assert rows == [("stale-owner", 1), ("new-owner", 2)]
        assert current == (2,)
    finally:
        if stale.poll() is None:
            stale.kill()
            stale.wait(timeout=5)
        if new_owner is not None and new_owner.poll() is None:
            new_owner.kill()
            new_owner.wait(timeout=5)


def test_process_death_rolls_back_uncommitted_fence_and_mutation(
    tmp_path: Path,
) -> None:
    """A killed owner cannot leave a half-committed fence/mutation pair."""
    database = tmp_path / "crash.sqlite"
    ready = tmp_path / "transaction-open"
    _initialize(database)
    writer_script = """
import sqlite3
import sys
import time
from pathlib import Path

database, ready = map(Path, sys.argv[1:])
with sqlite3.connect(database, isolation_level=None, timeout=5) as connection:
    connection.execute("BEGIN IMMEDIATE")
    connection.execute(
        "UPDATE tenant_fence SET generation = 2 WHERE tenant_id = ?",
        ("tenant-a",),
    )
    connection.execute(
        "INSERT INTO durable_mutation(owner, generation) VALUES (?, ?)",
        ("crashed-owner", 2),
    )
    ready.touch()
    time.sleep(30)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", writer_script, str(database), str(ready)]
    )
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists(), "writer did not reach its uncommitted transaction"
        process.kill()
        assert process.wait(timeout=5) < 0

        with sqlite3.connect(database) as connection:
            assert connection.execute(
                "SELECT generation FROM tenant_fence WHERE tenant_id = ?",
                ("tenant-a",),
            ).fetchone() == (1,)
            assert connection.execute(
                "SELECT owner, generation FROM durable_mutation"
            ).fetchall() == []

        _advance_owner(database, "recovered-owner", 2)
        with sqlite3.connect(database) as connection:
            assert connection.execute(
                "SELECT generation FROM tenant_fence WHERE tenant_id = ?",
                ("tenant-a",),
            ).fetchone() == (2,)
            assert connection.execute(
                "SELECT owner, generation FROM durable_mutation"
            ).fetchall() == [("recovered-owner", 2)]
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
