"""DevTeam: a small software company of Claude agents that work in parallel.

    python devteam.py --demo                                   free, offline
    python devteam.py --name tipcalc --task "Build a tip calculator" --max-usd 2

Stages:
    1. Manager            splits the job into tasks and writes the shared interface
    2. IN PARALLEL        one Lead Developer per task  +  Tester (writes tests from the interface)
    3. IN PARALLEL        test run (real, by code)     +  every reviewer (UX by default)
    4. Debugger           fixes failures and blockers, then stage 3 runs again
    5. Accounting         plain arithmetic, no AI: tokens, time, AI cost, office cost, your time
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent

# USD per 1M tokens (input, output), from Anthropic's pricing page on 2026-12-28. Re-check now and then.
PRICES = {"claude-sonnet-5-6": (2.0, 10.0), "claude-opus-5-6": (4.0, 20.0)}
MODEL = os.getenv("DEVTEAM_MODEL", "claude-sonnet-5-6")
MAX_TOKENS = 16_000
HIGH_MONTHLY, HIGH_RATE = 20_000, 500  # office.json figures above these get a warning, not a refusal

# ---------------------------------------------------------------- the team
STACK = "Build with the Python standard library and plain HTML/CSS/JS only. No third-party packages."

ROLES = {
    "Manager": "You manage a small software team. Split the job into 1-5 tasks that developers can do AT THE SAME "
               "TIME without talking. Every file belongs to exactly one task. In `interface`, state exactly how the "
               "pieces fit: file names, function names, arguments, return values, errors. Developers and the tester "
               "see only the interface and their own task, so leave nothing to guess. Never assign files under "
               "tests/. " + STACK,
    "Lead Developer": "You are a lead developer. Write complete, working files for YOUR task only, following the "
                      "interface exactly. Other developers are writing the other files right now. " + STACK,
    "Tester": "You are the tester. Write unittest tests from the interface alone; the code is being written right "
              "now. Cover normal use, edge cases and bad input. Put files at tests/test_<name>.py. Tests run from "
              "the project root. Use only unittest and the standard library, no network. Test only what the "
              "interface promises.",
    "Debugger": "You are the debugger. Find the root cause of each problem and return full corrected versions of "
                "only the files that must change. You cannot edit tests. If a test contradicts the interface, set "
                "tests_wrong to true and explain why in the diagnosis.",
}

# Reviewers all run in parallel. Add one line here to hire another (security, accessibility, ...).
REVIEWERS = {
    "UX Tester": "You review interface design and ease of use. Read the code as a first-time user would meet it: "
                 "clarity of labels and messages, steps needed, error recovery, defaults, layout, keyboard and "
                 "screen-reader access. Use 'blocker' only when a normal user would be stuck or misled.",
}


def obj(**props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def arr(items):
    return {"type": "array", "items": items}


STR, BOOL = {"type": "string"}, {"type": "boolean"}
FILES = arr(obj(path=STR, content=STR))
PLAN = obj(summary=STR, interface=STR, how_to_run=STR, tasks=arr(obj(title=STR, instructions=STR, files=arr(STR))))
WORK = obj(files=FILES, notes=STR)
FIX = obj(diagnosis=STR, tests_wrong=BOOL, files=FILES)
REVIEW = obj(issues=arr(obj(severity={"type": "string", "enum": ["blocker", "minor"]}, file=STR, issue=STR, fix=STR)))


class BudgetExceeded(RuntimeError):
    pass


class TeamError(RuntimeError):
    pass


# ---------------------------------------------------------------- accounting and logging
class Books:
    """Every model call is logged and priced here. A call only starts if its worst case fits the budget."""

    def __init__(self, run_dir: Path, max_usd: float):
        self.run_dir, self.max_usd = run_dir, max_usd
        self.spent = self.reserved = 0.0
        self.rows: list[dict] = []
        self.started = time.time()
        self.cond = asyncio.Condition()

    def log(self, event: str, **data):
        entry = {"time": datetime.now().astimezone().isoformat(timespec="milliseconds"), "event": event, **data}
        with open(self.run_dir / "log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    async def reserve(self, usd: float):
        async with self.cond:
            while self.spent + self.reserved + usd > self.max_usd:
                if self.reserved < 1e-9:  # nothing in flight that could free up money
                    raise BudgetExceeded(f"Next call could cost ${usd:.2f}; ${self.spent:.2f} of "
                                         f"${self.max_usd:.2f} is already spent.")
                await self.cond.wait()
            self.reserved += usd

    async def settle(self, reserved: float, actual: float):
        async with self.cond:
            self.reserved = max(0.0, self.reserved - reserved)
            self.spent += actual
            self.cond.notify_all()


def price(model: str) -> tuple[float, float]:
    return PRICES.get(model) or max(PRICES.values())  # an unknown model is priced at the highest known rate


# ---------------------------------------------------------------- one agent call
class Team:
    def __init__(self, client, books: Books, parallel: int = 4):
        self.client, self.books = client, books
        self.slots = asyncio.Semaphore(parallel)

    async def ask(self, role: str, prompt: str, schema: dict, label: str = "") -> dict:
        system = ROLES.get(role) or REVIEWERS[role]
        who = f"{role} ({label})" if label else role
        p_in, p_out = price(MODEL)
        worst = ((len(system) + len(prompt) + len(json.dumps(schema))) / 2 * p_in + MAX_TOKENS * p_out) / 1e6
        async with self.slots:
            await self.books.reserve(worst)
            t0, cost, tin, tout, status, text = time.time(), 0.0, 0, 0, "error", ""
            self.books.log("agent_start", agent=who, model=MODEL, system=system, prompt=prompt)
            print(f"  > {who} started")
            try:
                r = await self.client.messages.create(
                    model=MODEL, max_tokens=MAX_TOKENS, system=system,
                    messages=[{"role": "user", "content": prompt}],
                    output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}})
                tin, tout = r.usage.input_tokens, r.usage.output_tokens
                cost = (tin * p_in + tout * p_out) / 1e6
                texts = [b.text for b in r.content if b.type == "text"]
                text = texts[-1] if texts else ""
                status = r.stop_reason
                if status != "end_turn":
                    raise TeamError(f"{who} stopped early ({status}). Try a smaller job.")
                return json.loads(text)
            finally:
                secs = time.time() - t0
                await self.books.settle(worst, cost)
                self.books.rows.append({"agent": role, "task": label, "seconds": round(secs, 2), "input_tokens": tin,
                                        "output_tokens": tout, "ai_cost_usd": round(cost, 6), "status": status})
                self.books.log("agent_end", agent=who, status=status, seconds=round(secs, 2), input_tokens=tin,
                               output_tokens=tout, cost_usd=round(cost, 6), response=text)
                print(f"  < {who} finished in {secs:.1f}s, ${cost:.4f}")


async def together(*coros):
    """Run in parallel. Let everyone finish (their work is paid for), then raise the first error."""
    results = await asyncio.gather(*coros, return_exceptions=True)
    for r in results:
        if isinstance(r, BaseException):
            raise r
    return results


# ---------------------------------------------------------------- files
def clean(path: str) -> str:
    p = PurePosixPath(path.replace("\\", "/"))
    if p.is_absolute() or not p.parts or ".." in p.parts or ":" in path or any(x.startswith(".") for x in p.parts):
        raise TeamError(f"Unsafe file path from an agent: {path!r}")
    return str(p)


def save(app: Path, files: list[dict], allowed, who: str, books: Books):
    for f in files:
        path = clean(f["path"])
        if not allowed(path):
            books.log("write_blocked", agent=who, path=path)
            print(f"  ! {who} tried to write {path}, which is not theirs. Blocked.")
            continue
        target = app / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f["content"], encoding="utf-8", newline="\n")
        books.log("file_written", agent=who, path=path, chars=len(f["content"]))


def is_test(path: str) -> bool:
    return path.split("/")[0].lower() == "tests"


def show(app: Path, tests: bool | None = None) -> str:
    out = []
    for p in sorted(app.rglob("*")):
        rel = p.relative_to(app).as_posix()
        if p.is_file() and "__pycache__" not in rel and (tests is None or is_test(rel) == tests):
            out.append(f"=== {rel} ===\n{p.read_text(encoding='utf-8', errors='replace')}")
    return "\n\n".join(out)


# ---------------------------------------------------------------- running the tests (not an AI's opinion)
def run_tests(app: Path, sandbox: str, timeout: int = 120) -> tuple[bool, str]:
    cmd = ["-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"]
    (app / "tests").mkdir(exist_ok=True)
    (app / "tests" / "__init__.py").touch()
    name = f"devteam-{uuid.uuid4().hex[:8]}"
    if sandbox == "docker":
        argv = ["docker", "run", "--rm", "--name", name, "--network", "none", "--read-only", "--tmpfs", "/tmp",
                "--memory", "512m", "--pids-limit", "128", "--cap-drop", "ALL", "--user", "1000:1000",
                "--security-opt", "no-new-privileges", "-e", "PYTHONDONTWRITEBYTECODE=1",
                "-v", f"{app}:/app:ro", "-w", "/app", "python:3.12-slim", "python", *cmd]
        env = None
    else:
        argv = [sys.executable, *cmd]
        keep = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG")
        env = {k: v for k, v in os.environ.items() if k.upper() in keep} | {"PYTHONDONTWRITEBYTECODE": "1"}
    try:
        r = subprocess.run(argv, cwd=app, env=env, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        if sandbox == "docker":
            subprocess.run(["docker", "kill", name], capture_output=True)
        return False, f"Tests did not finish within {timeout} seconds."
    out = (r.stdout + r.stderr).decode("utf-8", "replace")
    if sandbox == "docker" and r.returncode in (125, 126, 127):
        raise TeamError(f"Docker could not run the tests: {out[-500:]}")
    ran = re.search(r"^Ran (\d+) test", out, re.M)
    if not ran or int(ran.group(1)) == 0:
        return False, "No tests ran.\n" + out[-8000:]
    return r.returncode == 0, out[-8000:]


# ---------------------------------------------------------------- the workflow
def check_plan(plan: dict) -> str:
    seen: set[str] = set()
    if not plan["tasks"]:
        return "There are no tasks."
    for t in plan["tasks"]:
        if not t["files"]:
            return f"Task {t['title']!r} has no files."
        for i, f in enumerate(t["files"]):
            t["files"][i] = f = clean(f)
            if is_test(f):
                return f"{f} is under tests/, which belongs to the tester."
            if f.lower() in seen:
                return f"{f} is assigned to more than one task."
            seen.add(f.lower())
    return ""


async def build(team: Team, job: str, app: Path, sandbox: str, max_fixes: int, result: dict):
    books = team.books
    print("\n1. Planning")
    plan = await team.ask("Manager", f"Job:\n{job}", PLAN)
    if problem := check_plan(plan):
        plan = await team.ask("Manager", f"Job:\n{job}\n\nYour last plan was rejected: {problem}", PLAN, "replan")
        if problem := check_plan(plan):
            raise TeamError(f"Manager could not make a valid plan: {problem}")
    result["plan"] = plan
    spec = f"Job:\n{job}\n\nInterface:\n{plan['interface']}\n\nHow it runs:\n{plan['how_to_run']}"

    async def develop(t):
        mine = set(t["files"])
        w = await team.ask("Lead Developer", f"{spec}\n\nYour task: {t['title']}\n{t['instructions']}\n"
                           f"Your files: {', '.join(t['files'])}", WORK, t["title"])
        save(app, w["files"], lambda p: p in mine, f"Lead Developer ({t['title']})", books)

    async def write_tests(extra="", label=""):
        w = await team.ask("Tester", spec + extra, WORK, label)
        save(app, w["files"], is_test, "Tester", books)

    print(f"\n2. Building: {len(plan['tasks'])} developer(s) and the tester, in parallel")
    await together(*(develop(t) for t in plan["tasks"]), write_tests())

    async def test_run():
        t0 = time.time()
        ok, out = await asyncio.to_thread(run_tests, app, sandbox)
        books.log("test_run", passed=ok, seconds=round(time.time() - t0, 2), output=out)
        print(f"  * Tests {'PASSED' if ok else 'FAILED'}")
        return ok, out

    async def review(role):
        r = await team.ask(role, f"{spec}\n\nCode:\n{show(app, tests=False)}", REVIEW)
        return [{**i, "reviewer": role} for i in r["issues"]]

    for round_no in range(max_fixes + 1):
        print(f"\n3. Checking (round {round_no + 1}): tests and {len(REVIEWERS)} reviewer(s), in parallel")
        result.update(tests_passed=False, reviewed=False)
        (ok, out), *reviews = await together(test_run(), *(review(r) for r in REVIEWERS))
        issues = [i for r in reviews for i in r]
        blockers = [i for i in issues if i["severity"] == "blocker"]
        result.update(tests_passed=ok, reviewed=True, issues=issues, test_output=out, fix_rounds=round_no)
        if ok and not blockers:
            result["status"] = "READY"
            return
        if round_no == max_fixes:
            return
        print("\n4. Debugging")
        fix = await team.ask("Debugger", f"{spec}\n\nTests passed: {ok}\nTest output:\n{out}\n\nReview blockers:\n"
                             f"{json.dumps(blockers, indent=1)}\n\nAll files:\n{show(app)}", FIX, f"round {round_no + 1}")
        save(app, fix["files"], lambda p: not is_test(p), "Debugger", books)
        if fix["tests_wrong"]:
            await write_tests(f"\n\nThe debugger says your tests contradict the interface:\n{fix['diagnosis']}\n"
                              f"If that is right, correct them. If not, return them unchanged.\n\n"
                              f"Your tests:\n{show(app, tests=True)}", "recheck")


# ---------------------------------------------------------------- the accountant's report
def account(books: Books, office: dict, my_hours: float) -> dict:
    wall = (time.time() - books.started) / 3600
    monthly = sum(office["monthly_costs_usd"].values())
    office_rate = monthly / office["working_hours_per_month"]
    hours = wall + my_hours
    a = {"ai_usd": books.spent, "office_usd": hours * office_rate, "your_time_usd": my_hours * office["your_hourly_rate_usd"],
         "elapsed_hours": wall, "agent_hours": sum(r["seconds"] for r in books.rows) / 3600, "your_hours": my_hours,
         "tokens": sum(r["input_tokens"] + r["output_tokens"] for r in books.rows), "office_rate": office_rate}
    a["total_usd"] = a["ai_usd"] + a["office_usd"] + a["your_time_usd"]
    return a


def run_again(name: str, job: str, max_usd: float) -> list[str]:
    """The report's reminder of what is free, what costs money, and what each one updates."""
    task = " ".join(job.split()).replace('"', "'").replace("'", "''")  # safe inside PowerShell single quotes
    return ["", "## Run (free)", "", "No API key needed. Run from the `devteam` folder:", "",
            "    python devteam.py --demo --my-hours 0.5", "",
            "Scripted replies and made-up AI costs, but office and time costs use your real `office.json`. "
            "Results go to `demo-runs/`.", "",
            "Using the finished app is free too (see **How to run** above). It writes no report "
            "and no ledger line.", "",
            "## Run with API (costs money)", "", "Needs `ANTHROPIC_API_KEY` set and Docker running. Run from the "
            "`devteam` folder:", "",
            f"    python devteam.py --name {name} --task '{task}' --max-usd {max_usd:g} --my-hours 0.5", "",
            f"Real agents build the app again, for at most ${max_usd:g} of AI spend. Results go to a new folder in "
            "`runs/`, plus one line in `runs/ledger.csv`.", "",
            "## Important", "",
            "- `office.json` changes apply to new builds only. Older reports and ledger lines stay as they were.",
            "- `--my-hours` is your own time. Change 0.5 to the real number, or your time counts as $0.",
            "- READY means the AI-written tests passed. Check a few results by hand as well."]


