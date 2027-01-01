"""Address lookup keeps to one request per second, also when two files are uploaded together."""
import importlib.util
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from app import main  # noqa: E402, F401  (creates the tables)
from app import geocode as _installed  # noqa: E402


def _fresh_geocode():
    """A separate copy of the module: other test files replace `geocode.geocode` with a stub."""
    spec = importlib.util.spec_from_file_location("app.geocode_under_test", _installed.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_parallel_uploads_share_one_geocoding_request_per_second(monkeypatch):
    geocode = _fresh_geocode()
    clock = [1000.0]
    calls = []
    monkeypatch.setattr(geocode.time, "time", lambda: clock[0])
    monkeypatch.setattr(geocode.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(geocode, "_last_call", [0.0])

    def get(*args, **kwargs):
        calls.append(geocode._last_call[0])
        raise OSError("no network in tests")

    monkeypatch.setattr(geocode.httpx, "get", get)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(geocode.geocode, [f"כתובת שלא קיימת {i}" for i in range(4)]))
    assert clock[0] >= 1003.0 and len(calls) == 4
