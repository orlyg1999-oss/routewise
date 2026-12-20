"""Login, roles and route ownership."""
import os
import tempfile

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from app import geocode  # noqa: E402
from app.auth import hash_password, verify_password  # noqa: E402
from app.main import app  # noqa: E402
from scripts.make_synthetic import main as make_file  # noqa: E402
from tests.auth_helpers import MANAGER, SURVEYOR_PASSWORD, as_manager, make_surveyor_user  # noqa: E402

geocode.geocode = lambda a: None


def test_passwords_are_hashed():
    h = hash_password("correct horse")
    assert "correct horse" not in h
    assert verify_password("correct horse", h) and not verify_password("wrong", h)
    assert not verify_password("x", "garbage")


def test_everything_needs_login():
    c = as_manager(TestClient(app))
    c.post("/api/auth/logout")
    for path in ("/api/rounds", "/api/surveyors", "/api/users", "/api/auth/me", "/api/surveyor/1/routes", "/api/routes/1"):
        assert c.get(path).status_code == 401, path


def test_setup_only_once_and_bad_login():
    c = as_manager(TestClient(app))
    assert c.post("/api/auth/setup", json={**MANAGER, "username": "intruder"}).status_code == 409
    assert c.post("/api/auth/login", json={"username": "manager", "password": "nope"}).status_code == 401
    assert c.post("/api/auth/login", json={"username": "nobody", "password": "nope"}).status_code == 401
    assert c.post("/api/auth/login", json={"username": "MANAGER", "password": MANAGER["password"]}).status_code == 200


def test_surveyor_sees_only_own_routes():
    mgr = as_manager(TestClient(app))
    # surveyor users must point at one existing field surveyor, once
    bad = {"username": "x", "full_name": "x", "password": SURVEYOR_PASSWORD, "role": "surveyor"}
    assert mgr.post("/api/users", json=bad).status_code == 400
    assert mgr.post("/api/users", json={**bad, "surveyor_id": 999}).status_code == 400
    assert mgr.post("/api/users", json={**bad, "password": "123", "surveyor_id": 2}).status_code == 400
    make_surveyor_user(mgr, "s2", 2)
    make_surveyor_user(mgr, "s3", 3)
    assert mgr.post("/api/users", json={**bad, "surveyor_id": 2}).status_code == 409

    path = os.path.join(tempfile.mkdtemp(), "p.xlsx")
    make_file(path)
    with open(path, "rb") as f:
        rnd = mgr.post("/api/rounds", data={"name": "הרשאות"}, files={"file": ("p.xlsx", f.read())}).json()
    rid = rnd["id"]
    hoods = [h["neighborhood"] for h in rnd["neighborhoods"]][:2]
    mgr.put(f"/api/rounds/{rid}/assignments", json={hoods[0]: 2, hoods[1]: 3})
    assert mgr.post(f"/api/rounds/{rid}/approve").json()["status"] == "approved"

    s2, s3 = TestClient(app), TestClient(app)
    assert s2.post("/api/auth/login", json={"username": "s2", "password": SURVEYOR_PASSWORD}).status_code == 200
    assert s3.post("/api/auth/login", json={"username": "s3", "password": SURVEYOR_PASSWORD}).status_code == 200

    # no manager screens
    for path in ("/api/rounds", "/api/users", f"/api/rounds/{rid}/live"):
        assert s2.get(path).status_code == 403, path

    # own routes only
    assert s2.get("/api/surveyor/3/routes").status_code == 403
    r2 = [r for r in s2.get("/api/surveyor/2/routes").json()["routes"] if r["round_id"] == rid][0]["id"]
    r3 = [r for r in s3.get("/api/surveyor/3/routes").json()["routes"] if r["round_id"] == rid][0]["id"]
    assert s2.post(f"/api/routes/{r3}/open", json={"lat": 0, "lon": 0}).status_code == 403
    route3 = s3.post(f"/api/routes/{r3}/open", json={"lat": 0, "lon": 0}).json()
    pid = route3["stops"][0]["property_id"]
    assert s2.get(f"/api/routes/{r3}").status_code == 403
    assert s2.post(f"/api/routes/{r3}/stops/{pid}", json={"action": "done"}).status_code == 403
    assert s3.post(f"/api/routes/{r3}/stops/{pid}", json={"action": "done"}).status_code == 200
    assert s2.post(f"/api/routes/{r2}/open", json={"lat": 0, "lon": 0}).status_code == 200

    # managers can see any route
    assert mgr.get(f"/api/routes/{r3}").status_code == 200

    # blocking logs the user out and stops new logins
    uid = next(u["id"] for u in mgr.get("/api/users").json() if u["username"] == "s3")
    assert mgr.patch(f"/api/users/{uid}", json={"active": False}).status_code == 200
    assert s3.get("/api/surveyor/3/routes").status_code == 401
    assert s3.post("/api/auth/login", json={"username": "s3", "password": SURVEYOR_PASSWORD}).status_code == 401
    mgr.patch(f"/api/users/{uid}", json={"active": True})

    me = mgr.get("/api/auth/me").json()["id"]
    assert mgr.patch(f"/api/users/{me}", json={"active": False}).status_code == 400
