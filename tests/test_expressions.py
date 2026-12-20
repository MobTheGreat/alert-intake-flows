"""The email-reading expressions, one at a time, in the offline evaluator."""
import unittest

from flowkit import expressions as X
from flowkit import wdl


def ev(expr, **ctx):
    return wdl.ev(expr, ctx)


class AlertTime(unittest.TestCase):
    def at(self, raw):
        return ev(X.alert_time(X.lit(raw), "'FALLBACK'"))

    def test_tool_format(self):
        self.assertEqual(self.at("Mon Mar 02 09:14:07 2026"), "2026-03-02 09:14:07")
        self.assertEqual(self.at("Thu Dec 31 23:59:59 2026"), "2026-12-31 23:59:59")

    def test_one_digit_day_with_two_spaces(self):
        self.assertEqual(self.at("Mon Mar  2 09:14:07 2026"), "2026-03-02 09:14:07")

    def test_already_a_date(self):
        self.assertEqual(self.at("2026-03-02 09:14:07"), "2026-03-02 09:14:07")
        self.assertEqual(self.at("2026-03-02T09:14:07"), "2026-03-02 09:14:07")

    def test_anything_else_falls_back(self):
        for raw in ("", "yesterday", "Mon Xyz 02 09:14:07 2026", "1772442847", "a b c d e", "Mon Mar 02 2026"):
            self.assertEqual(self.at(raw), "FALLBACK", raw)


class Cells(unittest.TestCase):
    def test_cell_text(self):
        for raw, want in ((">plain</td>", "plain"), (' style="x">  padded </td>', "padded"),
                          ("><b>bold</b></td>", "bold"), (">a &amp; b &lt;c&gt; &#39;d&#39;</td>", "a & b <c> 'd'"),
                          ("></td>", ""), ("", "")):
            self.assertEqual(ev(X.cell_text(X.lit(raw))), want, raw)

    def test_cell_text_of_nothing(self):
        self.assertEqual(ev(X.cell_text("outputs('none')"), outputs={"none": None}), "")

    def test_col_index(self):
        h = "'|severity|host|rule_name|alert_time|'"
        self.assertEqual(ev(X.col_index(h, X.RESULT_COLUMNS["s"])), 0)
        self.assertEqual(ev(X.col_index(h, X.RESULT_COLUMNS["r"])), 2)
        self.assertEqual(ev(X.col_index(h, X.RESULT_COLUMNS["t"])), 3)
        self.assertEqual(ev(X.col_index(h, X.RESULT_COLUMNS["ev"])), -1)
        self.assertEqual(ev(X.col_index("'||'", X.RESULT_COLUMNS["t"])), -1)

    def test_result_value(self):
        cells = X.table_cells("'<tr><td>one</td><td>two</td></tr>'")
        self.assertEqual(ev(X.result_value(cells, "1")), "two")
        self.assertEqual(ev(X.result_value(cells, "5")), "")      # a short row
        self.assertEqual(ev(X.result_value(cells, "-1")), "")     # a column the table does not have


class ResultsTable(unittest.TestCase):
    def table(self, body):
        return ev(X.results_table("outputs('b')"), outputs={"b": body})

    def test_layout_table_before_it_is_left_out(self):
        body = ("<table><tr><td>logo</td></tr></table><p>x</p><TABLE><TR><TH>time</TH></TR><TR><TD>1</TD></TR>"
                "</TABLE><p>footer</p>")
        self.assertEqual(self.table(body), "<tr><th>time</TH></TR><tr><td>1</TD></TR></TABLE")

    def test_no_table(self):
        self.assertEqual(self.table("<p>no table here</p>"), " ")
        self.assertEqual(self.table(""), " ")

    def test_table_cut_off(self):
        self.assertEqual(self.table("<table><tr><th>time</th></tr><tr><td>1</td>"),
                         "<tr><th>time</th></tr><tr><td>1</td> ")


class SmallOnes(unittest.TestCase):
    def test_severity(self):
        for raw, want in (("high", "High"), ("CRITICAL", "Critical"), ("high, medium", "High"), ("medium", "Medium"),
                          ("", ""), ("x", "X")):
            self.assertEqual(ev(X.severity(X.lit(raw))), want, raw)

    def test_rule_split(self):
        r = X.lit("DEMO-0101 - Sample rule - with a dash")
        self.assertEqual(ev(X.rule_id(r)), "DEMO-0101")
        self.assertEqual(ev(X.rule_name(r)), "Sample rule - with a dash")
        for raw in ("No id here", "", "x", "ends with - "):
            self.assertEqual(ev(X.rule_id(X.lit(raw))), "ends with" if raw.startswith("ends") else "", raw)
        self.assertEqual(ev(X.rule_name(X.lit("No id here"))), "No id here")
        self.assertEqual(ev(X.rule_name(X.lit(""))), "")

    def test_sheet_time(self):
        self.assertEqual(ev(X.sheet_time("'2026-03-02T09:14:07.000Z'")), "2026-03-02 09:14:07")
        self.assertEqual(ev(X.sheet_time("'2026-03-02 09:14:07'")), "2026-03-02 09:14:07")
        self.assertEqual(ev(X.sheet_time("outputs('none')"), outputs={"none": None}), "")

    def test_capped(self):
        self.assertEqual(ev(X.capped("'abcdef'", 4)), "abcd")
        self.assertEqual(ev(X.capped("'ab'", 4)), "ab")
        self.assertEqual(ev(X.capped("''", 4)), "")

    def test_alert_key(self):
        self.assertEqual(ev(X.alert_key("'EV-1'", "'R'", "'N'", "'T'")), "#EV|EV-1")
        self.assertEqual(ev(X.alert_key("''", "'R'", "'N'", "'T'")), "R|N|T")


if __name__ == "__main__":
    unittest.main()
