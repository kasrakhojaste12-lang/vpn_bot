# -*- coding: utf-8 -*-
"""
اسکریپت امن بازپرداخت سفارش‌های تحویل‌نشده‌ای که قبلاً از کیف پول کسر شده‌اند.

پیش‌فرض (بدون آرگومان): فقط فهرست/گزارش (dry-run) را چاپ می‌کند و هیچ تغییری نمی‌دهد.
برای بازپرداخت واقعی باید شناسه سفارش‌ها و گزینه --confirm صریحاً داده شوند:

    python scripts/refund_orders.py
    python scripts/refund_orders.py --refund 3 4 --confirm
    python scripts/refund_orders.py --refund-all --confirm

پس از بررسی مستقل نتیجه ارسال دستی (بدون ارسال مجدد):

    python scripts/refund_orders.py --manual-delivered 3 --confirm
    python scripts/refund_orders.py --manual-not-delivered 3 --confirm

هیچ بازپرداختی به‌صورت خودکار انجام نمی‌شود و عملیات idempotent است.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import database as db  # noqa: E402
import services  # noqa: E402
from config import format_toman  # noqa: E402


def _print_candidates(candidates: list[dict]) -> None:
    if not candidates:
        print("هیچ سفارش کسرشده و تحویل‌نشده‌ای برای بازپرداخت یافت نشد.")
        return
    print(f"سفارش‌های کسرشده بدون تحویل: {len(candidates)} مورد")
    print("-" * 72)
    total = 0
    for c in candidates:
        amount = int(c.get("amount") or 0)
        total += amount
        name = c.get("first_name") or "—"
        username = f"@{c['username']}" if c.get("username") else "—"
        print(
            f"شناسه #{c['id']} | کاربر {c['user_id']} ({name} / {username}) | "
            f"مبلغ {format_toman(amount)} | وضعیت {c.get('status')} | "
            f"پرداخت {c.get('payment_state')} | تاریخ {str(c.get('created_at') or '')[:19]}"
        )
    print("-" * 72)
    print(f"جمع مبلغ قابل بازپرداخت: {format_toman(total)}")


async def _run(args) -> int:
    if not Path(db.DB_NAME).is_file():
        print("پایگاه داده یافت نشد. ابتدا مسیر DB_NAME و راه‌اندازی ربات را بررسی کنید.")
        return 1
    if args.manual_delivered is not None or args.manual_not_delivered is not None:
        if not args.confirm:
            print("فقط پس از بررسی مستقل نتیجه ارسال، --confirm را وارد کنید.")
            return 2
        delivered = args.manual_delivered is not None
        tx_id = args.manual_delivered if delivered else args.manual_not_delivered
        if not await db.reconcile_manual_delivery(tx_id, delivered):
            print(f"❌ سفارش #{tx_id}: ارسال نامشخص یافت نشد یا امکان تسویه وجود ندارد.")
            return 1
        print("✅ تحویل ثبت و پرداخت نهایی شد." if delivered else "✅ سفارش به صف تحویل دستی برگشت؛ مبلغ همچنان رزرو است.")
        return 0

    candidates = await db.find_refund_candidates()
    _print_candidates(candidates)

    if not args.refund and not args.refund_all:
        print("\nحالت گزارش (dry-run): هیچ تغییری اعمال نشد.")
        print("برای بازپرداخت: --refund <ID...> --confirm  یا  --refund-all --confirm")
        return 0

    if not args.confirm:
        print("\nبرای اعمال واقعی بازپرداخت باید --confirm را نیز اضافه کنید. هیچ تغییری اعمال نشد.")
        return 2

    if args.refund_all:
        ids = [int(c["id"]) for c in candidates]
    else:
        ids = [int(x) for x in args.refund]

    if not ids:
        print("شناسه‌ای برای بازپرداخت مشخص نشده است.")
        return 1

    failures = 0
    for tx_id in ids:
        try:
            result = await services.refund_order_to_wallet(
                None, tx_id, admin_username="refund_orders.py",
                reason="بازپرداخت سفارش تحویل‌نشده (اسکریپت CLI)",
            )
        except services.RefundError as exc:
            if exc.code == "already_refunded":
                print(f"ℹ️ سفارش #{tx_id}: قبلاً بازپرداخت/لغو شده بود (بدون تغییر).")
            else:
                failures += 1
                print(f"❌ سفارش #{tx_id}: بازپرداخت ناموفق — {exc}")
            continue
        if result.get("action") == "refunded":
            print(
                f"✅ سفارش #{tx_id}: مبلغ {format_toman(int(result.get('credited') or 0))} "
                f"به کیف پول کاربر برگشت؛ موجودی جدید: {format_toman(int(result.get('balance') or 0))}"
            )
        elif result.get("action") == "refunded_hold":
            print(f"✅ سفارش #{tx_id}: هولد رزرو آزاد و سفارش لغو شد (مبلغی کسر نشده بود).")
        else:
            print(f"✅ سفارش #{tx_id}: لغو شد.")
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="بازپرداخت امن سفارش‌های تحویل‌نشده به کیف پول")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--manual-delivered", type=int, metavar="TX_ID",
                         help="فقط پس از بررسی تحویل: مبلغ سفارش نامشخص را نهایی کنید")
    actions.add_argument("--manual-not-delivered", type=int, metavar="TX_ID",
                         help="فقط پس از بررسی عدم تحویل: سفارش نامشخص را به صف برگردانید")
    actions.add_argument("--refund", nargs="+", type=int, metavar="TX_ID",
                        help="شناسه تراکنش/سفارش‌هایی که باید بازپرداخت شوند")
    actions.add_argument("--refund-all", action="store_true",
                        help="بازپرداخت همه سفارش‌های کسرشده و تحویل‌نشده (نیازمند --confirm)")
    parser.add_argument("--confirm", action="store_true",
                        help="تایید صریح برای اعمال تغییرات")
    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
