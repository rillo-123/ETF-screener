<!-- Tasks document bounded, executable work with a concrete completion check.
They may implement part of an issue, perform maintenance, or change an
operational deployment without redefining the product requirements recorded in
issues.md. Task states: ⬜ queued; 🔄 active; ✅ complete; ⛔ blocked. -->

# Task-001: Limit the continuous runner to Nasdaq

**State:** 🔄 Active

## Objective

Reduce continuous refresh time by refreshing only the universe used by the
configured `nasdaq_compression_breakout` DSLX job.

## Changes

- Set `config/continuous_runner.json` to contain only `nasdaq` in `universes`.
- Keep the existing Nasdaq DSLX job and output locations unchanged.
- Restart the scheduled runner so the new configuration takes effect.
- Do not remove the Xetra or Sweden catalogues or their manual refresh paths;
  they are simply outside this continuous task.

## Completion checks

- The continuous-runner configuration validates successfully.
- The scheduled task is running with a newly started cycle.
- `data/continuous/status.json` reports `refreshing:nasdaq`.
- The canonical output remains `data/continuous/latest_matches.csv`.

**End of Task-001**


# Task-002: Create a branch for the data refresh service work

**State:** ✅ Complete

## Objective

Keep the data-refresh service work isolated on a dedicated feature branch
without discarding the existing worktree changes.

## Changes

- Created and switched to `feature/data-refresh-service` from the existing
  `feature/backtester-target-quality` checkpoint.
- Preserved all tracked and untracked worktree changes during the switch.

## Completion checks

- `git branch --show-current` reports `feature/data-refresh-service`.
- The pre-existing worktree changes remain present.

**End of Task-002**
