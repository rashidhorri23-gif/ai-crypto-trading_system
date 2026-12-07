import unittest

from Src.Engines.AutonomousTechnicalAnalyst.hyperliquid_direct_tpsl_audit import (
    _is_exit_order,
    flatten_frontend_orders,
    match_exit_orders,
    summarize_historical_exit_orders,
)


class HyperliquidDirectAuditTests(unittest.TestCase):
    def test_only_active_reduce_only_trigger_tp_sl_orders_are_candidates(self):
        self.assertTrue(_is_exit_order({
            "isTrigger": True, "reduceOnly": True, "isPositionTpsl": True,
            "triggerPx": "65000", "orderType": "Stop Market",
        }))
        self.assertFalse(_is_exit_order({
            "isTrigger": True, "reduceOnly": False, "isPositionTpsl": True,
            "triggerPx": "65000", "orderType": "Stop Market",
        }))
        self.assertFalse(_is_exit_order({
            "isTrigger": False, "reduceOnly": True, "triggerPx": "65000",
            "orderType": "Limit",
        }))

    def test_matches_exit_order_to_position_coin_and_closing_side(self):
        positions = [{"symbol": "BTCUSDT", "side": "LONG"}]
        orders = [{
            "coin": "BTC", "side": "A", "isTrigger": True,
            "reduceOnly": True, "isPositionTpsl": True,
            "triggerPx": "65000", "orderType": "Stop Market", "oid": 123,
        }]
        matched, unmatched = match_exit_orders(positions, orders)
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["classification"], "MATCHED_EXIT_ORDER")
        self.assertEqual(matched[0]["trigger_price"], "65000")
        self.assertEqual(unmatched, [])

    def test_does_not_match_opposite_or_ambiguous_positions(self):
        orders = [{
            "coin": "ETH", "side": "A", "isTrigger": True,
            "reduceOnly": True, "isPositionTpsl": True,
            "triggerPx": "3000", "orderType": "Take Profit Market",
        }]
        matched, unmatched = match_exit_orders(
            [{"symbol": "ETHUSD", "side": "SHORT"}], orders
        )
        self.assertEqual(matched, [])
        self.assertEqual(unmatched[0]["classification"], "UNMATCHED_EXIT_ORDER")

        matched, unmatched = match_exit_orders(
            [{"symbol": "ETHUSD", "side": "LONG"}, {"symbol": "ETHUSDT", "side": "LONG"}],
            orders,
        )
        self.assertEqual(matched, [])
        self.assertEqual(unmatched[0]["classification"], "AMBIGUOUS_MATCH")

    def test_flattens_and_deduplicates_nested_child_tpsl_orders(self):
        child = {
            "coin": "BTC", "side": "A", "isTrigger": True, "reduceOnly": True,
            "isPositionTpsl": False, "triggerPx": "65000",
            "orderType": "Stop Market", "oid": 456, "children": [],
        }
        parent = {"coin": "BTC", "side": "B", "oid": 100, "children": [child]}
        flattened = flatten_frontend_orders([parent, child])
        self.assertEqual([x["oid"] for x in flattened], [100, 456])
        matched, unmatched = match_exit_orders([{"symbol": "BTCUSD", "side": "LONG"}], [parent, child])
        self.assertEqual(len(matched), 1)
        self.assertEqual(unmatched, [])

    def test_summarizes_historical_exit_orders_by_status(self):
        records = [
            {"order": {"coin": "ETH", "side": "A", "isTrigger": True,
                "reduceOnly": True, "triggerPx": "3000",
                "orderType": "Take Profit Market", "oid": 1},
             "status": "triggered", "statusTimestamp": 100},
            {"order": {"coin": "ETH", "side": "A", "isTrigger": True,
                "reduceOnly": True, "triggerPx": "2800",
                "orderType": "Stop Market", "oid": 2},
             "status": "canceled", "statusTimestamp": 200},
            {"order": {"coin": "ETH", "side": "A", "isTrigger": False,
                "reduceOnly": False, "triggerPx": "0",
                "orderType": "Limit", "oid": 3},
             "status": "filled", "statusTimestamp": 300},
        ]
        summary = summarize_historical_exit_orders(records)
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["by_status"], {"canceled": 1, "triggered": 1})
        self.assertEqual(len(summary["examples"]), 2)


if __name__ == "__main__":
    unittest.main()