def write_report(run_dir: Path, name: str, job: str, result: dict, books: Books, a: dict):
    with open(run_dir / "costs.csv", "w", newline="", encoding="utf-8") as f:
        cols = ["agent", "task", "seconds", "input_tokens", "output_tokens", "ai_cost_usd", "status"]
        w = csv.DictWriter(f, cols)
        w.writeheader()
        w.writerows(books.rows)
    by: dict[str, list] = {}
    for r in books.rows:
        b = by.setdefault(r["agent"], [0, 0.0, 0, 0, 0.0])
        for i, v in enumerate((1, r["seconds"], r["input_tokens"], r["output_tokens"], r["ai_cost_usd"])):
            b[i] += v
    plan = result.get("plan") or {}
    L = [f"# {name}: {result['status']}", "", f"**Job:** {job}", ""]
    if result.get("error"):
        L += [f"**Stopped:** {result['error']}", ""]
    L += [f"**Tests:** {'passed' if result['tests_passed'] else 'not passing'}", ""]
    if plan:
        L += [f"**How to run:** {plan['how_to_run']}", ""]
    L += ["## Costs", "", "| Item | USD |", "|---|---|", f"| AI (tokens) | {a['ai_usd']:.4f} |",
          f"| Office | {a['office_usd']:.4f} |", f"| Your time ({a['your_hours']:g} h) | {a['your_time_usd']:.4f} |",
          f"| **Total** | **{a['total_usd']:.4f}** |", "",
          f"Elapsed: {a['elapsed_hours'] * 60:.1f} min. Agent time added up: {a['agent_hours'] * 60:.1f} min. "
          f"Office rate: ${a['office_rate']:.2f}/hour, charged on elapsed time plus your hours.", "",
          "## Per agent", "", "| Agent | Calls | Seconds | Tokens in | Tokens out | USD |", "|---|---|---|---|---|---|"]
    L += [f"| {k} | {v[0]} | {v[1]:.1f} | {v[2]} | {v[3]} | {v[4]:.4f} |" for k, v in by.items()]
    if result.get("issues"):
        L += ["", "## Open review notes", ""]
        L += [f"- **{i['severity']}** ({i['reviewer']}, {i['file']}): {i['issue']} Fix: {i['fix']}" for i in result["issues"]]
    L += run_again(name, job, books.max_usd)
    (run_dir / "report.md").write_text("\n".join(L) + "\n", encoding="utf-8")


