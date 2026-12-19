"""Local user management, compatible with FA's add_user and set_password CLI."""

import argparse
import base64
import getpass
import hashlib
import hmac
import secrets

from .store import Store

ITERATIONS = 600_000


def hash_password(password):
    if len(password) < 6:
        raise ValueError("密码至少需要 6 个字符")
    salt = secrets.token_bytes(32)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return ":".join(base64.b64encode(value).decode() for value in (salt, digest))


def matches(password, stored):
    if not stored:
        return False
    salt, digest = map(base64.b64decode, stored.split(":"))
    return hmac.compare_digest(
        digest, hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    )


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add_user")
    add.add_argument("--username", required=True)
    add.add_argument("--role", default="user", choices=["user", "admin"])
    reset = commands.add_parser("set_password")
    for command in (add, reset):
        command.add_argument("--email", required=True)
    args = parser.parse_args()
    email = args.email.strip().lower()
    if not email or len(email) > 255 or "@" not in email:
        parser.error("请输入有效邮箱")
    if args.command == "add_user":
        username = args.username.strip()
        if not 1 <= len(username) <= 64:
            parser.error("昵称应为 1 至 64 个字符")
        with Store().connect() as db:
            if not db.execute(
                "INSERT INTO users(email, username, role) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                (email, username, args.role),
            ).rowcount:
                parser.error("邮箱已注册")
        print("已添加用户，请用 set_password 初始化密码。")
    else:
        password = getpass.getpass("新密码：").strip()
        if password != getpass.getpass("确认密码：").strip():
            parser.error("两次密码不一致")
        try:
            hashed = hash_password(password)
        except ValueError as error:
            parser.error(str(error))
        with Store().connect() as db:
            if not db.execute(
                "UPDATE users SET password_hash=%s, session_version=session_version+1 WHERE email=%s",
                (hashed, email),
            ).rowcount:
                parser.error("邮箱未注册")
        print("已设置密码。")


if __name__ == "__main__":
    main()
