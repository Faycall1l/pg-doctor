#!/usr/bin/env bash
# Export pg_settings from stock postgres containers, one CSV per image tag.
#
#   scripts/export-settings.sh OUT_DIR TAG...
#   scripts/export-settings.sh bench/servers 12 14 16-alpine 17-alpine 18
#
# Each container runs with the image's default configuration. The query is
# pgdoctor.diagnostics.settings.SNAPSHOT_SQL, so the files load with read_csv.
set -euo pipefail

out=$1
shift
mkdir -p "$out"
sql=$(uv run python -c "from pgdoctor.diagnostics.settings import SNAPSHOT_SQL; print(SNAPSHOT_SQL)")

for tag in "$@"; do
    name="pgd-export-$tag"
    docker run -d --rm --name "$name" -e POSTGRES_PASSWORD=export "postgres:$tag" >/dev/null
    trap 'docker stop "$name" >/dev/null 2>&1 || true' EXIT
    # The entrypoint starts a temporary server for initdb, then restarts:
    # wait for the restart so the export reads the final configuration.
    for _ in $(seq 120); do
        if docker logs "$name" 2>&1 | grep -q "PostgreSQL init process complete" &&
            docker exec "$name" pg_isready -U postgres -q; then
            break
        fi
        sleep 1
    done
    docker exec "$name" psql -U postgres -v ON_ERROR_STOP=1 --csv -c "$sql" >"$out/settings-$tag.csv"
    digest=$(docker image inspect "postgres:$tag" --format '{{index .RepoDigests 0}}')
    echo "$tag $digest $(($(wc -l <"$out/settings-$tag.csv") - 1)) settings"
    docker stop "$name" >/dev/null
    trap - EXIT
done
