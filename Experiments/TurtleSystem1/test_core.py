import unittest
from core import Position, unit_quantity, entry_allowed, add_unit, can_add, exit_reason, shadow_outcome

class RulesTest(unittest.TestCase):
    def test_sizing(self):
        self.assertEqual(unit_quantity(10000, 2), 50)
    def test_filter(self):
        self.assertFalse(entry_allowed("WIN"))
        self.assertTrue(entry_allowed("LOSS"))
        self.assertTrue(entry_allowed("WIN", failsafe=True))
    def test_pyramid(self):
        p = Position(1, 2)
        add_unit(p, 100, 10000)
        add_unit(p, 101, 10000)
        self.assertEqual(p.units[0].stop, 97)
        self.assertEqual(p.units[1].stop, 97)
        self.assertEqual(exit_reason(p, 96, 90, 110), "STOP")
    def test_shadow(self):
        self.assertEqual(shadow_outcome(1, 100, 2, 96, 95, 110), "LOSS")
        self.assertEqual(shadow_outcome(1, 100, 2, 103, 104, 110), "WIN")
    def test_limits(self):
        p = Position(1, 2)
        add_unit(p, 100, 10000)
        self.assertTrue(can_add(1, "A", {"A": p}, {"A": "g"}, {"A": "g"}))
        self.assertFalse(can_add(1, "A", {"A": p}, {}, {}))

if __name__ == "__main__":
    unittest.main()
