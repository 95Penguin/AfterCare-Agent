import unittest
from concurrent.futures import ThreadPoolExecutor

from aftercare.plan import (
    ExchangeClosed,
    ExchangeOrder,
    InvalidSelection,
    OrderLine,
    StaleRevision,
)


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.order = ExchangeOrder(
            order_id="ORD-1",
            customer_id="alice",
            lines=(
                OrderLine("keyboard", "linear", ("clicky", "tactile")),
                OrderLine("thermostat", "homekit", ("google-home",)),
            ),
        )
        self.both = {"keyboard": "clicky", "thermostat": "google-home"}

    def test_submit_two_items_in_one_request(self):
        plan = self.order.propose("alice", self.both, expected_revision=0)
        self.assertIsNone(self.order.receipt)
        receipt = self.order.confirm("alice", plan.revision)
        self.assertEqual(dict(receipt.plan.changes), self.both)
        self.assertEqual(self.order.receipt, receipt)

    def test_old_confirmation_cannot_apply_after_user_changes_mind(self):
        first = self.order.propose("alice", self.both, expected_revision=0)
        second = self.order.propose("alice", {"keyboard": "clicky"}, first.revision)
        with self.assertRaises(StaleRevision):
            self.order.confirm("alice", first.revision)
        self.assertIsNone(self.order.receipt)
        receipt = self.order.confirm("alice", second.revision)
        self.assertEqual(dict(receipt.plan.changes), {"keyboard": "clicky"})

    def test_retry_after_lost_response_returns_original_receipt(self):
        plan = self.order.propose("alice", self.both, 0)
        original = self.order.confirm("alice", plan.revision)
        self.assertIs(self.order.confirm("alice", plan.revision), original)
        with self.assertRaises(ExchangeClosed):
            self.order.propose("alice", self.both, plan.revision)

    def test_stale_edit_cannot_replace_newer_plan(self):
        plan = self.order.propose("alice", self.both, 0)
        with self.assertRaises(StaleRevision):
            self.order.propose("alice", {"keyboard": "tactile"}, 0)
        self.assertEqual(self.order.confirm("alice", plan.revision).plan, plan)

    def test_invalid_multi_item_edit_leaves_existing_plan_intact(self):
        plan = self.order.propose("alice", self.both, 0)
        for invalid in (
            {},
            {"missing": "clicky"},
            {"keyboard": "linear"},
            {"keyboard": "tactile", "thermostat": "clicky"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidSelection):
                self.order.propose("alice", invalid, plan.revision)
        self.assertEqual(self.order.confirm("alice", plan.revision).plan, plan)

    def test_input_mutation_does_not_modify_saved_plan(self):
        plan = self.order.propose("alice", self.both, 0)
        self.both.clear()
        receipt = self.order.confirm("alice", plan.revision)
        self.assertEqual(len(receipt.plan.changes), 2)

    def test_confirmation_requires_a_plan(self):
        with self.assertRaises(StaleRevision):
            self.order.confirm("alice", 0)

    def test_other_customer_cannot_edit_confirm_or_replay(self):
        with self.assertRaises(PermissionError):
            self.order.propose("bob", self.both, 0)
        plan = self.order.propose("alice", self.both, 0)
        with self.assertRaises(PermissionError):
            self.order.confirm("bob", plan.revision)
        self.assertIsNone(self.order.receipt)
        self.order.confirm("alice", plan.revision)
        with self.assertRaises(PermissionError):
            self.order.confirm("bob", plan.revision)

    def test_concurrent_confirmation_returns_one_receipt(self):
        plan = self.order.propose("alice", self.both, 0)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(
                pool.map(lambda _: self.order.confirm("alice", plan.revision), range(32))
            )
        self.assertTrue(all(result is self.order.receipt for result in results))
