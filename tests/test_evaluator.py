"""The evaluator fails where the real engine fails, so a test catches it before a run does."""
import unittest

from flowkit import wdl
from flowkit.wdl import WDLError


def ev(expr, **ctx):
    return wdl.ev(expr, ctx)


class Limits(unittest.TestCase):
    def test_substring_needs_start_inside_the_text(self):
        self.assertEqual(ev("substring('abc',1,2)"), "bc")
        for bad in ("substring('',0,0)", "substring('ab',2)", "substring('ab',0,3)"):
            with self.assertRaises(WDLError, msg=bad):
                ev(bad)

    def test_text_longer_than_the_limit(self):
        with self.assertRaises(WDLError):
            ev("concat(outputs('a'),outputs('a'))", outputs={"a": "x" * 70000})

    def test_create_array_needs_an_item(self):
        with self.assertRaises(WDLError):
            ev("createArray()")

    def test_range_needs_a_count(self):
        self.assertEqual(ev("range(0,3)"), [0, 1, 2])
        with self.assertRaises(WDLError):
            ev("range(0,0)")

    def test_if_evaluates_both_branches(self):
        with self.assertRaises(WDLError):
            ev("if(true(),'ok',substring('',1))".replace("true()", "equals(1,1)"))

    def test_json_must_be_json(self):
        with self.assertRaises(WDLError):
            ev("json('not json')")


class Behaviour(unittest.TestCase):
    def test_index_of_ignores_case(self):
        self.assertEqual(ev("indexOf('Hello <TH>','<th')"), 6)

    def test_safe_and_unsafe_property(self):
        ctx = {"outputs": {"o": {"a": {"b": 1}}}}
        self.assertEqual(wdl.ev("outputs('o')?['a']?['b']", ctx), 1)
        self.assertIsNone(wdl.ev("outputs('o')?['x']?['b']", ctx))
        with self.assertRaises(WDLError):
            wdl.ev("outputs('o')['x']", ctx)

    def test_integer_division_truncates_toward_zero(self):
        self.assertEqual(ev("div(-1,3)"), 0)
        self.assertEqual(ev("mod(-1,3)"), -1)

    def test_time_zones(self):
        f = "convertTimeZone('{}','UTC','{}','yyyy-MM-dd HH:mm:ss')"
        self.assertEqual(ev(f.format("2026-01-15T18:30:00Z", "Eastern Standard Time")), "2026-01-15 13:30:00")
        self.assertEqual(ev(f.format("2026-07-15T18:30:00Z", "Eastern Standard Time")), "2026-07-15 14:30:00")
        # the hour daylight saving starts (8 March 2026) and ends (1 November 2026) in a US zone
        self.assertEqual(ev(f.format("2026-03-08T06:59:59Z", "Eastern Standard Time")), "2026-03-08 01:59:59")
        self.assertEqual(ev(f.format("2026-03-08T07:00:00Z", "Eastern Standard Time")), "2026-03-08 03:00:00")
        self.assertEqual(ev(f.format("2026-11-01T05:59:59Z", "Eastern Standard Time")), "2026-11-01 01:59:59")
        self.assertEqual(ev(f.format("2026-11-01T06:00:00Z", "Eastern Standard Time")), "2026-11-01 01:00:00")
        self.assertEqual(ev(f.format("2026-07-15T18:30:00Z", "UTC")), "2026-07-15 18:30:00")

    def test_template_text(self):
        self.assertEqual(wdl.ev_value("a @{concat('b','c')} d", {}), "a bc d")


if __name__ == "__main__":
    unittest.main()
