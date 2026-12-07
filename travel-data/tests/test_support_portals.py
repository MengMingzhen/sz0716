"""Three local portals must not replace each other's browser login."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import support_auth


def test_role_portals_keep_separate_sessions(monkeypatch):
    accounts = {
        "traveler": {"id": 1, "username": "traveler", "role": "traveler", "user_id": 11},
        "staff": {"id": 2, "username": "staff", "role": "staff", "user_id": None},
        "operator": {"id": 3, "username": "operator", "role": "ops", "user_id": None},
    }
    saved_password = support_auth.password_hash("demo-password")
    sessions = {}

    def fetch_one(sql, params):
        if "password_hash" in sql:
            account = accounts.get(params[0])
            return {**account, "password_hash": saved_password} if account else None
        account_id = sessions.get(params[0])
        return next((dict(a) for a in accounts.values() if a["id"] == account_id), None)

    def execute(sql, params):
        if sql.startswith("INSERT INTO cs_logins"):
            sessions[params[0]] = params[1]
        elif sql.startswith("DELETE FROM cs_logins"):
            sessions.pop(params[0], None)

    monkeypatch.setattr(support_auth, "fetch_one", fetch_one)
    monkeypatch.setattr(support_auth, "execute", execute)
    app = FastAPI()
    app.include_router(support_auth.router)
    guest = TestClient(app, base_url="http://127.0.0.1:8020")
    dev_guest = TestClient(app, base_url="http://127.0.0.1:5173")
    staff = TestClient(app, base_url="http://127.0.0.1:8010")
    ops = TestClient(app, base_url="http://127.0.0.1:8030")

    assert guest.post("/api/support/login", json={"username": "staff", "password": "demo-password"}).status_code == 403
    assert dev_guest.post("/api/support/login", json={"username": "staff", "password": "demo-password"}).status_code == 403
    assert staff.post("/api/support/login", json={"username": "traveler", "password": "demo-password"}).status_code == 403
    assert ops.post("/api/support/login", json={"username": "staff", "password": "demo-password"}).status_code == 403
    assert guest.post("/api/support/login", json={"username": "traveler", "password": "demo-password"}).status_code == 200
    staff.cookies.update(guest.cookies)
    assert staff.post("/api/support/login", json={"username": "staff", "password": "demo-password"}).status_code == 200
    ops.cookies.update(staff.cookies)
    assert ops.post("/api/support/login", json={"username": "operator", "password": "demo-password"}).status_code == 200
    staff.cookies.update(ops.cookies)
    guest.cookies.update(ops.cookies)
    guest.cookies.update(staff.cookies)
    assert guest.get("/api/support/me").json()["role"] == "traveler"
    assert staff.get("/api/support/me").json()["role"] == "staff"
    assert ops.get("/api/support/me").json()["role"] == "ops"
    assert guest.post("/api/support/logout").status_code == 200
    assert guest.get("/api/support/me").status_code == 401
    assert staff.get("/api/support/me").json()["role"] == "staff"
    assert ops.get("/api/support/me").json()["role"] == "ops"


def test_frontend_shell_revalidates_after_rebuild():
    from app.support_main import app
    client = TestClient(app)
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


def test_readiness_reports_unavailable_database(monkeypatch):
    from pymysql import OperationalError
    from app import support_main
    def unavailable(*args):
        raise OperationalError(2003, "test database unavailable")
    monkeypatch.setattr(support_main, "fetch_one", unavailable)
    client = TestClient(support_main.app)
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/ready").status_code == 503

