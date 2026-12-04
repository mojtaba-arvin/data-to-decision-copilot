from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import duckdb


def _module():
    path = Path(__file__).parents[1] / "benchmarks" / "chinook_public.py"
    spec = importlib.util.spec_from_file_location("d2d_chinook_public", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_chinook_importer_copies_tables_and_values(tmp_path: Path) -> None:
    source = tmp_path / "source.sqlite"
    connection = sqlite3.connect(source)
    connection.executescript(
        """
        CREATE TABLE Customer (CustomerId INTEGER, Name NVARCHAR(40));
        INSERT INTO Customer VALUES (1, 'Ada'), (2, 'Grace');
        CREATE TABLE Invoice (InvoiceId INTEGER, Total NUMERIC(10,2));
        INSERT INTO Invoice VALUES (10, 12.50), (11, 3.25);
        """
    )
    connection.close()

    target = tmp_path / "nested" / "target.duckdb"
    counts = _module().import_sqlite_to_duckdb(source, target)

    assert counts == {"Customer": 2, "Invoice": 2}
    database = duckdb.connect(str(target), read_only=True)
    try:
        assert database.execute(
            'SELECT "Name" FROM "Customer" ORDER BY "CustomerId"'
        ).fetchall() == [("Ada",), ("Grace",)]
        assert database.execute(
            'SELECT SUM("Total") FROM "Invoice"'
        ).fetchone() == (15.75,)
    finally:
        database.close()


def test_chinook_importer_requires_existing_source(tmp_path: Path) -> None:
    import pytest

    with pytest.raises(FileNotFoundError):
        _module().import_sqlite_to_duckdb(tmp_path / "missing.sqlite", tmp_path / "out.duckdb")
