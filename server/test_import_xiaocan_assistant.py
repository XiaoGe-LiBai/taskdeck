"""独立小蚕面板数据迁移：隔离临时库，不读真实数据。

    python3 test_import_xiaocan_assistant.py
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import core
from tools import import_xiaocan_assistant as imp


SOURCE_SCHEMA = """
CREATE TABLE accounts (
  key TEXT PRIMARY KEY, silk_id TEXT, nickname TEXT, avatar TEXT, token TEXT,
  vip_level INTEGER DEFAULT 0, is_active INTEGER DEFAULT 1, created_at TEXT,
  updated_at TEXT, user_id TEXT DEFAULT '', is_plus INTEGER DEFAULT 0,
  expires_at TEXT, notify_mode TEXT DEFAULT 'global', notify_config TEXT DEFAULT '{}',
  platform TEXT DEFAULT 'xiaocan', meituan_token TEXT DEFAULT '',
  meituan_nickname TEXT DEFAULT ''
);
CREATE TABLE task_configs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, account_key TEXT, task_id TEXT,
  enabled INTEGER DEFAULT 0, cron_time TEXT, params TEXT,
  UNIQUE(account_key, task_id)
);
CREATE TABLE orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT, account_key TEXT, order_sn TEXT UNIQUE,
  platform_order_id TEXT, store_id TEXT, store_name TEXT, platform TEXT,
  order_money REAL, rebate_money REAL, status TEXT, condition TEXT,
  reject_reason TEXT, created_at TEXT, updated_at TEXT, promotion_order_id INTEGER,
  order_type INTEGER DEFAULT 0, rebate_ratio REAL DEFAULT 0
);
CREATE TABLE job_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, account_key TEXT,
  task_id TEXT, status TEXT, output TEXT, created_at TEXT
);
CREATE TABLE meituan_accounts (
  key TEXT PRIMARY KEY, nickname TEXT, token TEXT, created_at TEXT
);
"""


class ImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="xc-import-")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(core.close_db)
        self.old = (core.DATA_DIR, core.DB_PATH)
        core.close_db()
        core.DATA_DIR = self.tmp.name
        core.DB_PATH = str(Path(self.tmp.name) / "panel.db")
        core.init_db()
        core.insert("users", {
            "email": "owner@example.com",
            "password_hash": "x",
            "nickname": "owner",
            "role": "admin",
            "channel": "xiaocan",
            "status": "normal",
            "invite_code": "ABC123",
            "created_time": core.iso(),
        })
        self.source = Path(self.tmp.name) / "source.db"
        src = sqlite3.connect(self.source)
        src.executescript(SOURCE_SCHEMA)
        src.execute(
            "INSERT INTO accounts (key,silk_id,nickname,token,vip_level,is_active,created_at,updated_at,user_id,platform,meituan_token) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("acc_1", "9001", "旧账号", "tok", 5, 1, "2026-01-01T00:00:00+08:00",
             "2026-01-02T00:00:00+08:00", "8002", "xiaocan", "mt-token"),
        )
        src.execute("INSERT INTO task_configs (account_key,task_id,enabled,cron_time,params) VALUES (?,?,?,?,?)",
                    ("acc_1", "checkin", 1, "09:35", "{}"))
        src.execute("INSERT INTO task_configs (account_key,task_id,enabled,cron_time,params) VALUES (?,?,?,?,?)",
                    ("acc_1", "redpack_rain", 1, "10:00", json.dumps({"click_num": 11})))
        src.execute(
            "INSERT INTO orders (account_key,order_sn,store_name,platform,order_money,rebate_money,status,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            ("acc_1", "SN-1", "测试店", "meituan", 25, 8, "completed",
             "2026-01-03T00:00:00+08:00", "2026-01-04T00:00:00+08:00"),
        )
        src.execute("INSERT INTO job_logs (job_id,account_key,task_id,status,output,created_at) VALUES (?,?,?,?,?,?)",
                    ("j1", "acc_1", "checkin", "success", "done", "2026-01-05T00:00:00+08:00"))
        src.commit()
        src.close()

    def tearDown(self) -> None:
        core.close_db()
        core.DATA_DIR, core.DB_PATH = self.old

    def owner(self) -> dict:
        return dict(core.query_one("SELECT * FROM users WHERE email='owner@example.com'"))

    def test_dry_run_reports_without_writes(self) -> None:
        src = imp.open_source(self.source)
        accounts = imp._source_accounts(src)
        account_id, _ = imp._upsert_account(
            self.owner()["id"], accounts[0], dry_run=True, overwrite=False,
        )
        self.assertEqual(account_id, 0)
        self.assertEqual(core.query_one("SELECT COUNT(*) AS n FROM accounts")["n"], 0)
        src.close()

    def test_apply_migrates_account_tasks_orders_logs_and_meituan(self) -> None:
        src = imp.open_source(self.source)
        accounts = imp._source_accounts(src)
        account_id, _ = imp._upsert_account(
            self.owner()["id"], accounts[0], dry_run=False, overwrite=False,
        )
        self.assertGreater(account_id, 0)
        account_map = {"acc_1": account_id}

        task_count, notes = imp.migrate_task_configs(src, account_map, dry_run=False)
        order_done, order_skipped = imp.migrate_orders(src, account_map, dry_run=False)
        log_count = imp.migrate_job_logs(src, account_map, dry_run=False)
        meituan_done, _ = imp.migrate_meituan(src, account_map, accounts, dry_run=False)

        self.assertEqual(task_count, 2)
        self.assertEqual(notes, [])
        self.assertEqual(order_done, 1)
        self.assertEqual(order_skipped, 0)
        self.assertEqual(log_count, 1)
        self.assertEqual(meituan_done, 1)

        account = dict(core.query_one("SELECT * FROM accounts WHERE id=?", (account_id,)))
        self.assertEqual(account["account_info"], "9001")
        self.assertEqual(account["xc_user_id"], "8002")
        self.assertEqual(account["vip_level"], 5)

        features = {
            row["feature_name"]: bool(row["enabled"])
            for row in core.query("SELECT * FROM account_features WHERE account_id=?", (account_id,))
        }
        self.assertTrue(features["每日签到"])
        self.assertTrue(core.query_one(
            "SELECT enabled FROM automation_flags WHERE account_id=? AND task_key='redpack_rain'",
            (account_id,),
        )["enabled"])
        params = json.loads(core.query_one(
            "SELECT params FROM automation_params WHERE account_id=? AND task_key='redpack_rain'",
            (account_id,),
        )["params"])
        self.assertEqual(params["click_num"], 11)

        order = dict(core.query_one("SELECT * FROM xc_orders WHERE order_sn='SN-1'"))
        self.assertEqual(order["account_id"], account_id)
        self.assertEqual(order["rebate_money"], 8)

        log = dict(core.query_one("SELECT * FROM xc_job_logs"))
        self.assertEqual(log["kind"], "checkin")
        self.assertEqual(log["message"], "done")
        self.assertEqual(core.query_one("SELECT COUNT(*) AS n FROM xc_meituan_accounts")["n"], 1)
        src.close()


if __name__ == "__main__":
    unittest.main()
