"""把独立「小蚕小帮手」的 SQLite 数据迁入本站。

用途：原来跑在 8690 的小蚕面板与本站是两套数据库。合并工作台后，账号、
任务开关、订单、运行日志和美团凭证需要一次性搬过来，否则用户要在新面板
重新绑定一遍。

安全约束：
- 默认只做 dry-run，明确传 `--apply` 才写业务数据；
- 只迁移账号/任务/订单/日志/美团凭证，不覆盖站点设置、公告和用户；
- 账号按「本站 owner + silk_id」去重，默认跳过已存在账号（`--overwrite`
  才更新昵称/token/等级等字段）；
- 源库以只读方式打开，不修改旧面板；执行前仍建议停掉旧面板并备份本站数据卷。

用法（在本站 server 目录或项目根目录）：
    python3 server/tools/import_xiaocan_assistant.py \
        --source /path/to/xiaocan-assistant/data/xiaocan.db \
        --owner-email you@example.com \
        --dry-run

    python3 server/tools/import_xiaocan_assistant.py \
        --source /path/to/xiaocan-assistant/data/xiaocan.db \
        --owner-email you@example.com \
        --apply
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

# 允许从项目根目录直接执行 `python3 server/tools/...py`
SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import core
import xiaocan_automation
import xiaocan_bridge
import xiaocan_orders
import xiaocan_stats

# 旧任务 ID → 本站 account_features 中的中文任务名（脚本任务）
FEATURE_TASKS: dict[str, str] = {
    "limited_brand": "限量大牌券-代理版",
    "fallback_brand": "保底大牌券",
    "rebate": "会员专属返利券",
    "checkin": "每日签到",
    "yuanbao_claim": "元宝一键领取",
    "yuanbao": "元宝抽奖",
    "week": "影音周卡",
    "free": "免单券",
    "rain": "红包雨",
    "double_festival": "双节抽礼",
    "svip_rebate": "会员专属返利券",
    "brand_flash": "限量大牌券-代理版",
    "media_vip": "影音周卡",
    "free_order": "免单券",
}

# 旧任务 ID → 本站内置自动化任务 key（含提醒任务）
BUILTIN_TASKS: dict[str, str] = {
    "yb_task": "daily_earn",
    "yb_sign": "checkin",
    "vip_expand": "vip_sign",
    "collect_points": "collect_points",
    "group_lottery": "free_lottery",
    "flash_sale": "flash_sale",
    "redpack_rain": "redpack_rain",
    "expire_remind": "credential_remind",
    "coupon_remind": "coupon_remind",
    "dual_rebate_monitor": "dual_rebate",
    # 老版本（xiaocan-assistant 1.0.1 的脚本任务 ID）
    "daily": "daily_earn",
    "vip_sign": "vip_sign",
    "free_lottery": "free_lottery",
    "credential_remind": "credential_remind",
}

# yb_sign 旧面板语义是「天天赚元宝签到」，本站归在每日签到脚本功能里。
ALIASES: dict[str, str] = {
    "yb_sign": "checkin",
}

ORDER_STATUS = {"pending", "auditing", "completed", "rejected", "cancelled"}


def token_silk_id(token: str) -> str:
    """旧面板有些记录只存 token；尽量从 JWT payload 里补 silk_id。"""
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return ""
        seg = parts[1] + "=" * (-len(parts[1]) % 4)
        import base64
        payload = json.loads(base64.urlsafe_b64decode(seg.encode()).decode("utf-8", "replace"))
        for key in ("SilkId", "silk_id", "SilkID", "silkId"):
            if payload.get(key):
                return str(payload[key])
    except Exception:
        pass
    return ""


def _row_get(row: sqlite3.Row | dict[str, Any], key: str, default: Any = "") -> Any:
    """兼容旧版本面板缺列：sqlite3.Row 没有 .get。"""
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def open_source(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise SystemExit(f"源数据库不存在：{path}")
    # immutable=1 会忽略 WAL；旧面板停掉后 WAL 已检查点，因此停服迁移最稳。
    uri = f"file:{path.resolve().as_posix()}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def pick_owner(conn: sqlite3.Connection, email: str) -> dict[str, Any]:
    if email:
        row = conn.execute("SELECT * FROM users WHERE email=?", (email.strip(),)).fetchone()
        if not row:
            raise SystemExit(f"本站不存在用户：{email}")
        return dict(row)
    row = conn.execute(
        "SELECT * FROM users WHERE role='admin' ORDER BY id LIMIT 1"
    ).fetchone()
    if not row:
        raise SystemExit("本站没有管理员；请先完成管理员初始化，或传 --owner-email")
    return dict(row)


def _source_accounts(src: sqlite3.Connection) -> list[dict[str, Any]]:
    try:
        rows = src.execute("SELECT * FROM accounts ORDER BY created_at, key").fetchall()
    except sqlite3.OperationalError:
        return []
    return [
        dict(row) for row in rows
        if str(_row_get(row, "platform", "xiaocan") or "xiaocan") == "xiaocan"
    ]


def _upsert_account(
    owner_id: int,
    item: dict[str, Any],
    *,
    dry_run: bool,
    overwrite: bool,
) -> tuple[int, str]:
    token = str(item.get("token") or "").strip()
    silk_id = str(item.get("silk_id") or "").strip() or token_silk_id(token)
    if not silk_id:
        return 0, "跳过：silk_id 为空且 token 中也没有"
    existing = core.query_one(
        "SELECT * FROM accounts WHERE user_id=? AND account_info=?", (owner_id, silk_id)
    )
    xc_user_id = str(item.get("user_id") or "").strip()
    if not xc_user_id and token:
        xc_user_id = xiaocan_bridge.token_user_id(token)
    nickname = str(item.get("nickname") or "").strip() or f"小蚕{silk_id[-4:]}"
    now = core.iso()
    created = str(item.get("created_at") or now)[:32]
    updated = str(item.get("updated_at") or created)[:32]
    token_expire = xiaocan_bridge.token_expire_of(token) if token else None
    data = {
        "user_id": owner_id,
        "nickname": nickname,
        "account_info": silk_id,
        "xc_user_id": xc_user_id,
        "access_token": token,
        "avatar": str(item.get("avatar") or ""),
        "vip_level": int(item.get("vip_level") or 0),
        "is_plus": 1 if item.get("is_plus") else 0,
        "status": "enabled" if int(item.get("is_active") or 0) else "disabled",
        "admin_paused": 0,
        "membership_expire": str(item.get("expires_at") or "") or None,
        "token_expire": token_expire,
        "remark": "",
        "signup_error": "",
        "default_panel_id": None,
        "brand_panel_id": None,
        "bind_time": created,
        "created_time": created,
        "updated_time": updated,
        "notify_mode": str(item.get("notify_mode") or "global"),
        "notify_config": str(item.get("notify_config") or "{}"),
    }
    if existing:
        if overwrite and not dry_run:
            core.update("accounts", existing["id"], data)
        elif overwrite and dry_run:
            pass
        else:
            return int(existing["id"]), "已存在，跳过账号字段"
        return int(existing["id"]), "已存在，更新账号字段"
    if dry_run:
        return 0, "将新增账号"
    account_id = core.insert("accounts", data)
    return int(account_id), "新增账号"


def _apply_task_config(
    account_id: int,
    task_id: str,
    enabled: bool,
    params: dict[str, Any],
    *,
    dry_run: bool,
) -> list[str]:
    """把一条旧 task_configs 映射到本站开关；返回无法映射的说明。"""
    if not account_id:
        return []
    notes: list[str] = []
    feature = FEATURE_TASKS.get(task_id)
    if feature:
        if not dry_run:
            xiaocan_bridge.set_feature(account_id, feature, enabled)
        return notes

    site_key = BUILTIN_TASKS.get(task_id) or ALIASES.get(task_id)
    if not site_key:
        return [f"任务 {task_id} 在本站没有执行路径，已跳过"]
    if site_key not in xiaocan_automation.BY_KEY:
        return [f"任务 {task_id} → {site_key} 不在本站目录，已跳过"]
    if not dry_run:
        xiaocan_automation.set_task(
            {"id": account_id}, site_key, enabled,
        )
        if params:
            defs = {item["key"] for item in xiaocan_automation.BY_KEY[site_key].get("param_defs") or []}
            usable = {key: value for key, value in params.items() if key in defs}
            if usable:
                try:
                    xiaocan_automation.set_params(account_id, site_key, usable)
                except ValueError as exc:
                    notes.append(f"任务 {task_id} 参数未迁移：{exc}")
    return notes


def migrate_task_configs(
    src: sqlite3.Connection,
    account_map: dict[str, int],
    *,
    dry_run: bool,
) -> tuple[int, list[str]]:
    count = 0
    notes: list[str] = []
    try:
        rows = src.execute("SELECT * FROM task_configs ORDER BY account_key, task_id").fetchall()
    except sqlite3.OperationalError:
        return 0, notes
    for row in rows:
        account_id = account_map.get(str(row["account_key"] or ""))
        if not account_id:
            continue
        try:
            params = json.loads(row["params"] or "{}")
        except (TypeError, ValueError):
            params = {}
        if not isinstance(params, dict):
            params = {}
        notes.extend(_apply_task_config(
            account_id,
            str(row["task_id"] or ""),
            bool(row["enabled"]),
            params,
            dry_run=dry_run,
        ))
        count += 1
    return count, notes


def migrate_orders(
    src: sqlite3.Connection,
    account_map: dict[str, int],
    *,
    dry_run: bool,
) -> tuple[int, int]:
    """返回 (迁移数, 跳过数)。不覆盖本站已有同号订单。"""
    xiaocan_orders.ensure_tables()
    try:
        rows = src.execute("SELECT * FROM orders ORDER BY id").fetchall()
    except sqlite3.OperationalError:
        return 0, 0
    done = skipped = 0
    for row in rows:
        order_sn = str(_row_get(row, "order_sn", "") or "").strip() or f"legacy-assistant-{row['id']}"
        if core.query_one("SELECT 1 FROM xc_orders WHERE order_sn=?", (order_sn,)):
            skipped += 1
            continue
        status = str(_row_get(row, "status", "pending") or "pending")
        if status not in ORDER_STATUS:
            status = "pending"
        data = {
            "account_id": account_map.get(str(_row_get(row, "account_key") or "")),
            "order_sn": order_sn,
            "store_name": str(_row_get(row, "store_name") or ""),
            "platform": str(_row_get(row, "platform", "meituan") or "meituan"),
            "order_money": float(_row_get(row, "order_money", 0) or 0),
            "rebate_money": float(_row_get(row, "rebate_money", 0) or 0),
            "status": status,
            "promotion_order_id": int(_row_get(row, "promotion_order_id", 0) or 0),
            "platform_order_id": str(_row_get(row, "platform_order_id") or ""),
            "order_type": int(_row_get(row, "order_type", 0) or 0),
            "rebate_ratio": float(_row_get(row, "rebate_ratio", 0) or 0),
            "note": str(_row_get(row, "condition") or _row_get(row, "reject_reason") or ""),
            "created_time": str(_row_get(row, "created_at") or core.iso())[:32],
            "settled_time": str(_row_get(row, "updated_at") or "")[:32] or None,
            "updated_time": str(_row_get(row, "updated_at") or "")[:32] or None,
        }
        if not dry_run:
            core.insert("xc_orders", data)
        done += 1
    return done, skipped


def migrate_job_logs(
    src: sqlite3.Connection,
    account_map: dict[str, int],
    *,
    dry_run: bool,
) -> int:
    xiaocan_stats.ensure_tables()
    try:
        rows = src.execute("SELECT * FROM job_logs ORDER BY id").fetchall()
    except sqlite3.OperationalError:
        return 0
    count = 0
    for row in rows:
        status = str(row["status"] or "unknown")
        if status not in ("success", "failed", "unknown"):
            status = "unknown"
        message = str(row["output"] or "")[:500]
        if not dry_run:
            core.insert("xc_job_logs", {
                "account_id": account_map.get(str(row["account_key"] or "")),
                "kind": str(row["task_id"] or row["job_id"] or "legacy")[:80],
                "status": status,
                "message": message,
                "created_time": str(row["created_at"] or core.iso())[:32],
            })
        count += 1
    return count


def migrate_meituan(
    src: sqlite3.Connection,
    account_map: dict[str, int],
    accounts: list[dict[str, Any]],
    *,
    dry_run: bool,
) -> tuple[int, int]:
    """迁移美团凭证，按 token 去重。返回 (迁移数, 跳过数)。"""
    import meituan_runner

    meituan_runner.ensure_tables()
    tokens: list[tuple[str, int | None, str]] = []
    for item in accounts:
        token = str(item.get("meituan_token") or "").strip()
        if token:
            tokens.append((token, account_map.get(str(item.get("key") or "")), str(item.get("meituan_nickname") or "")))
    try:
        for row in src.execute("SELECT * FROM meituan_accounts ORDER BY created_at, key"):
            token = str(row["token"] or "").strip()
            if token:
                tokens.append((token, None, str(row["nickname"] or "")))
    except sqlite3.OperationalError:
        pass

    seen: set[str] = set()
    done = skipped = 0
    for token, account_id, nickname in tokens:
        if not token or token in seen:
            skipped += 1
            continue
        seen.add(token)
        if core.query_one("SELECT 1 FROM xc_meituan_accounts WHERE token=?", (token,)):
            skipped += 1
            continue
        if not dry_run:
            meituan_runner.save_account(token, account_id=account_id, nickname=nickname)
        done += 1
    return done, skipped


def main() -> int:
    parser = argparse.ArgumentParser(description="迁移独立小蚕面板 SQLite 到本站（默认 dry-run）")
    parser.add_argument("--source", required=True, help="旧面板 data/xiaocan.db 路径")
    parser.add_argument("--owner-email", default="", help="把账号挂到哪个本站用户名下；默认第一个管理员")
    parser.add_argument("--apply", action="store_true", help="实际写库；不加只预演")
    parser.add_argument("--overwrite", action="store_true", help="已存在账号也更新 token/昵称/等级等字段")
    args = parser.parse_args()

    source = Path(args.source).expanduser()
    src = open_source(source)
    core.init_db()
    owner = pick_owner(core.get_db(), args.owner_email)
    accounts = _source_accounts(src)

    account_map: dict[str, int] = {}
    account_messages: list[str] = []
    for item in accounts:
        account_id, message = _upsert_account(
            int(owner["id"]), item, dry_run=not args.apply, overwrite=args.overwrite,
        )
        if not args.apply and not account_id:
            # dry-run 的新账号还没有真实主键；给个负数占位，任务/订单统计
            # 才能继续预演，同时任何写库路径都会因为 dry_run=True 被拦住。
            account_id = -(len(account_map) + 1)
        account_map[str(item.get("key") or "")] = account_id
        account_messages.append(f"{item.get('nickname') or item.get('silk_id')}: {message}")

    task_count, task_notes = migrate_task_configs(src, account_map, dry_run=not args.apply)
    order_done, order_skipped = migrate_orders(src, account_map, dry_run=not args.apply)
    log_count = migrate_job_logs(src, account_map, dry_run=not args.apply)
    meituan_done, meituan_skipped = migrate_meituan(
        src, account_map, accounts, dry_run=not args.apply,
    )

    print(f"源库：{source}")
    print(f"所有者：{owner.get('email')}（#{owner.get('id')}）")
    print(f"模式：{'APPLY' if args.apply else 'DRY-RUN（不会写库）'}")
    print(f"账号源记录：{len(accounts)}；任务配置：{task_count}")
    print(f"订单：迁移 {order_done}，跳过 {order_skipped}")
    print(f"运行日志：迁移 {log_count}")
    print(f"美团凭证：迁移 {meituan_done}，跳过 {meituan_skipped}")
    print("账号明细：")
    for line in account_messages:
        print("  -", line)
    if task_notes:
        print("任务迁移提示：")
        for line in task_notes:
            print("  -", line)
    print("店铺预约/监听未自动迁移：旧任务里的活动可能已过期，强行恢复可能重复下单。")
    print("提示：旧面板的 cron_time 与站点固定调度不兼容，任务开关已迁，执行时段请在本站复核。")
    if not args.apply:
        print("确认无误后加 --apply 再执行一次。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
