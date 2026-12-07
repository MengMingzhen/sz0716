"""Password logins and server-owned identities for the support application."""
import hashlib
import hmac
import os
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .database import execute, fetch_all, fetch_one
from .utils import local_now

router = APIRouter(prefix="/api/support")
COOKIE = "travel_session"
PORTAL_ROLES = {8010: "staff", 8020: "traveler", 8030: "ops", 5173: "traveler"}
PUBLIC_COLUMNS = "a.id,a.username,a.role,a.user_id"


def portal_cookie(request: Request) -> str:
    role = PORTAL_ROLES.get(request.url.port)
    return COOKIE + "_" + role if role else COOKIE


def password_hash(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return salt + ":" + digest


def token_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


def current(request: Request) -> dict:
    raw = request.cookies.get(portal_cookie(request), "")
    record = fetch_one(
        f"SELECT {PUBLIC_COLUMNS} FROM cs_logins s JOIN cs_accounts a ON a.id=s.account_id "
        "LEFT JOIN users u ON u.id=a.user_id WHERE s.token_hash=%s AND s.expires_at>%s "
        "AND (a.role<>'traveler' OR u.status_code<>'inactive')",
        (token_hash(raw), local_now()),
    ) if raw else None
    if not record:
        raise HTTPException(401, "请重新登录")
    expected = PORTAL_ROLES.get(request.url.port)
    if expected and record["role"] != expected:
        raise HTTPException(403, "请使用对应角色入口登录")
    return record


def require(*roles):
    def check(actor: dict = Depends(current)):
        if actor["role"] not in roles:
            raise HTTPException(403, "当前角色无此权限")
        return actor
    return check


traveler = require("traveler")
staff = require("staff")
ops = require("ops")
participant = require("traveler", "staff")


@router.post("/login")
def login(data: Credentials, request: Request, response: Response):
    account = fetch_one(f"SELECT {PUBLIC_COLUMNS},a.password_hash FROM cs_accounts a LEFT JOIN users u ON u.id=a.user_id "
                        "WHERE a.username=%s AND (a.role<>'traveler' OR u.status_code<>'inactive')", (data.username.strip(),))
    saved = account.pop("password_hash") if account else "0" * 32 + ":" + "0" * 128
    if not hmac.compare_digest(password_hash(data.password, saved.split(":")[0]), saved) or not account:
        raise HTTPException(401, "账号或密码错误")
    expected = PORTAL_ROLES.get(request.url.port)
    if expected and account["role"] != expected:
        raise HTTPException(403, "请使用对应角色入口登录")
    cookie = portal_cookie(request)
    old = request.cookies.get(cookie)
    if old:
        execute("DELETE FROM cs_logins WHERE token_hash=%s", (token_hash(old),))
    raw = secrets.token_urlsafe(32)
    execute("INSERT INTO cs_logins(token_hash,account_id,expires_at) VALUES (%s,%s,%s)",
            (token_hash(raw), account["id"], local_now() + timedelta(hours=12)))
    response.set_cookie(cookie, raw, httponly=True, samesite="strict", max_age=43200,
                        secure=os.getenv("SUPPORT_COOKIE_SECURE") == "1", path="/")
    return account


@router.post("/logout")
def logout(request: Request, response: Response):
    cookie = portal_cookie(request)
    execute("DELETE FROM cs_logins WHERE token_hash=%s", (token_hash(request.cookies.get(cookie, "")),))
    response.delete_cookie(cookie, path="/")
    return {"ok": True}


@router.get("/me")
def me(actor: dict = Depends(current)):
    return actor


@router.get("/orders")
def orders(actor: dict = Depends(traveler)):
    return fetch_all(
        "SELECT o.id,o.order_no,o.status_code,MIN(i.product_name) AS name FROM orders o "
        "JOIN order_items i ON i.order_id=o.id WHERE o.user_id=%s "
        "GROUP BY o.id ORDER BY o.created_at DESC,o.id DESC LIMIT 100", (actor["user_id"],))
