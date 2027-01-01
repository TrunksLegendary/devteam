"""Scripted replies so the whole team can run offline. One bug is planted for the debugger to fix."""
import asyncio
import json
from types import SimpleNamespace as NS

DEMO_JOB = "Build a command-line tip calculator that can split the bill."

CALC = '''def split_bill(bill, tip_percent, people):
    if bill < 0 or tip_percent < 0 or people < 1:
        raise ValueError("Bill and tip can't be negative, and at least 1 person must pay.")
    return round(bill * (1 + tip_percent / 100){}, 2)
'''
CLI = '''from calc import split_bill


def ask(text, kind):
    while True:
        try:
            return kind(input(text))
        except ValueError:
            print("Please enter a number, such as 20.")


if __name__ == "__main__":
    try:
        each = split_bill(ask("Bill ($): ", float), ask("Tip (%): ", float), ask("People: ", int))
        print(f"Each person pays ${each:.2f}")
    except ValueError as error:
        print(error)
'''
TESTS = '''import unittest
from calc import split_bill


class SplitBill(unittest.TestCase):
    def test_one_person(self):
        self.assertEqual(split_bill(100, 20, 1), 120)

    def test_four_people(self):
        self.assertEqual(split_bill(100, 20, 4), 30)

    def test_nobody_pays(self):
        with self.assertRaises(ValueError):
            split_bill(100, 20, 0)
'''
PLAN = {"summary": "Tip calculator", "how_to_run": "python cli.py",
        "interface": "calc.py: split_bill(bill, tip_percent, people) -> float, each person's share to 2 places. "
                     "ValueError for a negative bill or tip, or people < 1. cli.py asks for the three values.",
        "tasks": [{"title": "Calculation", "instructions": "Write split_bill.", "files": ["calc.py"]},
                  {"title": "Command line", "instructions": "Write the prompts.", "files": ["cli.py"]}]}


def f(path, content):
    return [{"path": path, "content": content}]


def reply(system, prompt):
    if "You manage" in system:
        return PLAN
    if "lead developer" in system:
        return {"files": f("calc.py", CALC.format("")) if "Your files: calc.py" in prompt else f("cli.py", CLI), "notes": ""}
    if "You are the tester" in system:
        return {"files": f("tests/test_calc.py", TESTS), "notes": ""}
    if "debugger" in system:
        return {"diagnosis": "The total was never divided by the number of people.", "tests_wrong": False,
                "files": f("calc.py", CALC.format(" / people"))}
    return {"issues": [{"severity": "minor", "file": "cli.py", "issue": "No suggested tip.", "fix": "Default to 20%."}]}


class DemoClient:
    def __init__(self, reply=reply, delay=1.0):
        self.messages, self.reply, self.delay = self, reply, delay
        self.active = self.peak = 0

    async def create(self, *, system, messages, **kw):
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(self.delay)
        self.active -= 1
        prompt = messages[0]["content"]
        text = json.dumps(self.reply(system, prompt))
        return NS(content=[NS(type="text", text=text)], stop_reason="end_turn",
                  usage=NS(input_tokens=len(system + prompt) // 4, output_tokens=len(text) // 4))
