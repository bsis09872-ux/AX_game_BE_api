import os


def get_service_key() -> bytes:
    value = os.environ.get("GAME_SERVICE_KEY", "")
    if len(value.encode("utf-8")) < 32 or not value.strip():
        raise ValueError("GAME_SERVICE_KEY는 32바이트 이상의 별도 비밀값이어야 합니다.")
    return value.encode("utf-8")


def initialize_game_backend() -> None:
    get_service_key()
