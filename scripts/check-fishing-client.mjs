import assert from "node:assert/strict";
import { test } from "node:test";
import { Fishing } from "../src/static/game/fishing.js";
import { createFishingApi } from "../src/static/game/api.js";
import { createWorldConnection } from "../src/static/game/world-connection.js";

const world = {
    map: { innerWater: [[1, 1]] },
    nearLake: () => true,
    nearestWater: () => ({ x: 20, y: 20 }),
};
const completed = (commandId, itemId = "reward") => ({
    type: "command.status", command_id: commandId, user_id: 7, status: "succeeded",
    result: { id: itemId, definition: { id: "catalog", name: "fish", category: "fish", rarity: "common", icon: "fish" } },
    error: null,
});
function fishing(overrides = {}) {
    const api = {
        beginCast: async () => ({ biteDeadline: performance.now() + 2500 }),
        cancelCast: async () => {},
        catchItem: async (id) => ({ command_id: id, status: "submitting" }),
        getCommand: async (id) => ({ command_id: id, user_id: 7, status: "pending" }),
        acknowledge: async () => {},
        ...overrides.api,
    };
    return new Fishing({
        player: { id: 7, x: 0, y: 0, face: 1, dir: "down" }, world,
        network: { connected: true, synchronize: async () => "connection" },
        signal: new AbortController().signal,
        enabled: true, random: () => 0,
        ...overrides, api,
    });
}
function connectionHarness(options = {}) {
    const originalLocation = globalThis.location, originalSocket = globalThis.WebSocket;
    globalThis.location = { protocol: "https:", host: "qa.invalid" };
    const sockets = [];
    globalThis.WebSocket = class {
        static OPEN = 1;
        static CONNECTING = 0;
        constructor(url) { this.url = url; this.readyState = 0; this.sent = []; sockets.push(this); }
        send(raw) { this.sent.push(JSON.parse(raw)); }
        close(code = 1000) { this.readyState = 3; this.closedCode = code; }
        receive(message) { this.onmessage({ data: JSON.stringify(message) }); }
    };
    const scope = new AbortController();
    const player = { id: 7, x: 1, y: 2, face: 1, dir: "down", skin: "angler" };
    const connection = createWorldConnection({
        player, room: "world", signal: scope.signal,
        status: { dataset: {} }, onDisconnect() {}, navigate() {}, ...options,
    });
    connection.connect();
    const socket = sockets[0];
    socket.readyState = 1;
    socket.onopen();
    socket.receive({ type: "welcome", id: "7", connection_id: "connection", x: 1, y: 2 });
    return {
        connection, sockets, socket, player,
        close() { scope.abort(); globalThis.location = originalLocation; globalThis.WebSocket = originalSocket; },
    };
}

test("규약 위반과 중복 접속 종료는 자동 재접속하지 않는다", async () => {
    for (const code of [1003, 1008, 1009, 4409]) {
        const harness = connectionHarness();
        try {
            await harness.socket.onclose({ code });
            harness.connection.connect();
            assert.equal(harness.sockets.length, 1, `close code ${code}`);
            assert.equal(harness.connection.connected, false);
        } finally { harness.close(); }
    }
});

test("입질 전에 당기면 지급하지 않고 실제 경과 시간으로 입질을 만료한다", async () => {
    const game = fishing({ api: { catchItem: () => assert.fail("unexpected grant") } });
    game.act(); await game.cast(); game.update(550);
    assert.equal(game.state, "waiting");
    game.act();
    assert.equal(game.state, "missed");
    game.cooldownUntil = 0;
    await game.cast(); game.update(550);
    game.biteDeadline = performance.now() - 1500;
    game.update(1); game.update(1);
    assert.equal(game.state, "missed");
});