def add_to_ledger(root: Path, name: str, result: dict, a: dict):
    path, new = root / "ledger.csv", not (root / "ledger.csv").exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "project", "status", "tokens", "elapsed_hours", "your_hours", "ai_usd", "office_usd",
                        "your_time_usd", "total_usd"])
        w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M"), name, result["status"], a["tokens"],
                    f"{a['elapsed_hours']:.4f}", a["your_hours"], *(f"{a[k]:.4f}" for k in
                    ("ai_usd", "office_usd", "your_time_usd", "total_usd"))])


async def run(client, job: str, name: str, root: Path, office: dict, sandbox: str, max_usd=2.0, parallel=4,
              max_fixes=2, my_hours=0.0) -> tuple[Path, dict, dict]:
    run_dir = root / f"{name}-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
    app = run_dir / "app"
    app.mkdir(parents=True)
    books = Books(run_dir, max_usd)
    books.log("run_start", job=job, model=MODEL, max_usd=max_usd, sandbox=sandbox)
    result = {"status": "NEEDS WORK", "tests_passed": False}
    try:
        await build(Team(client, books, parallel), job, app, sandbox, max_fixes, result)
    except Exception as e:  # keep the files, log and costs whatever goes wrong
        result.update(status="STOPPED", error=f"{type(e).__name__}: {e}")
    a = account(books, office, my_hours)
    write_report(run_dir, name, job, result, books, a)
    add_to_ledger(root, name, result, a)
    books.log("run_end", status=result["status"], error=result.get("error"), **a)
    return run_dir, result, a


