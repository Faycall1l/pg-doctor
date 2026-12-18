# Diagnostics fixtures

`settings-12.csv` is constructed for unit tests, in the shape psql writes for
`diagnostics.settings.SNAPSHOT_SQL`; it is not an export of a real server. It
holds a few rows chosen to exercise each finding type against the pinned
graph: a parameter removed at 13.0 and set in the configuration file
(`wal_keep_segments`), defaults that change later (`checkpoint_completion_target`
0.5 → 0.9 at 14.0, `shared_buffers` 1024 → 16384 at 15.0), a symbolic default
(`wal_level`), an extension setting and a pending restart.
