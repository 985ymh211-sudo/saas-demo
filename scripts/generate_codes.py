"""生成 Pro 激活码（站长本地使用，不提供公开的生成接口）。

用法：
    python scripts/generate_codes.py                          # 生成 1 个终身码
    python scripts/generate_codes.py -n 5 --plan monthly     # 生成 5 个月付码
    python scripts/generate_codes.py -n 1 --plan monthly --expires-days 30
    python scripts/generate_codes.py -n 1 --json             # 供脚本解析

说明：
- 激活码一码一用，用户首次兑换后绑定到其 IP；
- --plan monthly：兑换后解锁 PRO_MONTHLY_DAYS 天（默认 30 天）；
- --plan lifetime：兑换后永久解锁；
- --expires-days：激活码本身必须在多少天内兑换，过期作废（不填则永不过期）；
- 数据库连接使用与网站相同的 DATABASE_URL（.env 或环境变量）。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.activation import (  # noqa: E402
    PLAN_LIFETIME,
    PLAN_MONTHLY,
    PLANS,
    generate_codes,
)
from app.config import settings  # noqa: E402
from app.database import init_db  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="生成图片压缩工具 Pro 激活码（一次性使用，首次兑换后绑定 IP）"
    )
    parser.add_argument("-n", "--count", type=int, default=1, help="生成数量（1-1000，默认 1）")
    parser.add_argument(
        "--plan",
        choices=(PLAN_MONTHLY, PLAN_LIFETIME),
        default=PLAN_LIFETIME,
        help="方案：monthly=月付（兑换后解锁 %d 天）；lifetime=终身（默认）" % settings.PRO_MONTHLY_DAYS,
    )
    parser.add_argument(
        "--expires-days",
        type=int,
        default=None,
        metavar="N",
        help="激活码本身的有效天数（必须在此期限内兑换；不填则永不过期）",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出，便于脚本调用")
    args = parser.parse_args(argv)
    if not 1 <= args.count <= 1000:
        parser.error("--count 必须在 1-1000 之间")
    if args.expires_days is not None and args.expires_days < 1:
        parser.error("--expires-days 必须 >= 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    init_db()

    code_expires = None
    if args.expires_days is not None:
        code_expires = datetime.now(timezone.utc) + timedelta(days=args.expires_days)

    codes = generate_codes(args.count, plan=args.plan, expires_at=code_expires)

    if args.json:
        print(
            json.dumps(
                {
                    "plan": args.plan,
                    "count": len(codes),
                    "monthly_days": settings.PRO_MONTHLY_DAYS if args.plan == PLAN_MONTHLY else None,
                    "code_expires_at": code_expires.isoformat() if code_expires else None,
                    "codes": codes,
                },
                ensure_ascii=True,
            )
        )
        return 0

    plan_label = PLANS[args.plan]
    validity = (
        f"兑换后解锁 {settings.PRO_MONTHLY_DAYS} 天"
        if args.plan == PLAN_MONTHLY
        else "兑换后永久解锁"
    )
    print(f"已生成 {len(codes)} 个「{plan_label}」激活码（一次性使用，首次兑换后绑定 IP，{validity}）：")
    for code in codes:
        print(f"  {code}")
    if code_expires is not None:
        local_expires = code_expires + timedelta(hours=settings.QUOTA_UTC_OFFSET_HOURS)
        print(f"注意：这些激活码需在 {local_expires:%Y-%m-%d %H:%M}（UTC+{settings.QUOTA_UTC_OFFSET_HOURS}）前兑换，过期作废。")
    print("把激活码发给付款用户，对方在网页「升级 Pro」弹窗中输入即可解锁。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
