"""Idempotent initial database seeding (admin bootstrap, settings, catalog, standby endpoints)."""
from __future__ import annotations

import logging
import secrets

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import encrypt_secret
from app.core.db import atomic_write_tx, utc_iso
from app.core.errors import AppError
from app.core.security import hash_password
from app.core.ssrf import validate_endpoint_url
from app.models import (
    Announcement,
    Product,
    Project,
    RuntimeJob,
    ServiceEndpoint,
    SystemSetting,
    User,
)

logger = logging.getLogger(__name__)

_WEAK_PASSWORDS = frozenset({"taskdeck2026", "admin", "123456", "password", "admin123"})


def _ensure_setting(db: Session, key: str, value: str, description: str) -> None:
    if db.get(SystemSetting, key) is None:
        db.add(
            SystemSetting(
                key=key,
                value=value,
                description=description,
                updated_at=utc_iso(),
            )
        )


def ensure_seed(db: Session) -> None:
    settings = get_settings()

    # Pre-compute Argon2id admin password hash outside atomic_write_tx if bootstrap is needed
    admin_count = db.scalar(select(func.count(User.id)).where(User.role == "admin")) or 0
    bootstrap_email = settings.admin_email.strip().lower()
    bootstrap_password = settings.admin_password
    precomputed_hash: str | None = None

    if admin_count == 0:
        if not settings.debug:
            if not bootstrap_email or not bootstrap_password:
                logger.warning(
                    "TASKDECK_ADMIN_EMAIL / TASKDECK_ADMIN_PASSWORD missing; skipping admin bootstrap. "
                    "Run `python -m app.create_admin`."
                )
            elif bootstrap_password in _WEAK_PASSWORDS or len(bootstrap_password) < 10:
                logger.warning(
                    "SECURITY WARNING: Default/weak TASKDECK_ADMIN_PASSWORD detected in non-debug mode. "
                    "Rotate immediately via admin console or `python -m app.create_admin`."
                )
        if bootstrap_email and bootstrap_password:
            existing_user = db.scalar(select(User).where(User.email == bootstrap_email))
            if existing_user is None:
                precomputed_hash = hash_password(bootstrap_password)

    with atomic_write_tx(db):
        # 1. First admin bootstrap
        cur_admin_count = db.scalar(select(func.count(User.id)).where(User.role == "admin")) or 0
        if cur_admin_count == 0 and bootstrap_email and bootstrap_password:
            existing_user = db.scalar(select(User).where(User.email == bootstrap_email))
            if existing_user is None and precomputed_hash is not None:
                db.add(
                    User(
                        email=bootstrap_email,
                        password_hash=precomputed_hash,
                        nickname="Admin",
                        role="admin",
                        status="normal",
                        points_balance=0,
                        slot_total=2,
                        invite_code=f"TD{secrets.token_hex(3).upper()}",
                        token_version=1,
                        created_at=utc_iso(),
                    )
                )

        # 2. System settings defaults (economy, anti-abuse, VIP)
        defaults: list[tuple[str, str, str]] = [
            ("site_name", settings.app_name, "站点名称"),
            ("tagline", "极简运营与自动化托管控制台", "站点副标题"),
            ("checkin_base_reward", "100", "每日签到基础积分（分）"),
            ("checkin_streak_bonuses", "[0, 0, 20, 30, 50, 80, 120]", "连续签到阶梯奖励（分）"),
            ("checkin_surprise_pool", "[0, 0, 50, 100, 150, 200]", "惊喜签到奖池（非负，分）"),
            ("lucky_flip_daily_limit", "3", "幸运翻牌每日次数上限"),
            ("lucky_flip_cooldown_seconds", "30", "幸运翻牌冷却秒数"),
            ("lucky_flip_max_single_reward", "150", "幸运翻牌单次最高奖励（分）"),
            ("lucky_flip_daily_cap", "300", "幸运翻牌每日累计奖励上限（分）"),
            ("vip1_days", "30", "VIP1 默认时长（天）"),
            ("vip1_price", "1990", "VIP1 积分售价（分）"),
            ("vip1_signin_mult", "1.25", "VIP1 每日签到倍率"),
            ("vip1_pay_bps", "9500", "VIP1 支付折扣基点（9500 = 95折）"),
            ("vip1_slots", "3", "VIP1 附赠额外车位"),
            ("vip2_days", "365", "VIP2 默认时长（天）"),
            ("vip2_price", "14900", "VIP2 积分售价（分）"),
            ("vip2_signin_mult", "1.5", "VIP2 每日签到倍率"),
            ("vip2_pay_bps", "9000", "VIP2 支付折扣基点（9000 = 9折）"),
            ("vip2_slots", "10", "VIP2 附赠额外车位"),
            ("slot_price", "990", "永久车位单价（分）"),
        ]
        for key, val, desc in defaults:
            _ensure_setting(db, key, val, desc)

        # 3. Default products
        product_count = db.scalar(select(func.count(Product.id))) or 0
        if product_count == 0:
            now_ts = utc_iso()
            db.add_all(
                [
                    Product(
                        code="vip-month",
                        name="Pro 月度通行证",
                        description="30 天高级会员 · +3 托管车位 · 签到 1.25x · 活动 95 折",
                        product_type="vip",
                        grant_value=30,
                        points_price=1990,
                        badge="POPULAR",
                        sort_order=1,
                        status="enabled",
                        created_at=now_ts,
                    ),
                    Product(
                        code="vip-year",
                        name="Supreme 年度通行证",
                        description="365 天至尊会员 · +10 托管车位 · 签到 1.5x · 活动 9 折",
                        product_type="vip",
                        grant_value=365,
                        points_price=14900,
                        badge="BEST VALUE",
                        sort_order=2,
                        status="enabled",
                        created_at=now_ts,
                    ),
                    Product(
                        code="slot-1",
                        name="永久车位 +1",
                        description="永久增加 1 个托管账号车位，不受会员过期回收",
                        product_type="slot",
                        grant_value=1,
                        points_price=990,
                        badge="CAPACITY",
                        sort_order=3,
                        status="enabled",
                        created_at=now_ts,
                    ),
                ]
            )

        # 4. Default activities (QingLong & YYB)
        project_count = db.scalar(select(func.count(Project.id))) or 0
        if project_count == 0:
            now_ts = utc_iso()
            db.add_all(
                [
                    Project(
                        project_key="yyb:keepalive",
                        channel="yyb",
                        category="daily",
                        name="应用宝每日会话保活",
                        description="自动维护应用宝扫码授权账号会话活性与每日签到福利。",
                        bind_type="yyb_qr",
                        env_name="",
                        points_cost=0,
                        priority_cost=0,
                        reward_hint="日常保活",
                        schedule_hint="DAILY 08:30",
                        min_vip_level=0,
                        status="enabled",
                        featured=True,
                        sort_order=1,
                        created_at=now_ts,
                    ),
                    Project(
                        project_key="yyb:wxapp-code",
                        channel="yyb",
                        category="snipe",
                        name="应用宝限时福利抢兑",
                        description="基于绑定应用宝账号定时检测并提交限时任务兑换，支持优先队列加权。",
                        bind_type="yyb_qr",
                        env_name="",
                        points_cost=100,
                        priority_cost=50,
                        reward_hint="限时福利",
                        schedule_hint="DAILY 10:00",
                        min_vip_level=0,
                        status="enabled",
                        featured=True,
                        sort_order=2,
                        created_at=now_ts,
                    ),
                    Project(
                        project_key="qinglong:env-checkin",
                        channel="qinglong",
                        category="daily",
                        name="青龙环境变量每日任务",
                        description="自动将绑定凭证同步至青龙环境变量并触发每日定时任务。",
                        bind_type="env",
                        env_name="TD_COOKIE",
                        points_cost=0,
                        priority_cost=0,
                        reward_hint="自动签到",
                        schedule_hint="DAILY 09:00",
                        min_vip_level=0,
                        status="enabled",
                        featured=True,
                        sort_order=3,
                        created_at=now_ts,
                    ),
                    Project(
                        project_key="qinglong:cron-sync",
                        channel="qinglong",
                        category="custom",
                        name="青龙高阶定时脚本托管",
                        description="面向活跃会员的青龙多节点定时任务编排与优先调度服务。",
                        bind_type="direct",
                        env_name="",
                        points_cost=50,
                        priority_cost=30,
                        reward_hint="高阶托管",
                        schedule_hint="CRON 2H",
                        min_vip_level=0,
                        status="enabled",
                        featured=False,
                        sort_order=4,
                        created_at=now_ts,
                    ),
                ]
            )

        # 5. Initial announcement
        ann_count = db.scalar(select(func.count(Announcement.id))) or 0
        if ann_count == 0:
            db.add(
                Announcement(
                    title="TaskDeck v2 控制台上线",
                    content="已启用 Argon2id 安全认证、HKDF 凭据加密、SQLite WAL 原子账本与实时 SSE 通道。",
                    published_at=utc_iso(),
                )
            )

        # 6. Default runtime jobs (standby until scheduler/executor executes)
        job_count = db.scalar(select(func.count(RuntimeJob.id))) or 0
        if job_count == 0:
            now_ts = utc_iso()
            db.add_all(
                [
                    RuntimeJob(
                        job_key="vip.expire_cleanup",
                        name="VIP 过期状态巡检",
                        channel="system",
                        cron_expr="0 * * * *",
                        enabled=True,
                        status="standby",
                        last_summary="待命 · 每小时巡检已过期 VIP 状态",
                        created_at=now_ts,
                    ),
                    RuntimeJob(
                        job_key="ql.sync_tasks",
                        name="青龙环境变量与定时任务同步",
                        channel="qinglong",
                        cron_expr="0 */2 * * *",
                        enabled=True,
                        status="standby",
                        last_summary="待命 · 配置青龙端点后生效",
                        created_at=now_ts,
                    ),
                    RuntimeJob(
                        job_key="yyb.keepalive",
                        name="应用宝会话保活巡检",
                        channel="yyb",
                        cron_expr="0 */6 * * *",
                        enabled=True,
                        status="standby",
                        last_summary="待命 · 配置应用宝端点后生效",
                        created_at=now_ts,
                    ),
                ]
            )

        # 7. Optional .env service_endpoints (standby, NO live network probe during seed)
        ep_count = db.scalar(select(func.count(ServiceEndpoint.id))) or 0
        if ep_count == 0:
            now_ts = utc_iso()
            if settings.ql_url.strip():
                try:
                    ssrf_res = validate_endpoint_url(settings.ql_url, resolve_dns=False)
                    db.add(
                        ServiceEndpoint(
                            kind="qinglong",
                            name=settings.ql_name,
                            base_url=ssrf_res.normalized_url,
                            lan_warning=ssrf_res.lan_warning,
                            enabled=True,
                            status="standby",
                            client_id_enc=encrypt_secret(settings.ql_client_id),
                            client_secret_enc=encrypt_secret(settings.ql_client_secret),
                            username_enc=encrypt_secret(settings.ql_username),
                            password_enc=encrypt_secret(settings.ql_password),
                            last_message="环境变量导入，待测连",
                            created_at=now_ts,
                            updated_at=now_ts,
                        )
                    )
                except AppError as exc:
                    logger.warning("Skipping invalid TASKDECK_QL_URL during seed: %s", exc.message)

            if settings.yyb_url.strip():
                try:
                    ssrf_res = validate_endpoint_url(settings.yyb_url, resolve_dns=False)
                    db.add(
                        ServiceEndpoint(
                            kind="yyb",
                            name=settings.yyb_name,
                            base_url=ssrf_res.normalized_url,
                            lan_warning=ssrf_res.lan_warning,
                            enabled=True,
                            status="standby",
                            integration_token_enc=encrypt_secret(settings.yyb_integration_token),
                            username_enc=encrypt_secret(settings.yyb_username),
                            password_enc=encrypt_secret(settings.yyb_password),
                            last_message="环境变量导入，待测连",
                            created_at=now_ts,
                            updated_at=now_ts,
                        )
                    )
                except AppError as exc:
                    logger.warning("Skipping invalid TASKDECK_YYB_URL during seed: %s", exc.message)