test("입질 연타는 하나의 명령이며 접수와 완료를 분리하고 대기 중 이동한다", async () => {
    let resolve, calls = 0;
    const game = fishing({ api: { catchItem: () => { calls++; return new Promise((done) => resolve = done); } } });
    game.act(); await game.cast(); game.update(550);
    game.biteDeadline = performance.now(); game.update(1);
    const id = game.castId;
    game.act(); game.act(); game.act();
    assert.equal(calls, 1);
    assert.equal(game.canMove, true);
    resolve({ command_id: id, status: "submitting" });
    await Promise.resolve();
    assert.equal(game.state, "submitting");
    assert.equal(game.caught, null);
    game.handleCommand({ command_id: id, user_id: 7, status: "pending" });
    assert.equal(game.state, "pending");
    game.cancel();
    await game.cast();
    assert.equal(game.castId, id);
    assert.equal(game.caught, null);
    game.handleCommand(completed(id));
    assert.equal(game.state, "caught");
    assert.equal(game.caught.id, "reward");
});

test("응답 유실은 먼저 같은 ID로 조회하고 미접수 확인 때만 같은 낚시 명령을 다시 보낸다", async () => {
    const sent = [], queried = [];
    const game = fishing({ api: {
        catchItem: async (id) => {
            sent.push(id);
            if (sent.length === 1) throw Object.assign(new Error("timeout"), { uncertain: true });
            return { command_id: id, status: "submitting" };
        },
        getCommand: async (id) => {
            queried.push(id);
            throw Object.assign(new Error("not found"), { code: "COMMAND_NOT_FOUND" });
        },
    } });
    game.castId = "same-cast";
    await game.reel();
    assert.equal(game.state, "uncertain");
    assert.equal(game.canMove, true);
    game.cancel(); game.disconnect();
    await game.reel();
    assert.deepEqual(sent, ["same-cast", "same-cast"]);
    assert.deepEqual(queried, ["same-cast"]);
    assert.equal(game.state, "submitting");
});

test("이미 접수된 요청은 결과 조회로 복구하며 지급을 다시 요청하지 않는다", async () => {
    let catches = 0;
    const game = fishing({ api: {
        catchItem: async () => { catches++; },
        getCommand: async () => completed("same-cast"),
    } });
    game.castId = "same-cast";
    game.setState("uncertain");
    await game.reel();
    assert.equal(catches, 0);
    assert.equal(game.state, "caught");
});

test("완료 패킷이 접수 reply보다 먼저 도착해도 완료 상태를 되돌리지 않는다", async () => {
    let resolve;
    const game = fishing({ api: { catchItem: () => new Promise((done) => resolve = done) } });
    game.castId = "cast";
    const request = game.reel();
    game.handleCommand(completed("cast"));
    resolve({ command_id: "cast", status: "submitting" });
    await request;
    assert.equal(game.state, "caught");
    game.handleCommand({ command_id: "cast", user_id: 7, status: "pending" });
    assert.equal(game.state, "caught");
});

test("재접속 완료 결과는 화면 반영 후 ACK하고 반복 통지는 중복 표시하지 않는다", async () => {
    const acknowledgements = [];
    const game = fishing({ api: { acknowledge: async (id) => acknowledgements.push(id) } });
    game.handleCommand(completed("old-cast"));
    assert.equal(game.state, "caught");
    assert.deepEqual(acknowledgements, []);
    game.confirmVisibleResult();
    assert.deepEqual(acknowledgements, ["old-cast"]);
    game.again();
    game.handleCommand(completed("old-cast"));
    assert.equal(game.caught, null);
    assert.equal(game.state, "rodOut");
});

test("여러 복구 결과는 순서대로 표시하며 다른 사용자 결과를 거절한다", () => {
    const game = fishing();
    game.handleCommand({ ...completed("foreign"), user_id: 8 });
    assert.equal(game.state, "idle");
    game.handleCommand(completed("one", "item-one"));
    game.handleCommand(completed("two", "item-two"));
    assert.equal(game.caught.id, "item-one");
    game.confirmVisibleResult(); game.again();
    assert.equal(game.caught.id, "item-two");
    assert.equal(game.resultQueue.length, 0);
});

test("이전 페이지와 이전 사용자의 늦은 응답을 새 상태에 반영하지 않는다", async () => {
    for (const changeUser of [false, true]) {
        const controller = new AbortController();
        let resolve;
        const game = fishing({ signal: controller.signal, api: { catchItem: () => new Promise((done) => resolve = done) } });
        game.castId = "old-cast";
        const request = game.reel();
        if (changeUser) { game.player.id = 8; game.resetIdentity(); }
        else controller.abort();
        resolve(completed("old-cast"));
        await request;
        assert.equal(game.caught, null);
    }
});

