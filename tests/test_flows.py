"""The built flows: static checks, then every scenario in the offline engine."""
import copy
import unittest

import build_flows
import scenarios
from flowkit import actions as A
from flowkit import lint, runafter_check


class StaticChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.built = scenarios.flows()

    def test_lint_clean(self):
        for name, d in self.built.items():
            self.assertEqual(lint.lint(d), [], name)

    def test_references_follow_run_after(self):
        for name, d in self.built.items():
            self.assertEqual(runafter_check.check(d), [], name)

    def test_lint_finds_planted_mistakes(self):
        d = copy.deepcopy(self.built["backlog_check"])
        loop = d["actions"]["Read_inbox"]["actions"]
        loop["Set_Emails"]["inputs"]["value"] = "@union(variables('Emails'),body('Get_page')?['value'])"
        loop["Stop"] = A.terminate("Failed", "x", A.after("Set_Uri"))
        d["actions"]["For_each_unit"]["actions"]["If_candidates"]["actions"]["List_rows"]["inputs"]["parameters"][
            "table"] = "NorthPlantAlerts"
        d["actions"]["Result"]["inputs"]["read"] = "@length(variables('Emails')"
        found = " ".join(lint.lint(d))
        for part in ("cannot be set from itself", "Terminate inside a loop", "table must be an expression",
                     "does not parse"):
            self.assertIn(part, found)

    def test_reference_check_finds_a_planted_mistake(self):
        d = copy.deepcopy(self.built["alert_intake"])
        d["actions"]["Text"]["inputs"] = "@outputs('Unit')"          # Unit runs after Text
        self.assertEqual(len(runafter_check.check(d)), 1)

    def test_config_with_a_missing_value_is_refused(self):
        with self.assertRaises(SystemExit):
            build_flows.load_config(scenarios.HERE / "config.example.json")


class Scenarios(unittest.TestCase):
    def test_every_scenario(self):
        for fn in scenarios.ALL:
            s = fn()
            for c in s.checks:
                with self.subTest(scenario=s.name, check=c["label"]):
                    self.assertEqual(c["got"], c["want"])

    def test_next_morning(self):
        m = scenarios.morning()
        self.assertEqual([m[k]["status"] for k in ("backlog", "report", "summary", "health")], ["Succeeded"] * 4)
        self.assertEqual(sorted(scenarios.health(m["site"])), ["answers-summary", "backlog-check", "daily-report", "integrity-audit", "shift-email", "weekly-report"])

    def test_sample_day(self):
        wb, results = scenarios.sample_day()
        self.assertEqual([r["status"] for _, r in results], ["Succeeded"] * 8)
        self.assertEqual([r["result"]["added"] for _, r in results], [1, 1, 1, 1, 0, 2, 1, 1])
        self.assertEqual({t: len(rows) for t, rows in wb.tables.items()},
                         {"NorthPlantAlerts": 3, "EastWorksAlerts": 3, "HarborDepotAlerts": 2})


if __name__ == "__main__":
    unittest.main()
