"""로컬 분리 서버의 두 계정 브라우저 QA. 공개 가입/로그인/낚시만 사용한다.

QA_GAME_BASE=http://127.0.0.1:18089
uv run --frozen --with playwright python scripts/verify-game-browser.py

별도 QA 서비스와 낚시 카탈로그 시드가 필요하다. 계정은 qa_sep_ 접두사이며
테스트 DB에 남긴다. 운영 DB나 내부 API에 직접 접근하지 않는다.
"""

import asyncio
import json
import os
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.async_api import async_playwright, expect


ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / ".private" / "game-separation-qa" / "browser"
BASE = os.environ.get("QA_GAME_BASE", "http://127.0.0.1:18089").rstrip("/")

# 게임이 공개하는 디버그 읽기 정보로 충돌 없는 경로를 찾는다. 위치를 직접 바꾸지 않는다.
FIND_WATER_PATH = r"""() => {
    const { PLAYER: player, fishing } = window.fa;
    const map = fishing.world.map, width = map.cols * 16, height = map.rows * 16;
    const valid = (x, y) => {
        if (x + 3 < 0 || y < 0 || x + 13 > width || y + 16 > height) return false;
        for (let py = Math.floor(y + 10); py <= Math.floor(y + 15); py++)
            for (let px = Math.floor(x + 3); px <= Math.floor(x + 12); px++)
                if (map.block[py * width + px]) return false;
        return true;
    };
    const near = (x, y) => {
        const fx = x + 8, fy = y + 13, fc = Math.floor(fx / 16), fr = Math.floor(fy / 16);
        for (let r = fr - 3; r <= fr + 3; r++) for (let c = fc - 3; c <= fc + 3; c++) {
            if (!map.water[r]?.[c]) continue;
            const dx = Math.max(c * 16 - fx, 0, fx - (c + 1) * 16);
            const dy = Math.max(r * 16 - fy, 0, fy - (r + 1) * 16);
            if (Math.hypot(dx, dy) <= 9) return true;
        }
        return false;
    };
    const nodes = [{x: player.x, y: player.y, ox: 0, oy: 0, parent: -1}], seen = new Set(['0,0']);
    for (let index = 0; index < nodes.length && index < 150000; index++) {
        const node = nodes[index];
        if (near(node.x, node.y)) {
            const path = [];
            for (let cursor = index; cursor >= 0; cursor = nodes[cursor].parent) path.push(nodes[cursor]);
            return path.reverse().map(({x, y}) => ({x, y}));
        }
        for (const [dx, dy] of [[0,1],[1,0],[0,-1],[-1,0]]) {
            const ox = node.ox + dx, oy = node.oy + dy, key = `${ox},${oy}`;
            if (seen.has(key)) continue;
            seen.add(key);
            if (![1,2,3,4].every(n => valid(node.x + dx*n, node.y + dy*n))) continue;
            nodes.push({x: node.x + dx*4, y: node.y + dy*4, ox, oy, parent: index});
        }
    }
    throw new Error('도달 가능한 물가 경로를 찾지 못했습니다.');
}"""


async def walk_to_water(page):
    segments = 0
    while not await page.evaluate("fa.fishing.world.nearLake()"):
        path = await page.evaluate(FIND_WATER_PATH)
        if len(path) < 2:
            break
        start, next_point = path[:2]
        dx, dy = next_point["x"] - start["x"], next_point["y"] - start["y"]
        end = next_point
        for point in path[2:9]:
            if dx and point["y"] == start["y"] and (point["x"] - end["x"]) * dx > 0:
                end = point
            elif dy and point["x"] == start["x"] and (point["y"] - end["y"]) * dy > 0:
                end = point
            else:
                break
        axis = "x" if dx else "y"
        sign = 1 if (dx or dy) > 0 else -1
        key = ("ArrowRight" if sign > 0 else "ArrowLeft") if dx else ("ArrowDown" if sign > 0 else "ArrowUp")
        await page.keyboard.down(key)
        try:
            await page.wait_for_function(
                "([axis, target, sign]) => fa.fishing.world.nearLake() || (fa.PLAYER[axis] - target) * sign >= -0.5",
                arg=[axis, end[axis], sign], timeout=5000,
            )
        finally:
            await page.keyboard.up(key)
        await page.evaluate("fa.network.synchronize()")
        segments += 1
        assert segments <= 80, "물가 이동 경로가 수렴하지 않습니다."
    assert await page.evaluate("fa.fishing.world.nearLake()")
    return {"segments": segments, **await page.evaluate("({x: fa.PLAYER.x, y: fa.PLAYER.y})")}