def clean_figure(v):
    """Read "$1,500.00" as 1500. Anything unclear, such as "1,50" or "1.500,00", is returned as is and refused later."""
    if isinstance(v, str) and re.fullmatch(r"\$?\s*([0-9]{1,3}(,[0-9]{3})+|[0-9]+)(\.[0-9]+)?", v.strip()):
        n = float(re.sub(r"[$,\s]", "", v))
        return int(n) if n.is_integer() else n
    return v


def load_office(path: Path) -> dict:
    """Read office.json and refuse bad figures before any agent starts, so no money is spent on a run we can't price."""
    try:
        o = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"office.json can't be read: {e}\nWrite figures as 1500, or in quotes as \"$1,500\".") from None
    if not isinstance(o, dict) or not isinstance(o.get("monthly_costs_usd"), dict):
        raise SystemExit("office.json: monthly_costs_usd must be a list of named costs")
    for group, keys in ((o["monthly_costs_usd"], list(o["monthly_costs_usd"])),
                        (o, ["working_hours_per_month", "your_hourly_rate_usd"])):
        for k in keys:
            raw = group.get(k)
            group[k] = clean_figure(raw)
            if group[k] != raw:
                print(f"office.json: read {k} {raw!r} as {group[k]:,}")
    fields = {**{f"monthly_costs_usd.{k}": v for k, v in o["monthly_costs_usd"].items()},
              **{k: o.get(k) for k in ("working_hours_per_month", "your_hourly_rate_usd")}}
    problems = []
    for name, v in fields.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            problems.append(f"{name} must be a plain number such as 1500, not {json.dumps(v)}")
        elif v < 0:
            problems.append(f"{name} can't be negative ({v})")
    hours = o.get("working_hours_per_month")
    if not problems and not 0 < hours <= 744:
        problems.append("working_hours_per_month must be above 0 and at most 744, the hours in a 31-day month")
    if problems:
        raise SystemExit("office.json needs fixing. Nothing was run or charged.\n  - " + "\n  - ".join(problems))
    for name, v in fields.items():
        limit = HIGH_RATE if name == "your_hourly_rate_usd" else HIGH_MONTHLY
        if v > limit:
            print(f"WARNING: office.json {name} is {v:,}, which looks high. Is that right?")
    return o


