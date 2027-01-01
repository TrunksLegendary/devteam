# DevTeam

A small team of Claude agents that builds simple apps in parallel. The rules that keep it in check are in [GUARDRAILS.md](GUARDRAILS.md).

## Try it free (offline, scripted)

    python devteam.py --demo

## Build something real

1. `pip install anthropic`
2. Set the `ANTHROPIC_API_KEY` environment variable
3. Start Docker Desktop, then run `docker pull python:3.12-slim` once
4. Run:

       python devteam.py --name tipcalc --task "Build a web page that splits a restaurant bill" --max-usd 2

No Docker? Add `--sandbox local`. That runs AI-written tests on your computer with your own access, so an
AI mistake could touch your files.

## The team

| Agent | Job | Runs |
|---|---|---|
| Manager | Splits the work, writes the shared interface | first |
| Lead Developer | One per task, up to 5 | in parallel |
| Tester | Writes tests from the interface, without seeing the code | with the developers |
| UX Tester | Reviews design and ease of use from the code | with the test run |
| Debugger | Fixes failures and blockers | only when needed |
| Accounting | Tokens, time, AI, office and your own costs | plain arithmetic, no AI |

A project is READY only when the tests really passed and no reviewer has a blocker.

**Hire another reviewer:** add one line to `REVIEWERS` in `devteam.py`, for example
`"Security Reviewer": "You review code for security flaws. Use 'blocker' only for exploitable ones."`

## Costs

Put your monthly bills, working hours and hourly rate in `office.json` (they all start at 0, so those costs show as zero until you do).
Office cost = monthly bills / working hours per month x (elapsed time + `--my-hours`).
AI prices are in `PRICES` in `devteam.py`, checked 2026-12-28.

## What you get in `runs/<project>/`

- `app/` the code and its tests
- `report.md` status, how to run, costs, review notes
- `costs.csv` every agent call
- `log.jsonl` every prompt, reply, file write, blocked write and test run

`runs/ledger.csv` adds one line per project.

## Limits

- New small apps only: Python standard library and plain HTML/CSS/JS. It does not edit an existing codebase.
- The UX Tester reads the code. It does not click through the running app.
- Automated tests cover Python, not JavaScript in web pages.
- Logs hold full prompts and replies, so keep secrets out of `--task`.

Check the tool itself: `python test_devteam.py`
