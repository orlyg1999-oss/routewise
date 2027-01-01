"""Upload limits: a file that is too big gets a clear answer at once, before any row is processed."""
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import geocode  # noqa: E402
from app.ingest import MAX_GEOCODE_ROWS, MAX_ROWS, MAX_UPLOAD_MB, check_limits  # noqa: E402
from app.main import app  # noqa: E402
from tests.auth_helpers import as_manager  # noqa: E402

H = ["מזהה נכס", "כתובת", "שכונה", "lat", "lon", "חוב"]


def rows(n, with_location=True):
    return [[f"P{i}", f"עזה {i}", "רחביה", 31.77 if with_location else None, 35.21 if with_location else None, 100]
            for i in range(n)]


def csv_bytes(data):
    lines = [",".join(H)] + [",".join("" if v is None else str(v) for v in r) for r in data]
    return "\n".join(lines).encode("utf-8")


def test_limits_allow_files_at_the_limit():
    check_limits(H, rows(MAX_ROWS))
    check_limits(H, rows(MAX_ROWS - MAX_GEOCODE_ROWS) + rows(MAX_GEOCODE_ROWS, with_location=False))


def test_too_many_rows():
    with pytest.raises(ValueError, match="שורות"):
        check_limits(H, rows(MAX_ROWS + 1))


def test_too_many_rows_without_location():
    with pytest.raises(ValueError, match="lat"):
        check_limits(H, rows(MAX_GEOCODE_ROWS + 1, with_location=False))
    # no lat/lon columns at all: every row would need geocoding
    with pytest.raises(ValueError, match="lat"):
        check_limits(["כתובת", "שכונה", "חוב"], [[f"עזה {i}", "רחביה", 1] for i in range(MAX_GEOCODE_ROWS + 1)])
    # a non-numeric coordinate counts as missing
    bad = rows(MAX_GEOCODE_ROWS + 1)
    for r in bad:
        r[3] = "לא ידוע"
    with pytest.raises(ValueError, match="lat"):
        check_limits(H, bad)


def test_api_refuses_big_files_without_geocoding(monkeypatch):
    calls = []
    monkeypatch.setattr(geocode, "geocode", lambda a: calls.append(a))
    c = as_manager(TestClient(app))
    limits = c.get("/api/upload-limits").json()
    assert limits == {"max_mb": MAX_UPLOAD_MB, "max_rows": MAX_ROWS, "max_geocode_rows": MAX_GEOCODE_ROWS}

    huge = b"x" * (MAX_UPLOAD_MB * 1024 * 1024 + 1)
    r = c.post("/api/rounds", data={"name": "גדול"}, files={"file": ("big.csv", huge)})
    assert r.status_code == 413 and f"{MAX_UPLOAD_MB}MB" in r.json()["detail"]

    r = c.post("/api/rounds", data={"name": "ארוך"}, files={"file": ("long.csv", csv_bytes(rows(MAX_ROWS + 1)))})
    assert r.status_code == 400 and str(MAX_ROWS) in r.json()["detail"].replace(",", "")

    no_loc = csv_bytes(rows(MAX_GEOCODE_ROWS + 1, with_location=False))
    r = c.post("/api/rounds", data={"name": "בלי מיקום"}, files={"file": ("noloc.csv", no_loc)})
    assert r.status_code == 400 and "lat" in r.json()["detail"]
    assert calls == []  # refused before a single address was geocoded

    rounds_before = len(c.get("/api/rounds").json())
    r = c.post("/api/rounds", data={"name": "תקין"}, files={"file": ("ok.csv", csv_bytes(rows(20)))})
    assert r.status_code == 200, r.text
    assert len(c.get("/api/rounds").json()) == rounds_before + 1


def test_csv_with_a_huge_cell_is_a_clear_400():
    """A cell over csv.field_size_limit() (131,072 characters) used to crash with a 500."""
    c = as_manager(TestClient(app))
    content = ("כתובת,שכונה,חוב\n\"" + "x" * 140_000 + "\",רחביה,1\n").encode("utf-8")
    assert len(content) < MAX_UPLOAD_MB * 1024 * 1024  # under the size limit, so read_table is what refuses it
    r = c.post("/api/rounds", data={"name": "תא ארוך"}, files={"file": ("long-cell.csv", content)})
    assert r.status_code == 400, r.text
    assert "CSV" in r.json()["detail"] and "ארוך" in r.json()["detail"]


def test_upload_limits_need_manager():
    c = TestClient(app)
    assert c.get("/api/upload-limits").status_code == 401


def test_other_requests_are_answered_while_a_file_is_geocoded(monkeypatch):
    """Geocoding used to run on the server's event loop, so everybody waited for one upload."""
    started, finish = threading.Event(), threading.Event()

    def slow(address):
        started.set()
        finish.wait(10)
        return 31.77, 35.21

    monkeypatch.setattr(geocode, "geocode", slow)
    with TestClient(app) as c:  # one event loop for both requests, like the real server
        as_manager(c)
        with ThreadPoolExecutor(2) as pool:
            upload = pool.submit(c.post, "/api/rounds", data={"name": "איטי"},
                                 files={"file": ("slow.csv", csv_bytes(rows(1, with_location=False)))})
            assert started.wait(5)
            try:
                assert pool.submit(c.get, "/health").result(timeout=3).status_code == 200
                assert not upload.done()
            finally:
                finish.set()
            assert upload.result(timeout=10).status_code == 200