test("확정 오류는 실패 안내하고 쿨다운과 낚시 비활성 설정을 유지한다", async () => {
    const game = fishing({ api: { catchItem: async () => { throw Object.assign(new Error("cooldown"), { retryAfter: 10 }); } } });
    game.castId = "cast";
    await game.reel(); game.act();
    assert.equal(game.state, "missed");
    assert.equal(game.unresolved.size, 0);
    assert.ok(game.cooldownLeft > 0);
    const disabled = fishing({ enabled: false, api: { catchItem: () => assert.fail("disabled grant") } });
    disabled.act();
    assert.equal(disabled.state, "idle");
});

test("게임 API는 HTTP 없이 WebSocket 명령만 전송하고 오류를 보존한다", async () => {
    const calls = [];
    const originalFetch = globalThis.fetch;
    globalThis.fetch = () => assert.fail("game HTTP request");
    try {
        const api = createFishingApi(new AbortController().signal, { request: async (type, fields) => {
            calls.push({ type, ...fields });
            if (type === "cast.catch") throw Object.assign(new Error("cooldown"), { retryAfter: 7 });
            return { status: "pending" };
        } });
        await assert.rejects(api.catchItem("cast"), (error) => error.retryAfter === 7);
        await api.getCommand("cast");
        await api.acknowledge("cast");
        assert.deepEqual(calls, [
            { type: "cast.catch", cast_id: "cast" },
            { type: "command.get", command_id: "cast" },
            { type: "command.ack", command_id: "cast" },
        ]);
    } finally { globalThis.fetch = originalFetch; }
});

test("WebSocket 요청은 ID별 reply와 연결하고 지연 중에도 이동을 보낸다", async () => {
    const harness = connectionHarness({ wsUrl: "wss://game.qa.invalid/v1/ws/world" });
    try {
        assert.equal(harness.socket.url, "wss://game.qa.invalid/v1/ws/world");
        const promise = harness.connection.request("cast.catch", { cast_id: "cast" });
        const request = harness.socket.sent.at(-1);
        await new Promise((resolve) => setTimeout(resolve, 120));
        assert.equal(harness.socket.sent.at(-1).type, "move");
        harness.socket.receive({ type: "reply", request_id: request.request_id, ok: true, data: { status: "submitting" } });
        assert.deepEqual(await promise, { status: "submitting" });
    } finally { harness.close(); }
});

test("요청 시간 초과와 연결 종료는 불확실한 결과이며 대기를 정리한다", async () => {
    const harness = connectionHarness({ requestTimeout: 15 });
    try {
        await assert.rejects(harness.connection.request("command.get", { command_id: "a" }), (error) => error.uncertain);
        const promise = harness.connection.request("command.get", { command_id: "b" });
        const rejected = assert.rejects(promise, (error) => error.uncertain);
        await harness.socket.onclose({ code: 1008 });
        await rejected;
    } finally { harness.close(); }
});

test("다른 사용자 상태와 이전 소켓 응답은 현재 사용자에게 전달하지 않는다", () => {
    const statuses = [], identities = [];
    const harness = connectionHarness({ onCommandStatus: (message) => statuses.push(message), onIdentityChange: (...ids) => identities.push(ids) });
    try {
        harness.socket.receive({ ...completed("other"), user_id: 8 });
        harness.socket.receive(completed("mine"));
        assert.deepEqual(statuses.map((message) => message.command_id), ["mine"]);
        harness.socket.receive({ type: "welcome", id: 8, connection_id: "new-user", x: 0, y: 0 });
        assert.deepEqual(identities, [[8, "7"]]);
        harness.socket.receive(completed("old-user"));
        assert.equal(statuses.length, 1);
    } finally { harness.close(); }
});

