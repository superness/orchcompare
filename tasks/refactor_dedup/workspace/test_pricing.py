import unittest

from pricing import price_regular, price_member, price_vip


class TestPricing(unittest.TestCase):
    def test_regular(self):
        self.assertAlmostEqual(price_regular(100), 110.0, places=2)

    def test_member(self):
        self.assertAlmostEqual(price_member(100), 99.0, places=2)

    def test_vip(self):
        self.assertAlmostEqual(price_vip(100), 82.5, places=2)

    def test_regular_small(self):
        self.assertAlmostEqual(price_regular(9.99), 10.99, places=2)

    def test_member_zero(self):
        self.assertAlmostEqual(price_member(0), 0.0, places=2)


if __name__ == "__main__":
    unittest.main()
