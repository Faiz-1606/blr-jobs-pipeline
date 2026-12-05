"""Landing-zone tests.

The properties being pinned here are the ones the rest of the project assumes:
raw is immutable, a re-run cannot clobber a previous one, and the recorded hash
identifies what the SERVER sent rather than how we happened to compress it.
"""

from __future__ import annotations

import gzip
import json
from datetime import UTC, datetime

from jobpipe.storage import LocalRawStore, RunManifest, new_run_id, sha256_hex

FETCHED_AT = datetime(2026, 12, 4, 6, 17, tzinfo=UTC)
BODY = b'{"jobs": [{"id": 1, "title": "Data Engineer"}], "meta": {"total": 1}}'


def make_store(tmp_path) -> LocalRawStore:
    return LocalRawStore(tmp_path / "raw")


def write(store, run_id, content=BODY, page=1):
    return store.write_page(
        source="greenhouse",
        company_id="groww",
        dt="2026-12-04",
        run_id=run_id,
        page_index=page,
        content=content,
        url="https://boards-api.greenhouse.io/v1/boards/groww/jobs?content=true",
        fetched_at=FETCHED_AT,
        http_status=200,
    )


# -- run ids -----------------------------------------------------------------


def test_run_id_is_sortable_and_unique():
    ids = [new_run_id(datetime(2026, 12, 4, 6, 17, 0, tzinfo=UTC)) for _ in range(200)]
    assert len(set(ids)) == 200, "collision within the same second"
    assert all(i.startswith("20261204T061700Z-") for i in ids)
    # Timestamp-first means lexical order is chronological order.
    later = new_run_id(datetime(2026, 12, 5, 0, 0, 0, tzinfo=UTC))
    assert later > ids[0]


def test_run_id_is_short_enough_for_windows_paths():
    # Raw paths nest 5 levels deep; Windows still caps at 260 characters.
    assert len(new_run_id()) <= 24


# -- layout ------------------------------------------------------------------


def test_run_dir_uses_hive_partitioning(tmp_path):
    store = make_store(tmp_path)
    d = store.run_dir("greenhouse", "groww", "2026-12-04", "RID")
    parts = d.relative_to(store.root).parts
    assert parts == ("source=greenhouse", "company=groww", "dt=2026-12-04", "run_id=RID")


def test_page_is_gzipped_and_round_trips(tmp_path):
    store = make_store(tmp_path)
    rec = write(store, "RID")
    path = store.run_dir("greenhouse", "groww", "2026-12-04", "RID") / rec.file
    assert path.name == "page-0001.json.gz"
    assert gzip.decompress(path.read_bytes()) == BODY
    assert rec.bytes_raw == len(BODY)
    assert rec.bytes_stored == path.stat().st_size


def test_sha256_is_of_the_raw_bytes_not_the_gzip(tmp_path):
    """Hashing the gzip would make the digest a property of our compression
    level, so the same server response would hash differently if we ever tuned
    it. The hash has to identify what the server sent."""
    store = make_store(tmp_path)
    rec = write(store, "RID")
    path = store.run_dir("greenhouse", "groww", "2026-12-04", "RID") / rec.file
    assert rec.sha256 == sha256_hex(BODY)
    assert rec.sha256 != sha256_hex(path.read_bytes())


def test_stored_bytes_are_deterministic(tmp_path):
    """gzip writes an mtime into its header by default, which would make two
    byte-identical responses produce two different files. mtime=0 fixes that, and
    it is what lets the loader treat the file as content-addressed."""
    a = make_store(tmp_path / "a")
    b = make_store(tmp_path / "b")
    write(a, "RID")
    write(b, "RID")
    pa = a.run_dir("greenhouse", "groww", "2026-12-04", "RID") / "page-0001.json.gz"
    pb = b.run_dir("greenhouse", "groww", "2026-12-04", "RID") / "page-0001.json.gz"
    assert pa.read_bytes() == pb.read_bytes()


# -- immutability / idempotency ---------------------------------------------


def test_two_runs_of_the_same_date_land_side_by_side(tmp_path):
    """Re-running a date must not overwrite the earlier attempt. This is the
    raw-layer half of idempotency: both runs are preserved, and the loader
    decides which to use by run_id."""
    store = make_store(tmp_path)
    write(store, "RUN-A")
    write(store, "RUN-B", content=b'{"jobs": [], "meta": {"total": 0}}')
    day = store.root / "source=greenhouse" / "company=groww" / "dt=2026-12-04"
    assert sorted(p.name for p in day.iterdir()) == ["run_id=RUN-A", "run_id=RUN-B"]
    assert gzip.decompress((day / "run_id=RUN-A" / "page-0001.json.gz").read_bytes()) == BODY


def test_rewriting_the_same_run_is_byte_identical(tmp_path):
    store = make_store(tmp_path)
    first = write(store, "RID")
    second = write(store, "RID")
    assert first.sha256 == second.sha256
    assert first.bytes_stored == second.bytes_stored


def test_no_temp_files_are_left_behind(tmp_path):
    """Writes go through a temp file + atomic rename so a crash mid-write cannot
    leave a truncated file that still looks like a valid raw page."""
    store = make_store(tmp_path)
    write(store, "RID")
    store.write_manifest(
        RunManifest(
            run_id="RID",
            source="greenhouse",
            company_id="groww",
            board_token="groww",
            dt="2026-12-04",
            parser_version="greenhouse/1",
        )
    )
    assert not list(store.root.rglob("*.tmp"))


# -- manifest ----------------------------------------------------------------


def test_manifest_records_what_the_brief_requires(tmp_path):
    store = make_store(tmp_path)
    rec = write(store, "RID")
    path = store.write_manifest(
        RunManifest(
            run_id="RID",
            source="greenhouse",
            company_id="groww",
            board_token="groww",
            dt="2026-12-04",
            parser_version="greenhouse/1",
            pages=[rec],
        )
    )
    m = json.loads(path.read_text(encoding="utf-8"))
    assert path.name == "_manifest.json"
    assert m["parser_version"] == "greenhouse/1"
    assert m["run_id"] == "RID"
    page = m["pages"][0]
    for key in ("url", "fetched_at", "http_status", "bytes_raw", "sha256"):
        assert page[key] is not None, key


def test_manifest_with_no_pages_is_still_written(tmp_path):
    """An empty manifest is the evidence that we tried and failed, as distinct
    from never having run at all. Close detection needs that distinction."""
    store = make_store(tmp_path)
    path = store.write_manifest(
        RunManifest(
            run_id="RID",
            source="lever",
            company_id="meesho",
            board_token="meesho",
            dt="2026-12-04",
            parser_version="lever/1",
        )
    )
    assert json.loads(path.read_text(encoding="utf-8"))["pages"] == []
