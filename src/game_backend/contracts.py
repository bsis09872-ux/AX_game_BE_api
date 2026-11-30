"""명령 식별, 페이지 이동과 재시도에 사용하는 기술 독립 규칙."""

import base64
import hashlib
import json
from datetime import datetime
from uuid import UUID


def command_fingerprint(command_id: UUID, user_id: int, kind: str, payload: dict) -> str:
    # 접속 복구 후 새 로그인 세션으로 재전송해도 같은 업무다.
    encoded = json.dumps(
        {"command_id": str(command_id), "user_id": user_id, "kind": kind, "payload": payload},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def encode_cursor(created_at: datetime, command_id: UUID) -> str:
    raw = json.dumps([created_at.isoformat(), str(command_id)], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("ascii")).decode("ascii").rstrip("=")


def decode_cursor(value: str) -> tuple[datetime, UUID]:
    try:
        if len(value) > 256:
            raise ValueError()
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        parts = json.loads(raw)
        if not isinstance(parts, list) or len(parts) != 2:
            raise ValueError()
        created_at, command_id = datetime.fromisoformat(parts[0]), UUID(parts[1])
        if created_at.tzinfo is None:
            raise ValueError()
        return created_at, command_id
    except (ValueError, TypeError, UnicodeError, AttributeError) as error:
        raise ValueError("올바르지 않은 페이지 커서입니다.") from error


def retry_delay(attempt_count: int) -> float:
    # 실패 명령 하나가 큐를 독점하지 않으며 최대 대기는 30초다.
    return min(30.0, 0.5 * (2 ** min(max(attempt_count - 1, 0), 6)))
