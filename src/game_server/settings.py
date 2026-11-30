import os
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class GameSettings:
    redis_url: str
    redis_prefix: str
    backend_url: str
    service_key: str
    origin: str
    max_pending_submissions: int = 10000
    max_user_pending_submissions: int = 32

    @classmethod
    def from_environment(cls):
        backend = os.environ["GAME_BACKEND_URL"].rstrip("/")
        origin = os.environ.get("WEB_ORIGIN", "http://127.0.0.1:8000").rstrip("/")
        for value in (backend, origin):
            parsed = urlsplit(value)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username or parsed.password or parsed.query or parsed.fragment
                    or parsed.path):
                raise ValueError("게임 서버 URL에는 http(s) origin만 지정하세요.")
        key = os.environ["GAME_SERVICE_KEY"]
        if len(key.encode("utf-8")) < 32:
            raise ValueError("GAME_SERVICE_KEY는 32바이트 이상이어야 합니다.")
        prefix = os.environ.get("GAME_REDIS_PREFIX", "catchbid:game")
        if not prefix or len(prefix) > 100:
            raise ValueError("GAME_REDIS_PREFIX는 1~100자여야 합니다.")
        maximum = int(os.environ.get("GAME_MAX_PENDING_SUBMISSIONS", "10000"))
        per_user = int(os.environ.get("GAME_MAX_USER_PENDING_SUBMISSIONS", "32"))
        if not 1 <= per_user <= maximum <= 1_000_000:
            raise ValueError("미전달 명령 한도는 1 <= 사용자 한도 <= 전체 한도 <= 1000000이어야 합니다.")
        return cls(os.environ["GAME_REDIS_URL"], prefix, backend, key, origin, maximum, per_user)
