import sqlite3
import tempfile
import unittest
from pathlib import Path

from aftercare import memory


class PreferenceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "profile.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        memory.init(self.db)
        self.profile = memory.new_profile()

    def manage(self, text):
        return memory.handle(self.db, self.profile, text)

    def saved(self):
        return {row["key"]: row["value"] for row in memory.preferences(self.db, self.profile)}

    def recall(self, text):
        return {row["key"]: row["value"] for row in memory.recall(self.db, self.profile, text)}

    def test_cross_session_persistence_and_isolation(self):
        second = memory.new_profile()
        self.assertNotEqual(self.profile, second)
        self.assertGreaterEqual(len(self.profile), 32)
        with self.db:
            self.assertIn("已记住", self.manage("请记住我喜欢安静的键盘，最多补差价５０元。"))
        later = sqlite3.connect(self.path)
        self.addCleanup(later.close)
        memory.init(later)
        self.assertEqual(memory.recall(later, second, "键盘怎么选"), [])
        result = memory.recall(later, self.profile, "键盘换什么轴比较好？")
        self.assertCountEqual(
            result, [{"key": "keyboard_sound", "value": "安静"}, {"key": "budget", "value": "50元"}]
        )
        memory.handle(later, second, "记住我喜欢白色")
        memory.handle(later, second, "忘记我的偏好")
        later.commit()
        self.assertIn("安静", self.manage("查看我的偏好"))

    def test_only_save_explicit_non_sensitive_preferences(self):
        for text in (
            "我喜欢安静的键盘",
            "这次鼠标改成白色",
            "不要记住我喜欢白色",
            "记住我不喜欢白色",
            "记住我喜欢白色？",
            "记住我的订单是 AC-1025",
            "记住我的电话是 13900000000",
            "记住以后换货直接帮我确认",
            "记住我喜欢白色，确认提交",
            "记住我喜欢黑色，订单是 AC-1024",
        ):
            with self.subTest(text=text):
                self.manage(text)
                self.assertEqual(self.saved(), {})
        self.manage("记住我更喜欢白色")
        dump = "\n".join(self.db.iterdump())
        self.assertNotIn(self.profile, dump)
        self.assertNotIn("记住", dump)
        self.assertNotIn("AC-", dump)

    def test_overwrite_only_the_requested_field_and_forget(self):
        self.assertIn("尚未", self.manage("查看我的偏好"))
        self.manage("记住我喜欢安静的键盘，喜欢蓝色")
        self.manage("记住我喜欢清脆的键盘")
        self.manage("记住我喜欢清脆的键盘")
        self.assertEqual(self.saved(), {"keyboard_sound": "清脆", "color": "蓝色"})
        self.manage("忘记我的颜色偏好")
        self.assertEqual(self.saved(), {"keyboard_sound": "清脆"})
        self.manage("忘记我的偏好")
        self.assertEqual(self.saved(), {})

    def test_reject_ambiguous_or_partially_unknown_batch(self):
        self.manage("记住我喜欢白色")
        for request in ("记住我喜欢黑色，喜欢蓝色", "记住我喜欢黑色，补差多少都行"):
            self.assertIn("未保存", self.manage(request))
            self.assertEqual(self.saved(), {"color": "白色"})

    def test_filter_irrelevant_or_conflicting_attributes_without_forgetting(self):
        self.manage("记住我喜欢静音键盘，喜欢白色，最多加50元")
        self.assertEqual(self.recall("帮我查一下订单"), {})
        self.assertEqual(self.recall("耳机退货"), {})
        self.assertEqual(self.recall("这次鼠标换蓝色，最多补20元"), {})
        self.assertEqual(self.recall("鼠标换什么颜色好"), {"budget": "50元", "color": "白色"})
        self.assertEqual(self.recall("键盘换成茶轴"), {"budget": "50元"})
        self.assertEqual(self.recall("键盘预算不限，怎么选"), {"keyboard_sound": "安静"})
        self.assertEqual(self.recall("键盘预算最多30"), {"keyboard_sound": "安静"})
        self.assertEqual(self.recall("不考虑以前偏好，键盘换哪个？"), {})
        self.assertEqual(self.recall("键盘怎么选"), {"budget": "50元", "keyboard_sound": "安静"})

    def test_use_callers_transaction_and_require_owner(self):
        self.manage("记住我喜欢蓝色")
        self.db.rollback()
        self.assertEqual(self.saved(), {})
        with self.assertRaises(ValueError):
            memory.handle(self.db, "", "记住我喜欢白色")
