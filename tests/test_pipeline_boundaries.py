import duckdb
import pytest

from src import ingest_311 as ingest, transform_311 as transform


def test_pagination_caps_last_request(monkeypatch):
    calls = []

    def page(limit, offset):
        calls.append((limit, offset))
        return [{"unique_key": str(idx)} for idx in range(offset, offset + limit)]

    monkeypatch.setattr(ingest, "fetch_chunk", page)
    assert len(ingest.collect_records(3, 2)) == 3
    assert calls == [(2, 0), (1, 2)]


@pytest.mark.parametrize("page", [{"error": True}, [{}], [None], [{"unique_key": " "}], []])
def test_invalid_pages_are_never_saved(tmp_path, monkeypatch, page):
    monkeypatch.setattr(ingest, "RAW_DIR", tmp_path / "raw")
    monkeypatch.setattr(ingest, "fetch_chunk", lambda *_: page)
    with pytest.raises((ValueError, RuntimeError)):
        ingest.ingest(1, 1)
    assert not ingest.RAW_DIR.exists()


def test_failed_table_rebuild_rolls_back(tmp_path, monkeypatch):
    first, second = tmp_path / "bronze.sql", tmp_path / "silver.sql"
    first.write_text("CREATE OR REPLACE TABLE bronze AS SELECT 2 AS id")
    second.write_text("SELECT * FROM missing_table")
    monkeypatch.setattr(transform, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(transform, "SQL_FILES", [first, second])
    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE bronze AS SELECT 1 AS id")
        with pytest.raises(duckdb.Error):
            transform.rebuild_tables(connection)
        assert connection.execute("SELECT * FROM bronze").fetchone() == (1,)
        second.write_text("CREATE TABLE silver AS SELECT * FROM bronze")
        transform.rebuild_tables(connection)
        assert connection.execute("SELECT * FROM silver").fetchone() == (2,)


def test_failed_parquet_write_preserves_previous_sample(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(ingest, "RAW_DIR", tmp_path)
    monkeypatch.setattr(ingest, "fetch_chunk", lambda *_: [{"unique_key": "sample"}])
    previous = tmp_path / "nyc_311_raw.parquet"
    previous.write_bytes(b"previous")

    def fail(self, path, **kwargs):
        path.write_bytes(b"partial")
        raise OSError("interrupted")

    monkeypatch.setattr(ingest.pd.DataFrame, "to_parquet", fail)
    with pytest.raises(OSError):
        ingest.ingest(1, 1)
    assert previous.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [previous]