test("대기 요청 수를 제한하고 인프라 오류와 업무 오류를 구분한다", async () => {
    const harness = connectionHarness();
    try {
        for (const code of ["BACKEND_UNAVAILABLE", "WORLD_UNAVAILABLE", "COMMAND_BUSY", "CAST_FINISHED"]) {
            const promise = harness.connection.request("cast.catch", { cast_id: "cast" });
            const request = harness.socket.sent.at(-1);
            harness.socket.receive({ type: "reply", request_id: request.request_id, ok: false, error: { code, message: "error" } });
            await assert.rejects(promise, (error) => error.code === code && error.uncertain === (code !== "CAST_FINISHED"));
        }
        const pending = Array.from({ length: 32 }, () => harness.connection.request("command.get", { command_id: "cast" }).catch((error) => error));
        await assert.rejects(harness.connection.request("command.get"), (error) => error.uncertain);
        await harness.socket.onclose({ code: 1008 });
        assert.equal((await Promise.all(pending)).length, 32);
    } finally { harness.close(); }
});

test("최종 실패 안내를 실제 표시하기 전에는 이동과 연결 종료가 결과를 버리지 않는다", () => {
    const acks = [];
    const game = fishing({ api: { acknowledge: async (id) => acks.push(id) } });
    game.handleCommand({ command_id: "failed-cast", user_id: 7, status: "failed", error: { message: "지급 실패" } });
    game.cancel(); game.disconnect();
    assert.equal(game.state, "missed");
    assert.deepEqual(acks, []);
    game.confirmVisibleResult();
    assert.deepEqual(acks, ["failed-cast"]);
    game.cancel();
    assert.equal(game.state, "idle");
});

test("동일 아이템을 가리키는 복구 결과가 큐에 겹쳐도 실제 표시는 한 번이다", () => {
    const game = fishing();
    game.handleCommand(completed("first", "one-item"));
    game.handleCommand(completed("duplicate", "one-item"));
    game.confirmVisibleResult(); game.again();
    assert.equal(game.state, "rodOut");
    assert.equal(game.caught, null);
    assert.ok(game.confirmed.has("duplicate"));
});

test("다른 복구 결과를 표시하는 동안 새 지급 reply가 화면을 덮어쓰지 않는다", async () => {
    let resolve;
    const game = fishing({ api: { catchItem: () => new Promise((done) => resolve = done) } });
    game.castId = "new-cast";
    const request = game.reel();
    game.handleCommand(completed("old-cast", "old-item"));
    resolve({ command_id: "new-cast", status: "submitting" });
    await request;
    assert.equal(game.state, "caught");
    assert.equal(game.caught.id, "old-item");
    game.confirmVisibleResult(); game.again();
    assert.equal(game.state, "pending");
    assert.equal(game.castId, "new-cast");
});

test("재접속 시 미전달 요청도 보존하고 영구 접수와 구분한다", async () => {
    const game = fishing();
    game.handleCommand({ command_id: "unsent", user_id: 7, status: "submitting" });
    assert.equal(game.state, "submitting");
    assert.equal(game.canMove, true);
    game.cancel(); await game.cast();
    assert.equal(game.castId, "unsent");
    assert.ok(game.unresolved.has("unsent"));
});

test("서버가 완료 상태를 반복 전송하지 않아도 ACK 일시 실패를 재시도한다", async () => {
    let attempts = 0;
    const controller = new AbortController();
    const game = fishing({ signal: controller.signal, api: { acknowledge: async () => {
        attempts++;
        if (attempts === 1) throw new Error("backend temporarily unavailable");
    } } });
    try {
        game.handleCommand(completed("ack-retry"));
        game.confirmVisibleResult();
        await new Promise((resolve) => setTimeout(resolve, 550));
        assert.equal(attempts, 2);
        assert.equal(game.resultQueue.length, 0);
        assert.equal(game.caught.id, "reward");
    } finally { controller.abort(); }
});

test("복구 결과 ACK를 한꺼번에 보내지 않고 페이지 종료 시 대기 전송을 취소한다", async () => {
    const sent = [];
    const controller = new AbortController();
    const game = fishing({ signal: controller.signal, api: { acknowledge: async (id) => sent.push(id) } });
    game.acknowledge("one");
    game.acknowledge("two");
    game.acknowledge("three");
    assert.deepEqual(sent, ["one"]);
    await new Promise((resolve) => setTimeout(resolve, 240));
    assert.deepEqual(sent, ["one", "two"]);
    controller.abort();
    await new Promise((resolve) => setTimeout(resolve, 200));
    assert.deepEqual(sent, ["one", "two"]);
});
