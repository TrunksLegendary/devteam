# Guardrails in DevTeam

The prompts tell the agents how to behave. These rules are enforced by the code in `devteam.py`, so they hold even when an agent ignores its prompt.

## Cost

- **Spending cap.** $2 per run unless you change `--max-usd`.
- **Checked before every call.** `Books.reserve` estimates the worst case for a call and refuses it if that doesn't fit in what's left.
- **Reply limit.** 16,000 tokens (`MAX_TOKENS`).
- **Unknown models** are priced at the highest rate in the table, so a new model can't be undercounted.
- **Limited repairs.** Two rounds of fixes by default (`--max-fixes`), and four agents at once (`--parallel`).
- **Office figures are checked first.** A bad number in `office.json` stops the run before any money is spent. `"$1,500"` is fine. `"1,50"` is refused, because it isn't clear what it means.

## File access

- Agents can only write inside the app folder, and not to hidden files (`clean`).
- Each file belongs to one developer. Writing to someone else's file is blocked and logged (`save`).
- The Manager's plan is rejected if two developers share a file or a developer is given tests. It gets one retry (`check_plan`).

## Running AI-written code

By default the tests run in a Docker container (`run_tests`) with:

- no network
- a read-only disk, with the app mounted read-only
- no extra privileges and a non-root user
- 512 MB of memory, 128 processes and 120 seconds
- no API key

If Docker isn't running, DevTeam stops. It doesn't fall back to running the code on your computer. You have to ask for that with `--sandbox local`.

## Quality

- READY depends on the real test result, not on an agent saying it's finished.
- If no tests ran, that counts as a failure.
- The Tester works from the interface and never sees the code. The Debugger can't edit the tests.
- A blocker from any reviewer stops READY.
- Replies that were cut off are thrown away.

## Records

`log.jsonl` has every prompt, reply, file write, blocked write and test run. `costs.csv` has every call. A failed run still gets a report and a line in `runs/ledger.csv`.

## Try them

None of these need an API key.

| Command | Result |
|---|---|
| `python devteam.py --demo --name "bad name!"` | refused, because of the name |
| `python devteam.py --demo --max-usd 0` | refused, because the cap must be above 0 |
| `python devteam.py --demo --max-usd 0.05` | `STOPPED` with `BudgetExceeded` |
| `python devteam.py --demo` | a failed test, a fix, then `READY` |

## What's missing

- There's no time limit on a whole run, only on the tests.
- Nobody has to approve anything before READY.
- The task text isn't checked. "Build test 2" was accepted and produced a page that said "Test 2".
- `--max-usd` has no upper limit, so a typo like 200 goes through.
- JavaScript in web pages isn't tested, so READY can be wrong for them.
- If a developer skips a file it was given, only a failing test or a reviewer will notice.
- The finished app isn't sandboxed when you use it. Read the code first.
- Prompts are logged in full, so don't put secrets in `--task`.
