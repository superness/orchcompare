import unittest

from parser import parse_config


class TestParseConfig(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(parse_config("a=1\nb=hello"), {"a": 1, "b": "hello"})

    def test_whitespace(self):
        self.assertEqual(parse_config("  a  =  1  "), {"a": 1})

    def test_comments_and_blanks(self):
        text = "# comment\n\na=1\n   # indented comment\nb=2\n"
        self.assertEqual(parse_config(text), {"a": 1, "b": 2})

    def test_int_conversion(self):
        out = parse_config("port=8080\nname=server")
        self.assertEqual(out["port"], 8080)
        self.assertIsInstance(out["port"], int)
        self.assertEqual(out["name"], "server")
        self.assertIsInstance(out["name"], str)

    def test_duplicate_keys_last_wins(self):
        self.assertEqual(parse_config("x=1\nx=2"), {"x": 2})

    def test_empty(self):
        self.assertEqual(parse_config(""), {})


if __name__ == "__main__":
    unittest.main()
