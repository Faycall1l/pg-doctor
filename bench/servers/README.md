# pg_settings exports from stock servers

One CSV per official `postgres` Docker image, written by
`scripts/export-settings.sh bench/servers 12 14 16-alpine 17-alpine 18` on
2026-12-18. Each server ran the image's default configuration; the query is
`SNAPSHOT_SQL` in `src/pgdoctor/diagnostics/settings.py`.

| File | Server | Image digest |
|---|---|---|
| settings-12.csv | 12.22 | sha256:2f2a8c2a7d10862e7fba2602e304523554f9df8244c632dafe2628ccb398fb5c |
| settings-14.csv | 14.25 | sha256:c0e9c0e9bac7e4c1834b698217a03ee5c708de30d313c84a506972de0e24b059 |
| settings-16-alpine.csv | 16.15 | sha256:0cefaabd882e42bcb2a2f3dc56d3ce4770560ba62fd7f197f1a2e008fd5731ab |
| settings-17-alpine.csv | 17.12 | sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73 |
| settings-18.csv | 18.7 | sha256:768da55bc59463b98ff61568830df30af8bd092a37cd58b96de65ce3ceb8b2a1 |

The Debian-based images (12, 14, 18) report `extension_destdir`, a parameter
added by Debian's packaging patches. It is not in the PostgreSQL tree, so the
graph does not know it.

These files are the reference for `tests/integration/test_server_exports.py`
and for the agreement figures in `docs/research/EXPERIMENTS.md`.
