import asyncio, contextlib, copy, io, json, tempfile, unittest
from pathlib import Path

import demo
import devteam as d

OFFICE = {"monthly_costs_usd": {"rent": 1600}, "working_hours_per_month": 160, "your_hourly_rate_usd": 50}


def go(client, **kw):
    root = Path(tempfile.mkdtemp())
    with contextlib.redirect_stdout(io.StringIO()):
        return (*asyncio.run(d.run(client, "job", "t", root, OFFICE, "local", **kw)), root)


def variant(**by_role):
    def r(system, prompt):
        for key, fn in by_role.items():
            if key in system:
                return fn(prompt)
        return copy.deepcopy(demo.reply(system, prompt))
    return demo.DemoClient(r, 0.02)


class TeamTests(unittest.TestCase):
    def test_full_run_fixes_bug_in_parallel(self):
        c = demo.DemoClient(delay=0.05)
        run_dir, res, a, _ = go(c)
        self.assertEqual((res["status"], res["fix_rounds"], c.peak), ("READY", 1, 3))
        events = [json.loads(x) for x in (run_dir / "log.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual([e["passed"] for e in events if e["event"] == "test_run"], [False, True])
        ends = [e for e in events if e["event"] == "agent_end"]
        self.assertAlmostEqual(sum(e["cost_usd"] for e in ends), a["ai_usd"], places=5)
        self.assertTrue(all(e["response"] for e in ends))

    def test_office_and_personal_costs(self):
        _, _, a, root = go(demo.DemoClient(delay=0), my_hours=2)
        self.assertAlmostEqual(a["office_usd"], 20, places=1)
        self.assertEqual(a["your_time_usd"], 100)
        self.assertAlmostEqual(a["total_usd"], a["ai_usd"] + a["office_usd"] + 100)
        self.assertEqual(len((root / "ledger.csv").read_text().splitlines()), 2)

    def test_budget_never_exceeded(self):
        for cap in (0.05, 0.17, 0.35):
            run_dir, res, a, _ = go(demo.DemoClient(delay=0), max_usd=cap)
            self.assertLessEqual(a["ai_usd"], cap)
        _, res, _, _ = go(demo.DemoClient(delay=0), max_usd=0.05)
        self.assertEqual(res["status"], "STOPPED")
        self.assertIn("BudgetExceeded", res["error"])

    def test_never_ready_with_failing_tests(self):
        _, res, _, _ = go(variant(debugger=lambda p: {"diagnosis": "", "tests_wrong": False, "files": []}))
        self.assertEqual((res["status"], res["tests_passed"]), ("NEEDS WORK", False))

    def test_no_tests_is_a_failure(self):
        c = variant(**{"You are the tester": lambda p: {"files": [], "notes": ""}})
        self.assertEqual(go(c)[1]["status"], "NEEDS WORK")

    def test_ux_blocker_holds_release(self):
        c = variant(**{"ease of use": lambda p: {"issues": [{"severity": "blocker", "file": "cli.py", "issue": "x", "fix": "y"}]}})
        self.assertEqual(go(c)[1]["status"], "NEEDS WORK")

    def test_ownership(self):
        evil = {"files": [{"path": "calc.py", "content": "x"}, {"path": "tests/test_calc.py", "content": "x"}],
                "diagnosis": "", "tests_wrong": False}
        run_dir, *_ = go(variant(debugger=lambda p: evil), max_fixes=1)
        self.assertEqual((run_dir / "app/tests/test_calc.py").read_text(), demo.TESTS)

    def test_unsafe_paths(self):
        for p in ("../x.py", "/etc/x", "C:\\x", ".git/config", "a/../../b", ""):
            with self.assertRaises(d.TeamError):
                d.clean(p)

    def test_bad_plan_gets_one_retry(self):
        bad = copy.deepcopy(demo.PLAN)
        bad["tasks"][1]["files"] = ["CALC.py"]
        c = variant(**{"You manage": lambda p: copy.deepcopy(demo.PLAN if "rejected" in p else bad)})
        self.assertEqual(go(c)[1]["status"], "READY")
        self.assertEqual(go(variant(**{"You manage": lambda p: copy.deepcopy(bad)}))[1]["status"], "STOPPED")

    def test_crash_still_reports(self):
        def boom(p):
            raise OSError("api down")
        run_dir, res, _, root = go(variant(**{"lead developer": boom}))
        self.assertEqual(res["status"], "STOPPED")
        self.assertTrue((run_dir / "report.md").exists() and (root / "ledger.csv").exists())

    def test_bad_office_figures_are_refused_before_the_run(self):
        path = Path(tempfile.mkdtemp()) / "office.json"

        def load(costs, hours=160, rate=75):
            path.write_text(json.dumps({"monthly_costs_usd": costs, "working_hours_per_month": hours,
                                        "your_hourly_rate_usd": rate}), "utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                d.load_office(path)
            return out.getvalue()
        self.assertEqual(load({"rent": 1500, "internet": 0}), "")
        self.assertIn("WARNING", load({"rent": 150000}))
        for bad in (({"rent": -1},), ({"rent": "1,50"},), ({"rent": "1.500,00"},), ({"rent": "$"},), ({"rent": "-$5"},), ({"rent": "about 3000"},), ({"rent": None},), ({"rent": True},), ({"rent": float("nan")},),
                    ([],), ({}, 0), ({}, 745), ({}, "0"), ({}, 160, -5), ({}, 160, None)):
            with self.assertRaises(SystemExit, msg=bad):
                load(*bad)
        for text, value in (("$1,500", 1500), ("1,500.50", 1500.5), (" $ 1500 ", 1500), ("1,250,000", 1250000)):
            path.write_text(json.dumps({"monthly_costs_usd": {"rent": text}, "working_hours_per_month": "160",
                                        "your_hourly_rate_usd": "$75"}), "utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                o = d.load_office(path)
            self.assertEqual((o["monthly_costs_usd"]["rent"], o["working_hours_per_month"], o["your_hourly_rate_usd"]),
                             (value, 160, 75))
        path.write_text("{not json", "utf-8")
        with self.assertRaises(SystemExit):
            d.load_office(path)


if __name__ == "__main__":
    unittest.main()