async def main():
    parts = urlsplit(BASE)
    if parts.scheme not in {"http", "https"} or parts.hostname not in {"127.0.0.1", "localhost", "::1"} or parts.username or parts.path:
        raise ValueError("QA_GAME_BASE는 로컬 QA 서버 origin이어야 합니다.")
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    result = {"base": BASE, "status": "running", "checks": [], "errors": [], "failed_assets": [], "console_errors": []}
    suffix = uuid4().hex[:12]
    pages, contexts, delayed_tasks = [], [], set()
    frames = [[], []]
    closed = [0, 0]
    opened = [0, 0]
    delay_terminal = {"enabled": False, "delayed": 0}

    def passed(name, **details):
        result["checks"].append({"name": name, **details})
        print("PASS", name, json.dumps(details, ensure_ascii=False), flush=True)

    async with async_playwright() as pw:
        executable = Path(pw.chromium.executable_path)
        browser = await pw.chromium.launch(
            **({} if executable.exists() else {"channel": "chrome"}),
            args=["--disable-background-timer-throttling", "--disable-renderer-backgrounding"],
        )
        result["browser"] = browser.version
        try:
            for index in range(2):
                context = await browser.new_context(viewport={"width": 1280, "height": 900})
                contexts.append(context)
                login_id = f"qa_sep_{suffix}_{index}"
                password = "qa_" + uuid4().hex
                response = await context.request.post(BASE + "/v1/auth/register", data={
                    "login_id": login_id, "display_name": f"QA 낚시꾼 {index + 1}", "password": password,
                })
                assert response.status == 201, f"회원가입 실패: {response.status} {await response.text()}"
                response = await context.request.post(BASE + "/login", form={"login_id": login_id, "password": password}, headers={"Origin": BASE})
                assert response.ok, f"로그인 실패: {response.status}"
                page = await context.new_page()
                pages.append(page)
                page.on("pageerror", lambda error: result["errors"].append(str(error)))
                page.on("console", lambda message: result["console_errors"].append(message.text) if message.type == "error" else None)
                page.on("response", lambda response: result["failed_assets"].append({"url": response.url, "status": response.status})
                        if "/static/" in response.url and response.status >= 400 else None)

                async def intercept(route, account_index=index):
                    server = route.connect_to_server()
                    opened[account_index] += 1

                    def client_message(raw):
                        if isinstance(raw, str):
                            message = json.loads(raw)
                            if message.get("type") != "move":
                                frames[account_index].append({"direction": "sent", "type": message.get("type"), "command_id": message.get("command_id"), "cast_id": message.get("cast_id"), "time": time.monotonic()})
                        server.send(raw)

                    async def deliver(raw):
                        await asyncio.sleep(1.5)
                        route.send(raw)

                    def server_message(raw):
                        message = json.loads(raw) if isinstance(raw, str) else {}
                        if message.get("type") == "command.status":
                            frames[account_index].append({"direction": "received", "type": message.get("type"), "command_id": message.get("command_id"), "status": message.get("status"), "time": time.monotonic()})
                        if account_index == 0 and delay_terminal["enabled"] and message.get("type") == "command.status" and message.get("status") in {"succeeded", "failed"}:
                            delay_terminal["delayed"] += 1
                            task = asyncio.create_task(deliver(raw))
                            delayed_tasks.add(task)
                            task.add_done_callback(delayed_tasks.discard)
                        else:
                            route.send(raw)

                    async def client_close(code, reason):
                        closed[account_index] += 1
                        await server.close(code=code or 1000, reason=reason or "")

                    route.on_message(client_message)
                    route.on_close(client_close)
                    server.on_message(server_message)

                await page.route_web_socket("**/v1/ws/world", intercept)
                await page.goto(BASE + "/v1/play?map=lake&debug=1")
                await page.wait_for_function("window.fa?.network.connected", timeout=30000)
                await expect(page.locator("#stage canvas")).to_have_count(1)
            a, b = pages
            for page in pages:
                await expect(page.locator("#names > div")).to_have_count(1, timeout=15000)
            passed("two_accounts_shared_world", websocket_connections=opened.copy(),
                   note="서로 다른 upstream 연결 여부는 gateway/game 프로세스 로그와 별도 대조")

            await b.locator("#skin-btn").click()
            await b.locator('[data-skin="ghost"]').click()
            await a.wait_for_function("[...fa.network.others.values()].some(player => player.skin === 'ghost')")
            before = await a.evaluate("[...fa.network.others.values()][0].y")
            await b.keyboard.press("ArrowDown", delay=300)
            await a.wait_for_function("before => [...fa.network.others.values()][0].y > before + 3", arg=before)
            passed("remote_movement_and_skin")

            # lake의 시작점은 이미 물가다. 실제 키 입력으로 떨어졌다가 검증된 경로로 복귀한다.
            start_x = await a.evaluate("fa.PLAYER.x")
            await a.keyboard.press("ArrowLeft", delay=600)
            await a.evaluate("fa.network.synchronize()")
            assert await a.evaluate("start => fa.PLAYER.x < start - 10 && !fa.fishing.world.nearLake()", start_x)
            position = await walk_to_water(a)
            assert position["segments"] > 0
            passed("valid_keyboard_path_to_water", **position)
            # 읽기용 충돌 디버그 표시는 검증에 사용하되 사용자 화면 캡처에서는 숨긴다.
            await a.evaluate("fa.scene.children.list.forEach(child => { if (child.texture?.key === 'blockmask' || child.depth === 1000001) child.setVisible(false); })")
            delay_terminal["enabled"] = True
            await a.keyboard.press("Space")
            await a.keyboard.press("Space")
            await a.wait_for_function("fa.fishing.state === 'bite'", timeout=12000, polling=20)
            cast_id = await a.evaluate("fa.fishing.castId")
            await a.keyboard.press("Space")
            await a.wait_for_function("['reeling','submitting','pending'].includes(fa.fishing.state)", timeout=5000, polling=10)
            assert await a.evaluate("fa.fishing.canMove && !fa.fishing.caught")
            before = await a.evaluate("({x:fa.PLAYER.x, y:fa.PLAYER.y})")
            await a.keyboard.press("ArrowLeft", delay=200)
            after = await a.evaluate("({x:fa.PLAYER.x, y:fa.PLAYER.y, state:fa.fishing.state, cast:fa.fishing.castId})")
            assert abs(after["x"] - before["x"]) + abs(after["y"] - before["y"]) > 1, (before, after)
            assert after["cast"] == cast_id and after["state"] in {"reeling", "submitting", "pending"}, after
            await a.screenshot(path=str(ARTIFACTS / "pending-desktop.png"), full_page=True)
            await expect(a.locator("#catch")).to_be_visible(timeout=15000)
            assert delay_terminal["delayed"] >= 1
            item = await a.evaluate("fa.fishing.caught")
            assert item["id"]
            await a.wait_for_function("fa.fishing.acknowledging.size === 0 && fa.fishing.ackRetryTimers.size === 0", timeout=10000)
            assert any(frame["type"] == "command.ack" and frame["command_id"] == cast_id for frame in frames[0])
            passed("fishing_completion_and_movement_while_notification_delayed", command_id=cast_id, item_id=item["id"],
                   delay_ms=1500, note="실제 서버 결과의 브라우저 전달만 지연, 백엔드 처리 속도 측정은 아님")
            await a.screenshot(path=str(ARTIFACTS / "completed-desktop.png"), full_page=True)
            delay_terminal["enabled"] = False

            await a.locator('#catch [data-open="/inventory"]').click()
            await expect(a.locator("#overlay")).to_be_visible()
            inventory = a.frame_locator("#ov-frame")
            await expect(inventory.locator(f'a.slot[href*="item={item["id"]}"]')).to_have_count(1)
            await a.locator("#ov-close").click()
            await expect(a.locator("#overlay")).to_be_hidden()
            passed("confirmed_item_in_inventory")
            await a.locator("#again").click()

            # 본문 전환은 기존 소켓을 닫고, 돌아오면 새 소켓 한 개를 만든다.
            old_opened, old_closed = opened[0], closed[0]
            await a.locator('.topbar a[href="/inventory"]').click()
            await expect(a.locator("#stage canvas")).to_have_count(0)
            for _ in range(30):
                if closed[0] > old_closed:
                    break
                await asyncio.sleep(0.1)
            assert closed[0] == old_closed + 1, closed
            play_link = a.locator('.topbar a[href="/v1/play"]')
            await play_link.evaluate("element => element.href = '/v1/play?map=lake&debug=1'")
            await a.locator('.topbar a[href="/v1/play?map=lake&debug=1"]').click()
            await a.wait_for_function("window.fa?.network.connected", timeout=20000)
            await expect(a.locator("#names > div")).to_have_count(1, timeout=15000)
            assert opened[0] == old_opened + 1, opened
            assert await a.evaluate("fa.fishing.caught === null")
            passed("navigation_socket_cleanup_and_return", opened=opened[0], closed=closed[0])

            await a.set_viewport_size({"width": 390, "height": 844})
            await a.evaluate("fa.scene.children.list.forEach(child => { if (child.texture?.key === 'blockmask' || child.depth === 1000001) child.setVisible(false); })")
            await a.wait_for_function("document.documentElement.scrollWidth <= innerWidth", timeout=5000)
            await a.screenshot(path=str(ARTIFACTS / "mobile-390.png"), full_page=True)
            passed("mobile_390_no_horizontal_overflow", width_px=390)
            assert not result["errors"], result["errors"]
            assert not result["failed_assets"], result["failed_assets"]
            assert not result["console_errors"], result["console_errors"]
            result["status"] = "passed"
        except Exception as error:
            result["status"] = "failed"
            result["failure"] = {"type": type(error).__name__, "message": str(error)}
            raise
        finally:
            result["frames"] = frames
            result["websocket_connections"] = opened
            result["websocket_closes"] = closed
            for index, page in enumerate(pages):
                try:
                    await page.screenshot(path=str(ARTIFACTS / f"last-page-{index}.png"), full_page=True)
                except Exception:
                    pass
            for task in delayed_tasks:
                task.cancel()
            if delayed_tasks:
                await asyncio.gather(*delayed_tasks, return_exceptions=True)
            (ARTIFACTS / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
