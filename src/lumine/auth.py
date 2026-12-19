"""FA-style email login and self-service profile for Lumine."""

import hashlib
import os
import secrets
import time
from threading import Lock
from typing import Annotated, Literal
from uuid import uuid4

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from .avatar import MAX_AVATAR_BYTES, InvalidAvatar, normalize_avatar
from .users import hash_password, matches

router = APIRouter(prefix="/api/v1/auth")
LIFETIME = 180 * 24 * 3600


class Email(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    email: str = Field(min_length=1, max_length=255)


class Login(Email):
    password: str
    passwordConfirm: str | None = None


class Password(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    currentPassword: str
    newPassword: str
    newPasswordConfirm: str


class Profile(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    username: str | None = Field(default=None, min_length=1, max_length=64)
    gender: Literal["male", "female", "unknown"] | None = None


class Sessions:
    def __init__(self):
        self.key = os.getenv("SECRET_KEY") or secrets.token_urlsafe(32)
        if len(self.key.encode()) < 32:
            self.key = hashlib.sha256(self.key.encode()).hexdigest()
        self.failures = {}
        self.lock = Lock()

    def attempt(self, request, *, count=True):
        ip = request.client.host if request.client else "local"
        if os.getenv("TRUST_X_FORWARDED_FOR", "").lower() == "true":
            ip = request.headers.get("x-forwarded-for", ip).split(",")[-1].strip()
        with self.lock:
            now = time.monotonic()
            self.failures = {k: v for k, v in self.failures.items() if v[1] > now}
            failures, expires = self.failures.get(ip, (0, now + 300))
            if failures >= 5:
                raise HTTPException(429, "尝试次数过多，请稍后重试")
            if count:
                self.failures[ip] = (failures + 1, expires)
        return ip

    def clear(self, ip):
        with self.lock:
            self.failures.pop(ip, None)

    def issue(self, request, response, uid, version):
        now = int(time.time())
        token = jwt.encode(
            {"uid": uid, "ver": version, "iat": now, "exp": now + LIFETIME},
            self.key,
            algorithm="HS256",
        )
        response.set_cookie(
            "session",
            token,
            max_age=LIFETIME,
            httponly=True,
            secure=request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto") == "https",
            samesite="lax",
        )


def current_user(request: Request):
    try:
        claims = jwt.decode(
            request.cookies.get("session", ""),
            request.app.state.sessions.key,
            algorithms=["HS256"],
            options={"require": ["uid", "ver", "iat", "exp"]},
        )
    except jwt.InvalidTokenError:
        return None
    with request.app.state.store.connect() as db:
        row = db.execute(
            """SELECT id, username, email, role, gender, avatar_version FROM users
               WHERE id=%s AND session_version=%s AND password_hash IS NOT NULL""",
            (claims["uid"], claims["ver"]),
        ).fetchone()
    if not row:
        return None
    uid, username, email, role, gender, avatar = row
    return {
        "uid": uid,
        "username": username,
        "email": email,
        "role": role,
        "extra": {"gender": gender},
        "avatarUrl": f"/api/v1/auth/avatar/{uid}.webp?v={avatar}" if avatar else None,
    }


OptionalUser = Annotated[dict | None, Depends(current_user)]


def require_user(request: Request, user: OptionalUser):
    if not user or request.headers.get("x-lumine-uid", str(user["uid"])) != str(
        user["uid"]
    ):
        raise HTTPException(401, "请重新登录")
    return user


User = Annotated[dict, Depends(require_user)]


@router.get("/status")
def status(user: OptionalUser):
    return {"loggedIn": user is not None, "user": user}


@router.post("/lookup")
def lookup(request: Request, body: Email):
    request.app.state.sessions.attempt(request, count=False)
    with request.app.state.store.connect() as db:
        user = db.execute(
            "SELECT password_hash IS NULL FROM users WHERE email=%s",
            (body.email.lower(),),
        ).fetchone()
    if not user:
        request.app.state.sessions.attempt(request)
        raise HTTPException(401, "邮箱未注册")
    return {"ok": True, "needsPasswordSetup": user[0]}


def new_hash(password, confirm):
    if password != confirm:
        raise HTTPException(400, "两次输入的密码不一致")
    try:
        return hash_password(password)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@router.post("/login")
def login(request: Request, response: Response, body: Login):
    sessions = request.app.state.sessions
    ip = sessions.attempt(request)
    with request.app.state.store.connect() as db:
        row = db.execute(
            "SELECT id, password_hash, session_version FROM users WHERE email=%s",
            (body.email.lower(),),
        ).fetchone()
        if not row:
            raise HTTPException(401, "邮箱或密码错误")
        uid, stored, version = row
        if stored is None:
            hashed = new_hash(body.password, body.passwordConfirm)
            if not db.execute(
                "UPDATE users SET password_hash=%s WHERE id=%s AND password_hash IS NULL",
                (hashed, uid),
            ).rowcount:
                raise HTTPException(409, "密码已设置，请重新登录")
        elif body.passwordConfirm is not None:
            # A retried setup request must never double as a login.
            raise HTTPException(409, "密码已设置，请重新登录")
        elif not matches(body.password, stored):
            raise HTTPException(401, "邮箱或密码错误")
    sessions.clear(ip)
    if stored is None:
        return {"ok": True, "requiresRelogin": True}
    sessions.issue(request, response, uid, version)
    return {"ok": True}


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, user: OptionalUser):
    if user:
        require_user(request, user)
    response.delete_cookie("session")


@router.post("/change-password", status_code=204)
def change_password(request: Request, response: Response, body: Password, user: User):
    uid = user["uid"]
    with request.app.state.store.connect() as db:
        stored = db.execute(
            "SELECT password_hash FROM users WHERE id=%s FOR UPDATE", (uid,)
        ).fetchone()[0]
        if not matches(body.currentPassword, stored):
            raise HTTPException(400, "当前密码错误")
        version = db.execute(
            """UPDATE users SET password_hash=%s, session_version=session_version+1
               WHERE id=%s RETURNING session_version""",
            (new_hash(body.newPassword, body.newPasswordConfirm), uid),
        ).fetchone()[0]
    request.app.state.sessions.issue(request, response, uid, version)


@router.get("/profile")
def profile(user: User):
    return user


@router.patch("/profile")
def update_profile(request: Request, body: Profile, user: User):
    with request.app.state.store.connect() as db:
        db.execute(
            """UPDATE users SET username=coalesce(%s,username), gender=coalesce(%s,gender)
               WHERE id=%s""",
            (body.username, body.gender, user["uid"]),
        )
    return current_user(request)


def save_avatar(request, user, data):
    with request.app.state.store.connect() as db:
        db.execute(
            "UPDATE users SET avatar=%s, avatar_version=%s WHERE id=%s",
            (data, uuid4().hex if data else None, user["uid"]),
        )
    return {"ok": True, "user": current_user(request)}


@router.post("/avatar")
def upload_avatar(request: Request, file: UploadFile, user: User):
    try:
        data = normalize_avatar(file.file.read(MAX_AVATAR_BYTES + 1), file.content_type)
    except InvalidAvatar as error:
        raise HTTPException(400, str(error)) from error
    return save_avatar(request, user, data)


@router.delete("/avatar")
def delete_avatar(request: Request, user: User):
    return save_avatar(request, user, None)


@router.get("/avatar/{uid}.webp")
def avatar(request: Request, uid: int, user: User):
    if uid != user["uid"]:
        raise HTTPException(403, "只能访问自己的头像")
    with request.app.state.store.connect() as db:
        data, version = db.execute(
            "SELECT avatar, avatar_version FROM users WHERE id=%s", (uid,)
        ).fetchone()
    if not data:
        raise HTTPException(404, "未设置头像")
    headers = {
        "Cache-Control": "private, no-cache",
        "Vary": "Cookie",
        "ETag": f'"{version}"',
    }
    if request.headers.get("if-none-match") == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type="image/webp", headers=headers)
