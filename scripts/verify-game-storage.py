"""전용 Compose QA DB의 백업/복원과 컨테이너 재생성 후 데이터 보존을 확인한다."""

import argparse
import json
from pathlib import Path
import subprocess
import urllib.request
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="catchbid-split-qa")
    parser.add_argument("--env-file", default=".private/game-separation-qa/compose.env")
    parser.add_argument("--base", default="http://127.0.0.1:18089")
    args = parser.parse_args()
    if not args.project.endswith("-qa"):
        parser.error("전용 -qa Compose 프로젝트만 검증할 수 있습니다.")
    prefix = ["docker", "compose", "--env-file", args.env_file, "-p", args.project]

    def run(command):
        return subprocess.run([*prefix, *command], check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()

    def sql(database, statement):
        return run(["exec", "-T", "postgres", "psql", "-U", "catchbid", "-d", database, "-At", "-v", "ON_ERROR_STOP=1", "-c", statement])

    tables = {"users": "id", "inventory_items": "id", "item_events": "id", "game_commands": "command_id"}

    def digest(database):
        return {table: sql(database, f"SELECT count(*)::text || ':' || md5(coalesce(string_agg(row_to_json(t)::text, '' ORDER BY {key}), '')) FROM {table} t") for table, key in tables.items()}

    assert sql("catchbid", "SELECT count(*) FROM game_commands WHERE status='pending'") == "0", "QA 명령 처리를 먼저 완료해야 합니다."
    baseline = digest("catchbid")
    name = "qa_restore_" + uuid4().hex[:12]
    backup = "/tmp/" + name + ".dump"
    created = False
    try:
        run(["exec", "-T", "postgres", "pg_dump", "-U", "catchbid", "-d", "catchbid", "-Fc", "-f", backup])
        sql("postgres", f'CREATE DATABASE "{name}"')
        created = True
        run(["exec", "-T", "postgres", "pg_restore", "-U", "catchbid", "--exit-on-error", "-d", name, backup])
        restored = digest(name)
        assert baseline == restored, (baseline, restored)
        print("PASS pg_dump/pg_restore preserves users, inventory, events, and command results", flush=True)
    finally:
        if created:
            sql("postgres", f'DROP DATABASE "{name}"')
        run(["exec", "-T", "postgres", "rm", "-f", backup])

    probe_key, probe_value = "qa:storage:" + uuid4().hex, uuid4().hex
    run(["exec", "-T", "redis", "redis-cli", "SET", probe_key, probe_value])
    try:
        run(["restart", "redis"])
        run(["up", "--detach", "--wait", "redis"])
        assert run(["exec", "-T", "redis", "redis-cli", "GET", probe_key]) == probe_value
        print("PASS Redis AOF preserves the QA probe through a graceful restart", flush=True)
    finally:
        run(["exec", "-T", "redis", "redis-cli", "DEL", probe_key])

    run(["up", "--detach", "--force-recreate", "--wait", "backend", "game-a", "game-b"])
    assert digest("catchbid") == baseline
    with urllib.request.urlopen(args.base + "/health", timeout=10) as response:
        assert response.status == 200
    print("PASS recreated application containers preserve data and gateway HTTP recovers", flush=True)
    output = Path(".private/game-separation-qa/storage-result.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"backup_restore": "passed", "redis_graceful_restart": "passed", "recreate_preservation": "passed", "table_digests": baseline}, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
