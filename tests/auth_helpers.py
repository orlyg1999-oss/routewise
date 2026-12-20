"""Log a TestClient in, creating the first manager if the test database has no users yet."""
MANAGER = {"username": "manager", "full_name": "מנהלת בדיקה", "password": "manager-pass-1"}
SURVEYOR_PASSWORD = "surveyor-pass-1"


def as_manager(client):
    if client.get("/api/auth/status").json()["setup_needed"]:
        assert client.post("/api/auth/setup", json=MANAGER).status_code == 200
    r = client.post("/api/auth/login", json={"username": MANAGER["username"], "password": MANAGER["password"]})
    assert r.status_code == 200, r.text
    return client


def make_surveyor_user(manager_client, username, surveyor_id):
    r = manager_client.post("/api/users", json={"username": username, "full_name": username,
                                                "password": SURVEYOR_PASSWORD, "role": "surveyor",
                                                "surveyor_id": surveyor_id})
    assert r.status_code in (200, 409), r.text
