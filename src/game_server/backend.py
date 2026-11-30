"""서비스 인증을 사용하는 비동기 내부 HTTP 클라이언트."""

import httpx


class BackendError(Exception):
    def __init__(self, status, code="BACKEND_UNAVAILABLE", message="업무 서버 응답을 확인하지 못했습니다."):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class BackendClient:
    def __init__(self, settings):
        self.client = httpx.AsyncClient(
            base_url=settings.backend_url + "/internal/v1/game/",
            headers={"X-Game-Service-Key": settings.service_key},
            timeout=httpx.Timeout(3.0), follow_redirects=False, trust_env=False,
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
        )

    async def close(self):
        await self.client.aclose()

    async def request(self, method, path, **kwargs):
        try:
            response = await self.client.request(method, path, **kwargs)
        except httpx.HTTPError as error:
            raise BackendError(503) from error
        if not 200 <= response.status_code < 300:
            code, message = "BACKEND_UNAVAILABLE", "업무 서버 응답을 확인하지 못했습니다."
            try:
                detail = response.json().get("detail", {})
                if isinstance(detail, dict):
                    code, message = detail.get("code", code), detail.get("message", message)
            except (ValueError, AttributeError):
                pass
            raise BackendError(response.status_code, code, message)
        if response.status_code == 204:
            return None
        try:
            return response.json()
        except ValueError as error:
            raise BackendError(502) from error

    async def authenticate(self, token):
        return await self.request("POST", "auth", json={"access_token": token})

    async def submit(self, command):
        return await self.request("POST", "commands", json=command)

    async def get(self, command_id, user_id):
        return await self.request("GET", f"commands/{command_id}", params={"user_id": user_id})

    async def outstanding(self, user_id, cursor=None):
        params = {"user_id": user_id}
        if cursor is not None:
            params["cursor"] = cursor
        return await self.request("GET", "commands", params=params)

    async def ack(self, command_id, user_id):
        return await self.request("POST", f"commands/{command_id}/ack", json={"user_id": user_id})
