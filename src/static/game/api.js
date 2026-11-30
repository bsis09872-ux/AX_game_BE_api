// 게임 명령은 현재 WebSocket 연결로만 보낸다. 영구 지급 완료는 별도 상태 패킷이다.
export function createFishingApi(signal, network) {
    async function request(type, fields) {
        signal.throwIfAborted();
        const result = await network.request(type, fields);
        signal.throwIfAborted();
        return result;
    }

    return {
        async beginCast(id) {
            const start = performance.now();
            const data = await request("cast.begin", { cast_id: id });
            const halfRoundTrip = (performance.now() - start) / 2;
            return {
                ...data,
                biteDeadline:
                    performance.now() + Date.parse(data.bite_at) -
                    Date.parse(data.server_time) - halfRoundTrip,
            };
        },
        cancelCast: (id) => request("cast.cancel", { cast_id: id }),
        catchItem: (id) => request("cast.catch", { cast_id: id }),
        getCommand: (id) => request("command.get", { command_id: id }),
        acknowledge: (id) => request("command.ack", { command_id: id }),
    };
}
