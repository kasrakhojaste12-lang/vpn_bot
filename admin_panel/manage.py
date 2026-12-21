# -*- coding: utf-8 -*-
"""
ابزار خط فرمان مدیریت پنل (بدون نیاز به اجرای ربات)

نمونه‌ها:
    python -m admin_panel.manage hash "MyStrongPass123"
    python -m admin_panel.manage set-admin admin "MyStrongPass123"
    python -m admin_panel.manage list-admins
"""
from __future__ import annotations

import argparse
import asyncio
import sys

import database as db

from . import auth


async def _cmd_hash(args: argparse.Namespace) -> int:
    error = auth.validate_password_strength(args.password)
    if error:
        print(f"خطا: {error}", file=sys.stderr)
        return 2
    print(auth.hash_password(args.password))
    return 0


async def _cmd_set_admin(args: argparse.Namespace) -> int:
    username = args.username.strip()
    error = auth.validate_username(username)
    if error:
        print(f"خطا: {error}", file=sys.stderr)
        return 2
    error = auth.validate_password_strength(args.password)
    if error:
        print(f"خطا: {error}", file=sys.stderr)
        return 2
    await db.init_db()
    existing = await db.get_admin_by_username(username)
    if existing:
        await db.update_admin_password(existing["id"], auth.hash_password(args.password))
        await db.delete_admin_sessions_for_user(existing["id"])
        print(f"رمز عبور ادمین «{username}» به‌روزرسانی شد.")
    else:
        await db.create_admin(username, auth.hash_password(args.password))
        print(f"ادمین «{username}» ساخته شد.")
    return 0


async def _cmd_list_admins(args: argparse.Namespace) -> int:
    await db.init_db()
    import aiosqlite
    async with aiosqlite.connect(db.DB_NAME) as conn:
        cursor = await conn.execute("SELECT id, username, created_at, updated_at FROM admin_users ORDER BY id")
        rows = await cursor.fetchall()
    if not rows:
        print("هیچ ادمینی وجود ندارد. از دستور set-admin یا فرم راه‌اندازی اولیه استفاده کنید.")
    for row in rows:
        print(f"#{row[0]}  {row[1]}  created={row[2]}  updated={row[3]}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m admin_panel.manage", description="مدیریت ادمین‌های پنل وب")
    sub = parser.add_subparsers(dest="command", required=True)

    p_hash = sub.add_parser("hash", help="ساخت هش امن برای ADMIN_PANEL_PASSWORD_HASH")
    p_hash.add_argument("password")
    p_hash.set_defaults(func=_cmd_hash)

    p_set = sub.add_parser("set-admin", help="ساخت یا تغییر رمز ادمین در دیتابیس")
    p_set.add_argument("username")
    p_set.add_argument("password")
    p_set.set_defaults(func=_cmd_set_admin)

    p_list = sub.add_parser("list-admins", help="نمایش ادمین‌های موجود")
    p_list.set_defaults(func=_cmd_list_admins)

    args = parser.parse_args()
    return asyncio.run(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
