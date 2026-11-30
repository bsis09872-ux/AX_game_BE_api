"""Docker Compose 로컬 실행용 비밀 설정을 생성한다. 기존 파일은 덮어쓰지 않는다."""

import argparse
from pathlib import Path
import secrets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".private/game-local.env"))
    parser.add_argument("--port", type=int, default=18080)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("port는 1024~65535 범위여야 합니다.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    values = {
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "JWT_SECRET_KEY": secrets.token_hex(48),
        "GAME_SERVICE_KEY": secrets.token_hex(48),
        "WEB_ORIGIN": f"http://127.0.0.1:{args.port}",
        "GAME_PUBLIC_PORT": str(args.port),
    }
    with args.output.open("x", encoding="utf-8") as output:
        output.write("".join(f"{key}={value}\n" for key, value in values.items()))
    print(f"로컬 설정 생성: {args.output.resolve()}")


if __name__ == "__main__":
    main()
