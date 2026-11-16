"""订单流单测：CRUD、三个官方动作（RPC 打桩）、状态与校验。

    python3 test_xiaocan_orders.py
"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

import core
import xiaocan_methods as methods
import xiaocan_orders as orders


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old = (core.DATA_DIR, core.DB_PATH)
        core.DATA_DIR, core.DB_PATH = self._tmp.name, os.path.join(self._tmp.name, "panel.db")
        core.close_db()
        core.init_db()
        orders.ensure_tables()
        core.insert("accounts", {"user_id": 1, "nickname": "t", "account_info": "9001",
                                 "xc_user_id": "8002", "access_token": "tok", "status": "enabled",
                                 "bind_time": core.iso(), "created_time": core.iso(),
                                 "updated_time": core.iso()})
        self.account_id = core.query_one("SELECT id FROM accounts")["id"]
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        core.close_db()
        core.DATA_DIR, core.DB_PATH = self._old
        self._tmp.cleanup()

    def make(self, **kw) -> dict:
        payload = {"store_name": "测试店", "platform": "meituan", "order_money": 30,
                   "rebate_money": 12.5, "order_type": 0, "rebate_ratio": 0}
        payload.update(kw)
        return orders.create_order(kw.pop("account_id", self.account_id), payload)


class CrudTests(Base):
    def test_create_and_list(self) -> None:
        order = self.make()
        self.assertEqual(order["store_name"], "测试店")
        self.assertEqual(len(orders.list_orders(None)), 1)
        self.assertEqual(orders.list_orders([self.account_id])[0]["id"], order["id"])
        self.assertEqual(orders.list_orders([999]), [])

    def test_status_and_platform_validated(self) -> None:
        with self.assertRaises(ValueError):
            orders.create_order(self.account_id, {"store_name": "x", "status": "wat"})
        with self.assertRaises(ValueError):
            orders.create_order(self.account_id, {"store_name": "x", "platform": "pdd"})
        # taobao 是历史叫法，按开源版口径归到饿了么
        self.assertEqual(orders.create_order(self.account_id,
                                             {"store_name": "z", "platform": "taobao"})["platform"], "eleme")
        self.assertEqual(orders.create_order(self.account_id,
                                             {"store_name": "y", "platform": "jd"})["platform"], "jingdong")

    def test_store_name_required(self) -> None:
        with self.assertRaises(ValueError):
            orders.create_order(self.account_id, {"store_name": "  "})

    def test_update_and_delete(self) -> None:
        order = self.make()
        updated = orders.update_order(order["id"], {"status": "completed", "rebate_money": 20})
        self.assertEqual(updated["status"], "completed")
        self.assertEqual(updated["rebate_money"], 20)
        self.assertTrue(orders.delete_order(order["id"]))
        self.assertIsNone(orders.get_order(order["id"]))


class SyncOrderTests(Base):
    def test_sync_imports_real_order_and_updates_status(self) -> None:
        account = dict(core.query_one("SELECT * FROM accounts WHERE id=?", (self.account_id,)))
        raw = {
            "order_id_str": "90000001",
            "promotion_order_id": 90000001,
            "store_platform": 2,
            "store_platform_order_money": 3590,
            "user_rebate": 1800,
            "order_status": 1,
            "order_time": 1793680000,
            "platform_order_id": "ELM-1",
            "store_promotion": {"store": {"name": "同步测试店"}},
        }
        with mock.patch.object(methods, "call", return_value={"order_list": [raw]}) as call:
            self.assertEqual(orders.sync_account_orders(account), 1)
        body = call.call_args.args[2]
        self.assertEqual(body, {"order_status": 99, "offset": 0, "number": 50})
        imported = orders.list_orders([self.account_id])[0]
        self.assertEqual(imported["store_name"], "同步测试店")
        self.assertEqual(imported["platform"], "eleme")
        self.assertEqual(imported["order_money"], 35.9)
        self.assertEqual(imported["rebate_money"], 18.0)
        self.assertEqual(imported["status"], "auditing")

        raw["order_status"] = 2
        raw["user_rebate"] = 2000
        with mock.patch.object(methods, "call", return_value={"order_list": [raw]}):
            orders.sync_account_orders(account)
        updated = orders.list_orders([self.account_id])[0]
        self.assertEqual(updated["status"], "completed")
        self.assertEqual(updated["rebate_money"], 20.0)
        self.assertTrue(updated["settled_time"])

    def test_filters_by_account_platform_and_keyword(self) -> None:
        self.make(store_name="咖啡店", platform="meituan", order_sn="MT-1")
        self.make(store_name="奶茶店", platform="eleme", order_sn="EL-2")
        self.assertEqual(len(orders.list_orders(None, platform="eleme")), 1)
        self.assertEqual(len(orders.list_orders(None, keyword="咖啡")), 1)
        self.assertEqual(orders.list_orders([999], account_id=self.account_id), [])

    def test_sync_continues_after_one_account_fails(self) -> None:
        accounts = [{"id": 1}, {"id": 2}]
        with mock.patch.object(orders, "sync_account_orders", side_effect=[RuntimeError("坏凭据"), 3]):
            result = orders.sync_orders(accounts)
        self.assertEqual(result["synced"], 3)
        self.assertEqual(result["errors"][0]["account_id"], 1)


class SubmitPlatformIdTests(Base):
    def test_body_and_local_status(self) -> None:
        order = self.make(order_sn="abc12345678")
        with mock.patch.object(methods, "call", return_value={"ok": True}) as call:
            orders.submit_platform_order_id(order["id"], "MT-999")
        body = call.call_args.args[2]
        self.assertEqual(call.call_args.args[1], "submit_platform_order_id")
        self.assertEqual(body["promotion_order_id"], 12345678, "从 order_sn 尾部取活动订单号")
        self.assertEqual(body["platform_order_id"], "MT-999")
        self.assertEqual(body["order_type"], 0)
        self.assertEqual(orders.get_order(order["id"])["status"], "auditing")

    def test_uses_stored_promotion_order_id_first(self) -> None:
        order = self.make()
        core.execute("UPDATE xc_orders SET promotion_order_id=? WHERE id=?", (555666, order["id"]))
        with mock.patch.object(methods, "call", return_value={}) as call:
            orders.submit_platform_order_id(order["id"], "X1")
        self.assertEqual(call.call_args.args[2]["promotion_order_id"], 555666)

    def test_rejects_second_platform_id(self) -> None:
        order = self.make(order_sn="abc12345678")
        with mock.patch.object(methods, "call", return_value={}):
            orders.submit_platform_order_id(order["id"], "A1")
        with self.assertRaises(ValueError):
            orders.submit_platform_order_id(order["id"], "B2")

    def test_requires_promotion_order_id(self) -> None:
        order = self.make(order_sn="no-digits")
        with self.assertRaises(ValueError):
            orders.submit_platform_order_id(order["id"], "A1")


class DelayVoucherTests(Base):
    def test_meituan_and_eleme_task_type(self) -> None:
        meituan = self.make(order_sn="abc12345678")
        eleme = self.make(order_sn="abc87654321", platform="eleme")
        with mock.patch.object(methods, "call", return_value={}) as call:
            orders.delay_voucher(meituan["id"])
            self.assertEqual(call.call_args.args[2]["task_type"], 4)
            orders.delay_voucher(eleme["id"])
            self.assertEqual(call.call_args.args[2]["task_type"], 3)

    def test_ratio_order_rejected(self) -> None:
        order = self.make(order_sn="abc12345678", rebate_ratio=0.12)
        with self.assertRaises(ValueError) as caught:
            orders.delay_voucher(order["id"])
        self.assertIn("比例", str(caught.exception))


class UseFreeCardTests(Base):
    def test_needs_platform_order_id(self) -> None:
        order = self.make(order_sn="abc12345678")
        with self.assertRaises(ValueError):
            orders.use_free_card(order["id"])

    def test_uses_card_from_upstream(self) -> None:
        order = self.make(order_sn="abc12345678", platform="eleme")
        core.execute("UPDATE xc_orders SET platform_order_id=? WHERE id=?", ("E-777", order["id"]))
        results = [{"info": {"had": True, "user_free_card_id": 321}}, {"ok": True}]
        with mock.patch.object(methods, "call", side_effect=results) as call:
            out = orders.use_free_card(order["id"])
        self.assertEqual(out["user_free_card_id"], 321)
        body = call.call_args.args[2]
        self.assertEqual(body["order_no"], "E-777")
        self.assertEqual(body["order_business"], 2, "饿了么传 2")
        self.assertEqual(body["user_free_card_id"], 321)

    def test_no_card_available(self) -> None:
        order = self.make(order_sn="abc12345678")
        core.execute("UPDATE xc_orders SET platform_order_id=? WHERE id=?", ("M-1", order["id"]))
        with mock.patch.object(methods, "call", return_value={"info": {"had": False}}):
            with self.assertRaises(ValueError) as caught:
                orders.use_free_card(order["id"])
        self.assertIn("没有可用的免单卡", str(caught.exception))


class StatusFlowTests(Base):
    def test_notify_only_when_status_changes(self) -> None:
        order = self.make()
        with mock.patch("notify.notify_account_async") as notify_call:
            orders.update_order(order["id"], {"note": "改了备注"})
            self.assertEqual(notify_call.call_count, 0, "只改备注不该打扰用户")
            orders.update_order(order["id"], {"status": "pending"})
            self.assertEqual(notify_call.call_count, 0, "状态没变也不算变化")
            orders.update_order(order["id"], {"status": "completed"})
        self.assertEqual(notify_call.call_count, 1)

    def test_notification_uses_readable_labels(self) -> None:
        order = self.make(store_name="测试披萨店")
        with mock.patch("notify.notify_account_async") as notify_call:
            orders.update_order(order["id"], {"status": "auditing"})
        account_id, title, content = notify_call.call_args.args
        self.assertEqual(account_id, self.account_id)
        self.assertIn("状态", title)
        self.assertIn("测试披萨店", content)
        self.assertIn("待提交 → 审核中", content)

    def test_settled_time_filled_once_on_terminal_status(self) -> None:
        order = self.make()
        orders.update_order(order["id"], {"status": "completed"})
        self.assertTrue(orders.get_order(order["id"])["settled_time"], "进终态应补结算时间")

        other = self.make()
        core.execute("UPDATE xc_orders SET settled_time=? WHERE id=?", ("2026-01-01T00:00:00+08:00", other["id"]))
        orders.update_order(other["id"], {"status": "rejected"})
        self.assertEqual(orders.get_order(other["id"])["settled_time"], "2026-01-01T00:00:00+08:00",
                         "人工纠正过的结算时间不能被覆盖")

    def test_submit_id_change_also_notifies(self) -> None:
        """提交单号会把状态推进到审核中，同样该有一次通知。"""
        order = self.make(order_sn="abc12345678")
        with mock.patch.object(methods, "call", return_value={}), \
             mock.patch("notify.notify_account_async") as notify_call:
            orders.submit_platform_order_id(order["id"], "MT-1")
        self.assertEqual(notify_call.call_count, 1)


if __name__ == "__main__":
    unittest.main()
