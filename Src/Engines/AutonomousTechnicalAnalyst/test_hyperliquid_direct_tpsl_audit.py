import unittest

from Src.Engines.AutonomousTechnicalAnalyst.hyperliquid_direct_tpsl_audit import (
    _is_exit_order,
    match_exit_orders,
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
            "coin": "ETH", "side": "B", "isTrigger": True,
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


if __name__ == "__main__":
    unittest.main()
