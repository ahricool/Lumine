from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from types import SimpleNamespace

import jwt
import psycopg
import pytest
from alembic import command
from fastapi.testclient import TestClient
from PIL import Image

from lumine import auth, users
from lumine.api import create_app
from lumine.store import Store

AUTH = "/api/v1/auth"
HEADERS = {"X-Lumine": "agent"}
PASSWORD = "fixture-only"
TASK = {"title": "private", "goal": "test", "criteria": "test"}


@pytest.fixture
def admin(dsn):
    with psycopg.connect(dsn) as db:
        email, role, name, password = db.execute(
            "SELECT email, role, username, password_hash FROM users"
        ).fetchone()
    assert (name, role, password) == ("Ahri", "admin", None)
    return {"email": email.upper(), "password": PASSWORD}


@pytest.fixture
def client(dsn, monkeypatch):
    monkeypatch.setenv("LUMINE_PROVIDER", "api")
    monkeypatch.setenv("LUMINE_API_KEY", "fixture")
    monkeypatch.setenv("LUMINE_BASE_URL", "http://127.0.0.1:1/v1")
    with TestClient(
        create_app(dsn), headers=HEADERS, base_url="https://testserver"
    ) as client:
        yield client


def sign_in(client, credentials):
    with client.app.state.store.connect() as db:
        db.execute(
            "UPDATE users SET password_hash=%s WHERE email=%s AND password_hash IS NULL",
            (
                users.hash_password(credentials["password"]),
                credentials["email"].lower(),
            ),
        )
    assert not client.get(AUTH + "/status").json()["loggedIn"]
    login = client.post(AUTH + "/login", json=credentials)
    assert login.json() == {"ok": True}
    cookie = login.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    return client.get(AUTH + "/status").json()["user"]


def assert_session_lifetime(client, response):
    claims = jwt.decode(
        response.cookies["session"], client.app.state.sessions.key, algorithms=["HS256"]
    )
    assert claims["exp"] - claims["iat"] == 15 * 86400
    assert "max-age=1296000" in response.headers["set-cookie"].lower()


def test_session_lifetime_on_login_and_password_change(client, admin):
    sign_in(client, admin)
    assert_session_lifetime(client, client.post(AUTH + "/login", json=admin))
    change = {
        "currentPassword": admin["password"],
        "newPassword": "updated",
        "newPasswordConfirm": "updated",
    }
    assert_session_lifetime(client, client.post(AUTH + "/change-password", json=change))


def test_legacy_session_expires_at_15_days(client, admin, monkeypatch):
    sign_in(client, admin)
    key = client.app.state.sessions.key
    claims = jwt.decode(client.cookies["session"], key, algorithms=["HS256"])
    issued = claims["iat"]
    claims["exp"] = issued + 180 * 86400
    legacy = jwt.encode(claims, key, algorithm="HS256")
    client.cookies.clear()
    client.cookies.set("session", legacy)
    now = issued + 15 * 86400 - 1
    monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: now))
    assert client.get(AUTH + "/profile").status_code == 200
    now += 1
    assert client.get(AUTH + "/profile").status_code == 401
    assert not client.get(AUTH + "/status").json()["loggedIn"]


def test_anonymous_tasks(client):
    result = client.post(AUTH + "/login", json={"password": PASSWORD})
    assert result.status_code == 422 and PASSWORD not in result.text
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/tasks").status_code == 401
    assert client.post("/api/tasks", json=TASK).status_code == 401
    assert client.get(AUTH + "/profile").status_code == 401
    assert client.get(AUTH + "/status").json() == {"loggedIn": False, "user": None}
    assert (
        client.post(AUTH + "/lookup", json={"email": "unknown@invalid"}).status_code
        == 401
    )


def test_login_profile_and_password(client, admin, migration):
    lookup = {"email": " " + admin["email"] + " "}
    assert client.post(AUTH + "/lookup", json=lookup).status_code == 403
    assert client.post(AUTH + "/login", json=admin).status_code == 403
    assert (
        client.post(
            AUTH + "/login", json={**admin, "password": "a", "passwordConfirm": "a"}
        ).status_code
        == 403
    )
    user = sign_in(client, admin)
    assert user["role"] == "admin" and user["email"] == admin["email"].lower()
    assert not client.post(AUTH + "/lookup", json=lookup).json()["needsPasswordSetup"]
    assert client.patch(AUTH + "/profile", json={"role": "user"}).status_code == 422
    assert client.patch(AUTH + "/profile", json={"username": " "}).status_code == 422
    result = client.patch(
        AUTH + "/profile", json={"username": " Test ", "gender": "female"}
    ).json()
    assert result == {**user, "username": "Test", "extra": {"gender": "female"}}
    previous = client.cookies.get("session")
    change = {
        "currentPassword": "bad",
        "newPassword": "updated",
        "newPasswordConfirm": "updated",
    }
    assert client.post(AUTH + "/change-password", json=change).status_code == 400
    change["currentPassword"] = PASSWORD
    assert client.post(AUTH + "/change-password", json=change).status_code == 204
    assert client.get(AUTH + "/profile").json() == result
    assert client.post(AUTH + "/logout").status_code == 204
    assert not client.cookies.get("session")
    assert (
        client.get("/api/tasks", headers={"Cookie": "session=" + previous}).status_code
        == 401
    )
    assert client.post(AUTH + "/login", json=admin).status_code == 401
    assert (
        client.post(AUTH + "/login", json={**admin, "password": "updated"}).status_code
        == 200
    )
    with pytest.raises(RuntimeError, match="拒绝删除"):
        command.downgrade(migration, "0001_tasks")