def docker_ready() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="A software company of parallel Claude agents.")
    p.add_argument("--task", help="What to build")
    p.add_argument("--name", default="project", help="Short project name")
    p.add_argument("--max-usd", type=float, default=2.0, help="Limit on AI spend (default 2)")
    p.add_argument("--parallel", type=int, default=4, help="Agents working at once (default 4)")
    p.add_argument("--max-fixes", type=int, default=2, help="Debugging rounds (default 2)")
    p.add_argument("--my-hours", type=float, default=0, help="Your own hours to bill to this project")
    p.add_argument("--sandbox", choices=["docker", "local"], default="docker",
                   help="Where AI-written code is tested. 'local' runs it on this computer as you.")
    p.add_argument("--demo", action="store_true", help="Offline scripted run, no API key, no cost")
    a = p.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", a.name):
        p.error("--name: letters, digits, - and _ only")
    if a.parallel < 1 or a.max_fixes < 0 or a.my_hours < 0 or a.max_usd <= 0:
        p.error("--parallel must be 1+, --max-usd above 0, --max-fixes and --my-hours 0+")
    office = load_office(HERE / "office.json")
    print(f"Office figures: ${sum(office['monthly_costs_usd'].values()):,.2f} a month, "
          f"{office['working_hours_per_month']:g} working hours, ${office['your_hourly_rate_usd']:,.2f}/hour for you.")
    if a.demo:
        from demo import DEMO_JOB, DemoClient
        print("DEMO: scripted replies and made-up token counts. Nothing is sent or charged.")
        client, job, root, a.name, a.sandbox = DemoClient(), DEMO_JOB, HERE / "demo-runs", "demo", "local"
    else:
        if not a.task:
            p.error("--task is required (or use --demo)")
        if a.sandbox == "docker" and not docker_ready():
            raise SystemExit("Docker isn't running. Start it, or add --sandbox local to run AI-written code directly "
                             "on this computer with your own access.")
        try:
            import anthropic
        except ImportError:
            raise SystemExit("Run this first: pip install anthropic") from None
        client, job, root = anthropic.AsyncAnthropic(), a.task, HERE / "runs"
    run_dir, result, costs = asyncio.run(run(client, job, a.name, root, office, a.sandbox, a.max_usd, a.parallel,
                                             a.max_fixes, a.my_hours))
    print(f"\n{result['status']}" + (f": {result['error']}" if result.get("error") else ""))
    print(f"AI ${costs['ai_usd']:.4f} + office ${costs['office_usd']:.4f} + your time ${costs['your_time_usd']:.4f} "
          f"= ${costs['total_usd']:.4f}")
    print(f"Code, report, costs and log: {run_dir}")
    return 0 if result["status"] == "READY" else 1


if __name__ == "__main__":
    sys.exit(main())
