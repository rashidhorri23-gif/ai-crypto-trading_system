import importlib.util
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).with_name("run_turtle_paper.py")
SPEC = importlib.util.spec_from_file_location("turtle_engine", MODULE_PATH)
ENGINE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ENGINE)


class TurtleIndicatorTests(unittest.TestCase):
    def test_experiment_uses_fifty_assets_and_equal_allocation(self):
        self.assertEqual(ENGINE.TARGET_ASSETS, 50)
        self.assertAlmostEqual(ENGINE.ASSET_ALLOCATION, 200.0)

    def test_base_asset_is_parsed_from_okx_instrument_id(self):
        self.assertEqual(ENGINE.base_from_instrument_id("BTC-USDT-SWAP"), "BTC")
        self.assertEqual(ENGINE.base_from_instrument_id("ETH-USDT"), "ETH")

    def test_swap_validation_uses_instrument_id_base(self):
        spot_bases = {"BTC", "ETH"}
        excluded = {"NVDA"}
        valid = {
            "instId": "BTC-USDT-SWAP",
            "state": "live",
            "settleCcy": "USDT",
            "ctType": "linear",
            "baseCcy": ""
        }
        self.assertTrue(ENGINE.is_eligible_usdt_swap(valid, spot_bases, excluded))
        invalid = dict(valid, instId="NVDA-USDT-SWAP")
        self.assertFalse(ENGINE.is_eligible_usdt_swap(invalid, spot_bases | {"NVDA"}, excluded))

    def make_candles(self, count):
        return [
            {
                "ts": index * 86400000,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 1.0,
                "confirm": "1"
            }
            for index in range(count)
        ]

    def test_atr_uses_wilder_smoothing_and_warmup(self):
        candles = self.make_candles(22)
        values = ENGINE.atr_series(candles, 20)
        self.assertIsNone(values[18])
        self.assertAlmostEqual(values[19], 2.0)
        self.assertAlmostEqual(values[20], 2.0)

    def test_donchian_channel_excludes_signal_candle(self):
        candles = self.make_candles(21)
        candles[20]["high"] = 500.0
        candles[20]["low"] = 1.0
        upper, lower = ENGINE.channel_levels(candles, 20, 20)
        self.assertEqual(upper, 101.0)
        self.assertEqual(lower, 99.0)

    def test_channel_requires_full_lookback(self):
        candles = self.make_candles(9)
        upper, lower = ENGINE.channel_levels(candles, 8, 10)
        self.assertIsNone(upper)
        self.assertIsNone(lower)


if __name__ == "__main__":
    unittest.main()