def test_concurrent_first_setup_forbidden(client, admin):
    def setup(pwd):
        return client.post(
            AUTH + "/login", json={**admin, "password": pwd, "passwordConfirm": pwd}
        )

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(setup, ["first-choice", "second-choice"]))
    assert all(r.status_code == 403 for r in results)


def test_limits_failed_logins(client):
    for _ in range(5):
        assert (
            client.post(AUTH + "/lookup", json={"email": "no@example.com"}).status_code
            == 401
        )
    assert (
        client.post(
            AUTH + "/login", json={"email": "no@example.com", "password": "wrong"}
        ).status_code
        == 429
    )


def test_user_isolation_and_avatar(client, admin, dsn, monkeypatch):
    monkeypatch.setattr(users, "Store", lambda: Store(dsn))
    other = {"email": "second@example.org", "password": PASSWORD}
    monkeypatch.setattr(
        "sys.argv",
        ["users", "add_user", "--email", other["email"], "--username", "Two"],
    )
    users.main()
    first = sign_in(client, admin)
    task = client.post("/api/tasks", json=TASK).json()
    assert task["owner_id"] == first["uid"]
    avatar = AUTH + "/avatar"
    assert (
        client.post(
            avatar, files={"file": ("bad.png", b"fake", "image/png")}
        ).status_code
        == 400
    )
    image = BytesIO()
    Image.new("RGB", (400, 200)).save(image, "PNG")
    url = client.post(
        avatar, files={"file": ("test.png", image.getvalue(), "image/png")}
    ).json()["user"]["avatarUrl"]
    read = client.get(url)
    assert Image.open(BytesIO(read.content)).size == (256, 256)
    assert read.headers["content-type"] == "image/webp"
    assert (
        client.get(url, headers={"If-None-Match": read.headers["etag"]}).status_code
        == 304
    )
    client.post(AUTH + "/logout")
    second = sign_in(client, other)
    assert second["role"] == "user"
    assert client.get(url).status_code == 403
    assert client.get("/api/tasks").json()["tasks"] == []
    assert (
        client.get(
            "/api/tasks", headers={"X-Lumine-Uid": str(first["uid"])}
        ).status_code
        == 401
    )
    path = "/api/tasks/" + task["id"]
    assert client.get(path).status_code == 404
    for action in ("/run", "/pause"):
        assert client.post(path + action, json={}).status_code == 404
    assert client.post("/api/tasks", json={**TASK, "owner_id": 1}).status_code == 422
    own = client.post("/api/tasks", json=TASK).json()
    assert own["owner_id"] == second["uid"]
    with pytest.raises(ValueError, match="归属"):
        Store(dsn).save({**task, "owner_id": second["uid"]})
    monkeypatch.setattr(
        "sys.argv", ["users", "set_password", "--email", other["email"]]
    )
    monkeypatch.setattr(users.getpass, "getpass", lambda _: "changed")
    users.main()
    assert client.get("/api/tasks").status_code == 401
    with TestClient(create_app(dsn), headers=HEADERS) as restarted:
        assert restarted.post(AUTH + "/login", json=admin).is_success
        assert restarted.get("/api/tasks/" + own["id"]).status_code == 404
        assert restarted.get(path).json()["title"] == "private"
        assert restarted.delete(avatar).json()["user"]["avatarUrl"] is None
        assert restarted.get(url).status_code == 404


def test_retry_setup_never_creates_session(client, admin):
    payload = {**admin, "passwordConfirm": PASSWORD}
    assert client.post(AUTH + "/login", json=payload).status_code == 403
    sign_in(client, admin)
    client.post(AUTH + "/logout")
    # A delayed retry of the same setup request must not act as the next login.
    result = client.post(AUTH + "/login", json=payload)
    assert result.status_code == 409
    assert not client.cookies.get("session")
    assert client.post(AUTH + "/login", json=admin).is_success


def test_stale_tab_does_not_log_out_current_user(client, admin):
    sign_in(client, admin)
    response = client.post(AUTH + "/logout", headers={"X-Lumine-Uid": "2"})
    assert response.status_code == 401
    assert client.get(AUTH + "/status").json()["loggedIn"]
