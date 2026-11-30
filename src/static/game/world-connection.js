import { ensureSession } from "../auth-session.js";

// 페이지가 소켓, 명령 대기, 재접속과 하트비트 수명을 소유한다.
export function createWorldConnection({
    player, room, signal, navigate, status, onDisconnect,
    onCommandStatus = () => {}, onIdentityChange = () => {},
    wsUrl, requestTimeout = 8000,
}) {
    let socket, retryTimer, heartbeat;
    let sequence = 0,
        acknowledged = -1,
        attempts = 0,
        lastReply = 0;
    let connectionId = null;
    let stopped = false;
    const others = new Map();
    const waiting = new Set();
    const requests = new Map();

    function connectionError(message) {
        return Object.assign(new Error(message), { uncertain: true });
    }

    function setStatus(text) {
        status.dataset.networkStatus = text;
    }

    function clearWaiters() {
        for (const waiter of waiting) waiter.reject(connectionError("낚시터 연결을 확인해 주세요."));
        waiting.clear();
        for (const waiter of requests.values()) waiter.reject(connectionError("연결이 끊겼습니다. 같은 요청의 결과를 다시 확인해 주세요."));
        requests.clear();
    }

    function sendMove() {
        if (!connectionId || socket?.readyState !== WebSocket.OPEN) return null;
        const seq = sequence++;
        socket.send(
            JSON.stringify({
                type: "move",
                seq,
                x: player.x,
                y: player.y,
                face: player.face,
                direction: player.dir,
                skin: player.skin,
                pose: player.pose || (player.walking ? "walk" : "idle"),
            }),
        );
        return seq;
    }

    function connect() {
        if (stopped || signal.aborted) return;
        setStatus("연결 중…");
        const protocol = location.protocol === "https:" ? "wss:" : "ws:";
        lastReply = performance.now();
        const current = new WebSocket(wsUrl || `${protocol}//${location.host}/v1/ws/world`);
        socket = current;

        current.onopen = () => {
            if (current !== socket || stopped || signal.aborted) return;
            lastReply = performance.now();
            current.send(JSON.stringify({ type: "hello", room, skin: player.skin }));
        };

        current.onmessage = (event) => {
            if (current !== socket || signal.aborted || stopped) return;
            lastReply = performance.now();
            let message;
            try { message = JSON.parse(event.data); }
            catch { current.close(1008); return; }
            if (!message || typeof message !== "object") { current.close(1008); return; }
            if (message.type === "welcome") {
                const previousUser = player.id;
                connectionId = message.connection_id;
                sequence = 0;
                acknowledged = -1;
                attempts = 0;
                player.x = message.x;
                player.y = message.y;
                player.walking = false;
                player.id = message.id;
                if (previousUser != null && String(previousUser) !== String(message.id))
                    onIdentityChange(message.id, previousUser);
                sendMove();
            } else if (message.type === "reply") {
                const waiter = requests.get(message.request_id);
                if (!waiter) return;
                if (message.ok === true) waiter.resolve(message.data);
                else {
                    const error = message.error || {};
                    waiter.reject(Object.assign(new Error(error.message || "요청을 처리하지 못했습니다."), {
                        code: error.code,
                        retryAfter: Number(error.retry_after) || 0,
                        uncertain: Boolean(error.uncertain) || ["BACKEND_UNAVAILABLE", "WORLD_UNAVAILABLE", "COMMAND_BUSY"].includes(error.code),
                    }));
                }
            } else if (message.type === "command.status") {
                if (connectionId && String(message.user_id) === String(player.id)) onCommandStatus(message);
            } else if (message.type === "state") {
                const present = new Set();
                for (const remote of message.players) {
                    if (String(remote.id) === String(player.id)) {
                        acknowledged = Math.max(acknowledged, remote.seq);
                        continue;
                    }
                    present.add(remote.id);
                    const previous = others.get(remote.id);
                    others.set(remote.id, {
                        ...remote,
                        receivedAt: performance.now(),
                        fromX: previous?.drawX ?? remote.x,
                        fromY: previous?.drawY ?? remote.y,
                        drawX: previous?.drawX ?? remote.x,
                        drawY: previous?.drawY ?? remote.y,
                    });
                }
                for (const id of others.keys()) if (!present.has(id)) others.delete(id);
                for (const waiter of waiting) {
                    if (acknowledged >= waiter.seq) {
                        waiting.delete(waiter);
                        waiter.resolve(connectionId);
                    }
                }
                setStatus(`${message.players.length}명 접속`);
            } else if (message.type === "correct") {
                player.x = message.x;
                player.y = message.y;
                player.walking = false;
                onDisconnect();
            } else if (message.type === "error") {
                setStatus(message.message);
            }
        };

        current.onclose = async (event) => {
            if (current !== socket) return;
            connectionId = null;
            others.clear();
            clearWaiters();
            onDisconnect();
            if (stopped || signal.aborted) return;
            if ([4409, 1003, 1008, 1009].includes(event.code)) {
                stopped = true;
                setStatus(
                    event.code === 4409
                        ? "다른 창에서 접속했습니다."
                        : "연결이 종료됐습니다. 새로고침해 주세요.",
                );
                return;
            }
            if (event.code === 4401) {
                try {
                    const session = await ensureSession(signal);
                    if (signal.aborted || current !== socket) return;
                    if (!session) {
                        stopped = true;
                        void navigate("/login?expired=1", { replace: true });
                        return;
                    }
                } catch {
                    if (signal.aborted || current !== socket) return;
                }
            }
            setStatus("재연결 중…");
            retryTimer = setTimeout(connect, Math.min(10000, 500 * 2 ** attempts++));
        };
    }

    heartbeat = setInterval(() => {
        if (socket?.readyState === WebSocket.CONNECTING && performance.now() - lastReply > 8000)
            socket.close();
        if (socket?.readyState === WebSocket.OPEN) {
            if (performance.now() - lastReply > 8000) socket.close();
            else sendMove();
        }
    }, 100);

    signal.addEventListener(
        "abort",
        () => {
            stopped = true;
            clearTimeout(retryTimer);
            clearInterval(heartbeat);
            clearWaiters();
            socket?.close(1000);
            others.clear();
        },
        { once: true },
    );

    return {
        others,
        connect,
        get message() {
            return status.dataset.networkStatus || "연결 중…";
        },
        get connected() {
            return !!connectionId;
        },
        request(type, fields = {}) {
            if (signal.aborted) return Promise.reject(signal.reason);
            if (!connectionId || socket?.readyState !== WebSocket.OPEN)
                return Promise.reject(connectionError("낚시터에 연결한 뒤 결과를 확인해 주세요."));
            if (requests.size >= 32)
                return Promise.reject(connectionError("처리 중인 요청이 많습니다. 잠시 후 확인해 주세요."));
            const requestId = crypto.randomUUID();
            return new Promise((resolve, reject) => {
                const finish = (callback, value) => {
                    clearTimeout(timer);
                    requests.delete(requestId);
                    callback(value);
                };
                const timer = setTimeout(() => finish(reject,
                    connectionError("응답 확인이 지연되고 있습니다. 같은 요청의 결과를 다시 확인해 주세요.")), requestTimeout);
                requests.set(requestId, {
                    resolve: (value) => finish(resolve, value),
                    reject: (error) => finish(reject, error),
                });
                try { socket.send(JSON.stringify({ ...fields, type, request_id: requestId })); }
                catch { finish(reject, connectionError("요청 전송을 확인하지 못했습니다.")); }
            });
        },
        async synchronize() {
            const seq = sendMove();
            if (seq === null) throw new Error("낚시터에 연결한 뒤 다시 시도해 주세요.");
            return new Promise((resolve, reject) => {
                const timer = setTimeout(() => {
                    waiting.delete(waiter);
                    reject(new Error("위치 확인이 지연되고 있습니다."));
                }, 2500);
                const waiter = {
                    seq,
                    resolve: (value) => {
                        clearTimeout(timer);
                        resolve(value);
                    },
                    reject: (error) => {
                        clearTimeout(timer);
                        reject(error);
                    },
                };
                waiting.add(waiter);
            });
        },
    };
}
