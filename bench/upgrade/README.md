# Upgrade trials

Each file in `scenarios/` is a `postgresql.conf` fragment of the kind people
carry from one major release to the next. `scripts/upgrade_trial.py` includes
it in a stock server of the old image, exports `pg_settings`, and runs the
upgrade check on that export. It then includes the same fragment in a stock
server of the new image.

That second server is the ground truth. Startup stops at unknown parameter
names before it checks values, so the script works like an administrator would:
it comments out each rejected line and starts the server again, until it runs
or rejects nothing new.

- `exports/`: the old server's `pg_settings`, which is the tool's input.
- `logs/`: the new server's startup log lines, one block per round.
- `results-<old>-to-<new>.json`: for each scenario, the predicted blocking
  parameters, the rejected parameters, the misses and the false alarms.

The scenarios were written by hand, before running the tool on them, and none
was changed afterwards to fit the result. On 12 to 18,
the first run predicted 10 of 11 rejections with one false alarm; after fixes to
the tool it is 11 of 11. The held-out 10 to 13 trial is 4 of 4, no false alarm.
