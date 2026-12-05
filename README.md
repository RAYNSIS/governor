# RAYNSIS Governor

**Three agents, one 8 GB laptop, and nobody freezes.**

Coding agents do not know about each other. One starts a build, another a browser test, a third a video encode,
all in the same minute. Each job is fine alone. Together they push the machine into swap and everything stalls,
including the agents.

raynsis-governor is a machine-wide queue for those jobs:

```
pip install raynsis-governor
raynsis-governor run -- npm run build
raynsis-governor run --label "e2e tests" -- npx playwright test
raynsis-governor status
```

`run` waits until no other raynsis-governor job is running **and** the load average is under the limit, then runs
the command, passes its exit code through and releases the lock.

Tell your agents once (in `CLAUDE.md`, `AGENTS.md` or the equivalent):

> Builds, browser tests, encodes and full test runs start with `raynsis-governor run -- <command>`.

## Behaviour

| Situation | What happens |
|---|---|
| Another heavy job is running | Waits; the reason is printed when it starts. |
| Load average above the limit | Waits. Default limit is 2 x CPU count; set `RAYNSIS_GOVERNOR_MAX_LOAD`. |
| The job holding the lock crashed | Its lock is taken over: a lock belongs to a live process or to nobody. |
| Waited longer than `--max-wait` (default 30 min) | Exits 75 without running, so the caller can retry later. |

Every run is one line in `~/.raynsis-governor/log.jsonl`: label, seconds waited, seconds run, exit code. That log is
how you find out which job is actually eating the machine.

## Why

In the setup this came from (one 8 GB Mac, several terminals), 60 days of hourly records showed the machine
stalled in 18% of the hours with three or more agent terminals open, and in 47% of the hours when a production
build ran alongside them. Serialising the heavy jobs was the fix.

## Limits

- macOS and Linux. Standard library only.
- It only queues what is started through it. It does not find or throttle other processes.

## Tests

```
python -m unittest discover tests
```
