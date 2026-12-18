"""Hold the upgrade check to what a newer server does with the same settings.

For each scenario in bench/upgrade/scenarios (a postgresql.conf fragment):

1. start a stock server of the old image with the fragment included, and
   export pg_settings and pg_file_settings (the tool's input);
2. run the upgrade check on that export, targeting the new image's version;
3. start a stock server of the new image with the same fragment and record
   the parameters its log rejects; remove those lines and start again, as an
   administrator would, until it starts or rejects nothing new. Startup
   stops at unknown names before it checks values, so a bad value only
   shows in a later round.

A blocking finding is correct when the new server rejects that parameter in
some round.
The fragment is included from postgresql.conf by an init script, so the
temporary server the image runs during initdb never reads it; the first
real start does.

    uv run python scripts/upgrade_trial.py [--old 12] [--new 18] [--scenarios DIR] [--out DIR]

Needs Docker and the built graph.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from pgdoctor.core.versions import PgVersion
from pgdoctor.diagnostics.settings import (
    FILE_SETTINGS_SQL,
    SNAPSHOT_SQL,
    read_csv,
    read_file_settings_csv,
)
from pgdoctor.diagnostics.upgrade import Severity, upgrade_report
from pgdoctor.kg.store import GraphStore

ROOT = Path(__file__).resolve().parents[1]
GRAPH = ROOT / "data" / "build" / "pgdoctor.nt"
INIT_SCRIPT = 'echo "include \'/scenario.conf\'" >> "$PGDATA/postgresql.conf"\n'
REJECTED = re.compile(
    r'(?:unrecognized configuration parameter|invalid value for parameter) "([^"]+)"'
)
STARTUP_TIMEOUT = 90  # seconds


@dataclass(frozen=True, slots=True)
class Outcome:
    scenario: str
    old: str
    new: str
    predicted_blocking: list[str]
    predicted_other: list[str]  # non-blocking findings, "kind:parameter"
    rejected: list[str]
    rounds: int  # starts of the new server until it ran or rejected nothing new
    new_started: bool

    @property
    def missed(self) -> list[str]:
        return sorted(set(self.rejected) - set(self.predicted_blocking))

    @property
    def false_alarms(self) -> list[str]:
        return sorted(set(self.predicted_blocking) - set(self.rejected))


def docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    if check and done.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout + done.stderr


def server_version(image: str) -> PgVersion:
    out = docker("run", "--rm", image, "postgres", "--version")
    m = re.search(r"\(PostgreSQL\) (\d+\.\d+)", out)
    if m is None:
        raise RuntimeError(f"{image}: cannot read the version from {out!r}")
    return PgVersion.parse(m[1])


def start(image: str, name: str, scenario: Path, init: Path) -> tuple[bool, str]:
    """Run the image with the scenario included; (ready, log) once it settles."""
    docker("rm", "-f", name, check=False)
    docker(
        "run", "-d", "--name", name, "-e", "POSTGRES_PASSWORD=trial",
        "-v", f"{scenario}:/scenario.conf:ro",
        "-v", f"{init}:/docker-entrypoint-initdb.d/zz-include.sh:ro",
        image,
    )  # fmt: skip
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        log = docker("logs", name, check=False)
        running = docker("inspect", "-f", "{{.State.Running}}", name).strip() == "true"
        if not running:
            return False, log
        if "PostgreSQL init process complete" in log:
            ready = subprocess.run(
                ["docker", "exec", name, "pg_isready", "-U", "postgres", "-q"],
                capture_output=True,
                check=False,
            )
            if ready.returncode == 0:
                return True, log
        time.sleep(1)
    return False, docker("logs", name, check=False)


def trial(store: GraphStore, scenario: Path, old: str, new: str, out: Path) -> Outcome:
    init = out / "work" / "include.sh"
    target = server_version(f"postgres:{new}")

    ok, log = start(f"postgres:{old}", "pgd-trial-old", scenario, init)
    if not ok:
        raise RuntimeError(f"{scenario.name}: the {old} server does not start:\n{log[-2000:]}")
    export = out / "exports" / f"{scenario.stem}-{old}.csv"
    # COPY rather than psql --csv, which only exists from 12.
    psql = ("psql", "-XAt", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-c")

    def copy(sql: str) -> str:
        return docker("exec", "pgd-trial-old", *psql, f"COPY ({sql}) TO STDOUT WITH CSV HEADER")

    export.write_text(copy(SNAPSHOT_SQL))
    files = out / "exports" / f"{scenario.stem}-{old}.files.csv"
    files.write_text(copy(FILE_SETTINGS_SQL))
    docker("rm", "-f", "pgd-trial-old")

    snapshot = replace(read_csv(export), file_settings=read_file_settings_csv(files))
    report = upgrade_report(store, snapshot, target)
    blocking = sorted(f.parameter for f in report.findings if f.severity is Severity.BLOCKING)
    other = sorted(
        f"{f.kind.value}:{f.parameter}"
        for f in report.findings
        if f.severity is not Severity.BLOCKING
    )

    rejected: set[str] = set()
    logs: list[str] = []
    fragment = out / "work" / scenario.name
    for rounds in range(1, 20):
        fragment.write_text(_without(scenario.read_text(), rejected))
        started, log = start(f"postgres:{new}", "pgd-trial-new", fragment, init)
        docker("rm", "-f", "pgd-trial-new")
        after_init = log.split("PostgreSQL init process complete", 1)[-1]
        logs.append(f"--- round {rounds}")
        logs += [ln for ln in after_init.splitlines() if "LOG:" in ln or "FATAL" in ln]
        new_names = set(REJECTED.findall(after_init)) - rejected
        rejected |= new_names
        if started or not new_names:
            break
    (out / "logs" / f"{scenario.stem}-{new}.log").write_text("\n".join(logs) + "\n")
    return Outcome(
        scenario.stem, old, str(target), blocking, other, sorted(rejected), rounds, started
    )


def _without(conf: str, names: set[str]) -> str:
    """The fragment with the lines setting `names` commented out."""
    out = []
    for line in conf.splitlines():
        name = line.split("=", 1)[0].strip()
        out.append(f"# removed: {line}" if name in names else line)
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--old", default="12")
    parser.add_argument("--new", default="18")
    parser.add_argument("--out", type=Path, default=ROOT / "bench" / "upgrade")
    parser.add_argument("--scenarios", type=Path, help="default: OUT/scenarios")
    args = parser.parse_args(argv)

    out: Path = args.out.resolve()  # docker mounts need absolute paths
    for sub in ("work", "exports", "logs"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    (out / "work" / "include.sh").write_text(INIT_SCRIPT)
    store = GraphStore.from_ntriples([GRAPH])

    outcomes = []
    scenarios = (args.scenarios or out / "scenarios").resolve()
    for scenario in sorted(scenarios.glob("*.conf")):
        o = trial(store, scenario, args.old, args.new, out)
        outcomes.append(o)
        print(
            f"{o.scenario}: started={o.new_started} rejected={o.rejected} "
            f"blocking={o.predicted_blocking} missed={o.missed} false={o.false_alarms}",
            flush=True,
        )
    results = out / f"results-{args.old}-to-{args.new}.json"
    results.write_text(
        json.dumps(
            [asdict(o) | {"missed": o.missed, "false_alarms": o.false_alarms} for o in outcomes],
            indent=2,
        )
        + "\n"
    )
    print(f"wrote {results}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
