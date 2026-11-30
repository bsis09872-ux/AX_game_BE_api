const footPosition = (player) => ({ x: player.x + 8, y: player.y + 13 });

export class Fishing {
    constructor({ player, world, api, network, signal, enabled, random = Math.random }) {
        Object.assign(this, { player, world, api, network, signal, enabled, random });
        this.state = "idle";
        this.clock = 0;
        this.since = 0;
        this.bobber = null;
        this.caught = null;
        this.cooldownUntil = 0;
        this.note = "";
        this.noteUntil = 0;
        this.unresolved = new Set();
        this.received = new Map();
        this.confirmed = new Set();
        this.shownItems = new Set();
        this.resultQueue = [];
        this.acknowledging = new Set();
        this.ackRetryTimers = new Map();
        this.nextAckAt = 0;
        this.generation = 0;
        this.requestInFlight = false;
        signal.addEventListener("abort", () => this.clearAckTimers(), { once: true });
    }

    get elapsed() {
        return this.clock - this.since;
    }
    get canMove() {
        return !["preparing", "caught"].includes(this.state);
    }
    get cooldownLeft() {
        return Math.max(0, Math.ceil((this.cooldownUntil - Date.now()) / 1000));
    }

    setState(state, message = "") {
        this.state = state;
        this.since = this.clock;
        this.message = message;
    }

    flash(message) {
        this.note = message;
        this.noteUntil = this.clock + 2500;
    }

    cancel() {
        // 결과가 불확실한 시도는 이동해도 보존하여 같은 ID로 조회한다.
        if (this.activeResult || ["uncertain", "reeling", "submitting", "pending"].includes(this.state)) return;
        this.cancelAttempt();
        this.bobber = null;
        this.setState("idle");
    }

    cancelAttempt() {
        if (this.castId && this.connectionId) {
            void this.api.cancelCast(this.castId, this.connectionId).catch(() => {});
        }
        this.castId = null;
    }

    disconnect() {
        if (this.activeResult || ["reeling", "submitting", "pending", "uncertain", "caught"].includes(this.state)) return;
        this.castId = null;
        this.bobber = null;
        this.setState("idle");
    }

    async cast() {
        if (this.unresolved.size || this.resultQueue.length || this.state === "caught") return;
        this.bobber = this.castTarget();
        if (!this.bobber) return;
        this.setState("preparing");
        const id = crypto.randomUUID();
        const generation = this.generation;
        try {
            this.connectionId = await this.network.synchronize();
            if (generation !== this.generation || this.state !== "preparing" || this.signal.aborted) return;
            this.castId = id;
            const attempt = await this.api.beginCast(id, this.connectionId);
            if (this.signal.aborted || generation !== this.generation) return;
            if (this.castId !== id || this.state !== "preparing") return;
            this.biteDeadline = attempt.biteDeadline;
            this.cooldownUntil = Date.now() + 10000;
            this.setState("casting");
        } catch (error) {
            if (this.signal.aborted || generation !== this.generation || this.state !== "preparing") return;
            this.cancelAttempt();
            this.bobber = null;
            this.cooldownUntil = Date.now() + (error.retryAfter || 0) * 1000;
            this.setState(
                "missed",
                error.uncertain
                    ? "투척을 확인하지 못했습니다. 잠시 후 다시 시도해 주세요."
                    : error.message,
            );
        }
    }

    again() {
        if (this.state !== "caught") return;
        this.activeResult = null;
        this.caught = null;
        this.castId = null;
        this.bobber = null;
        this.setState("rodOut");
        this.showNextResult();
        if (this.state === "rodOut" && this.unresolved.size) {
            this.castId = this.unresolved.values().next().value;
            this.setState("pending");
        }
    }

    act() {
        if (["uncertain", "submitting", "pending"].includes(this.state)) return void this.reel(true);
        if (!this.enabled)
            return this.flash(
                "낚시 보상이 비활성화되어 있습니다. 이동과 캐릭터 선택은 가능합니다.",
            );

        if (!this.network.connected) return this.flash("낚시터에 연결 중입니다.");

        switch (this.state) {
            case "idle":
                if (!this.world.nearLake(this.player)) return this.flash("호숫가로 이동해 주세요.");
                this.setState("rodOut");
                break;
            case "rodOut":
            case "missed":
                if (this.cooldownLeft) return;
                void this.cast();
                break;
            case "waiting":
                this.cancelAttempt();
                this.bobber = null;
                this.setState("missed", "너무 일찍 당겼어요. 다시 던져 보세요.");
                break;
            case "bite":
                this.reel();
                break;
        }
    }

    update(delta) {
        this.clock += delta;
        this.showNextResult();
        if (this.state === "casting" && this.elapsed >= 550) {
            this.setState("waiting");
        } else if (this.state === "waiting" && performance.now() >= this.biteDeadline) {
            this.setState("bite");
        } else if (this.state === "bite" && performance.now() > this.biteDeadline + 1000) {
            this.bobber = null;
            this.cancelAttempt();
            this.setState("missed", "놓쳤어요. 다시 던져 보세요.");
        }
    }

    async reel(checkOnly = this.state === "uncertain") {
        if (this.requestInFlight || !this.castId) return;
        const id = this.castId, generation = this.generation, userId = this.player.id;
        this.requestInFlight = true;
        this.unresolved.add(id);
        this.setState(checkOnly ? "uncertain" : "reeling");
        try {
            let command;
            if (checkOnly) {
                try { command = await this.api.getCommand(id); }
                catch (error) {
                    if (!["NOT_FOUND", "COMMAND_NOT_FOUND"].includes(error.code)) throw error;
                    command = await this.api.catchItem(id);
                }
            } else command = await this.api.catchItem(id);
            this.signal.throwIfAborted();
            if (generation !== this.generation || String(userId) !== String(this.player.id)) return;
            // 완료 패킷이 reply보다 먼저 도착해도 상태를 이전 단계로 돌리지 않는다.
            if (this.received.has(id) || this.confirmed.has(id)) return;
            if (["pending", "succeeded", "failed"].includes(command.status))
                this.handleCommand({ ...command, command_id: id, user_id: userId });
            else if (!["pending", "caught"].includes(this.state)) this.setState("submitting");
        } catch (error) {
            if (this.signal.aborted || generation !== this.generation || this.received.has(id)) return;
            this.bobber = null;
            this.cooldownUntil = Date.now() + (error.retryAfter || 0) * 1000;
            if (!error.uncertain) this.unresolved.delete(id);
            if (this.state === "caught") return;
            this.setState(
                error.uncertain ? "uncertain" : "missed",
                error.message || "결과를 확인하지 못했습니다. 인벤토리를 확인해 주세요.",
            );
        } finally {
            if (generation === this.generation) this.requestInFlight = false;
        }
    }

    handleCommand(command) {
        if (this.signal.aborted || String(command.user_id) !== String(this.player.id)) return;
        const id = command.command_id;
        if (!id || !["submitting", "pending", "succeeded", "failed"].includes(command.status)) return;
        if (this.confirmed.has(id)) { this.acknowledge(id); return; }
        if (this.received.has(id)) return;
        if (["submitting", "pending"].includes(command.status)) {
            this.unresolved.add(id);
            if (!["caught", "preparing", "casting", "waiting", "bite"].includes(this.state)) {
                this.castId = id;
                this.bobber = null;
                this.setState(command.status);
            }
            return;
        }
        const item = command.result;
        if (command.status === "succeeded" && (!item?.id || !item.definition)) return;
        this.unresolved.delete(id);
        this.received.set(id, command);
        if (item && this.shownItems.has(String(item.id))) {
            this.confirmed.add(id);
            this.acknowledge(id);
            return;
        }
        this.resultQueue.push(command);
        this.showNextResult();
    }

    showNextResult() {
        if (this.signal.aborted || this.activeResult || !this.resultQueue.length ||
            ["caught", "preparing", "casting", "waiting", "bite"].includes(this.state)) return;
        const command = this.resultQueue.shift();
        if (command.status === "succeeded" && this.shownItems.has(String(command.result.id))) {
            this.confirmed.add(command.command_id);
            this.acknowledge(command.command_id);
            this.showNextResult();
            return;
        }
        this.activeResult = command;
        this.castId = command.command_id;
        this.bobber = null;
        if (command.status === "succeeded") {
            const item = command.result;
            // 카탈로그 id가 인벤토리 인스턴스 id를 덮어쓰지 않게 한다.
            this.caught = { ...item.definition, id: item.id };
            this.setState("caught");
        } else {
            this.setState("missed", command.error?.message || "아이템 지급을 완료하지 못했습니다.");
        }
    }

    // Phaser 화면이 성공 창 또는 실패 안내를 실제 반영한 뒤 호출한다.
    confirmVisibleResult() {
        if (!this.activeResult || this.signal.aborted) return;
        const { command_id: id, status } = this.activeResult;
        if (status === "succeeded") this.shownItems.add(String(this.activeResult.result.id));
        this.confirmed.add(id);
        this.acknowledge(id);
        if (status === "failed") this.activeResult = null;
    }

    acknowledge(id, attempt = 0) {
        if (this.signal.aborted || this.acknowledging.has(id) || this.ackRetryTimers.has(id)) return;
        // 복구된 결과가 많아도 이동 패킷과 함께 소켓 전송 제한을 넘지 않는다.
        const now = performance.now(), sendAt = Math.max(now, this.nextAckAt);
        this.nextAckAt = sendAt + 200;
        if (sendAt > now) {
            this.ackRetryTimers.set(id, setTimeout(() => {
                this.ackRetryTimers.delete(id);
                this.sendAcknowledgement(id, attempt);
            }, sendAt - now));
        } else this.sendAcknowledgement(id, attempt);
    }

    sendAcknowledgement(id, attempt) {
        if (this.signal.aborted) return;
        const generation = this.generation;
        this.acknowledging.add(id);
        void this.api.acknowledge(id).catch(() => {
            // 같은 상태가 다시 전송되지 않아도 ACK 일시 실패를 복구한다.
            if (this.signal.aborted || generation !== this.generation || attempt >= 4) return;
            this.ackRetryTimers.set(id, setTimeout(() => {
                this.ackRetryTimers.delete(id);
                this.acknowledge(id, attempt + 1);
            }, 500 * 2 ** attempt));
        }).finally(() => {
            if (generation === this.generation) this.acknowledging.delete(id);
        });
    }

    clearAckTimers() {
        for (const timer of this.ackRetryTimers.values()) clearTimeout(timer);
        this.ackRetryTimers.clear();
    }

    resetIdentity() {
        this.generation++;
        this.clearAckTimers();
        this.nextAckAt = 0;
        this.requestInFlight = false;
        this.unresolved.clear();
        this.received.clear();
        this.confirmed.clear();
        this.shownItems.clear();
        this.resultQueue.length = 0;
        this.acknowledging.clear();
        this.activeResult = null;
        this.castId = null;
        this.caught = null;
        this.bobber = null;
        this.cooldownUntil = 0;
        this.noteUntil = 0;
        this.setState("idle");
    }

    castTarget() {
        const foot = footPosition(this.player);
        const pool = this.world.map.innerWater.map(([column, row]) => ({
            x: column * 16 + 8,
            y: row * 16 + 8,
        }));
        const ring = pool.filter((point) => {
            const distance = Math.hypot(point.x - foot.x, point.y - foot.y);
            return distance >= 24 && distance <= 64;
        });
        const ahead = ring.filter((point) =>
            this.player.dir === "up"
                ? point.y < foot.y - 4
                : this.player.dir === "down"
                  ? point.y > foot.y + 4
                  : (point.x - foot.x) * this.player.face > 4,
        );
        const candidates = ahead.length ? ahead : ring;
        const point = candidates.length
            ? candidates[Math.floor(this.random() * candidates.length)]
            : this.world.nearestWater(this.player);
        return point ? { x: Math.round(point.x - 8), y: Math.round(point.y - 9) } : null;
    }

    prompt() {
        if (this.clock < this.noteUntil) return this.note;
        if (!this.enabled && ["idle", "rodOut"].includes(this.state)) return "낚시 보상 비활성 / WASD, 방향키로 이동";
        if (this.cooldownLeft && ["rodOut", "missed"].includes(this.state))
            return `${this.cooldownLeft}초 뒤 다시 던질 수 있어요.`;

        return {
            idle: this.world.nearLake(this.player)
                ? "클릭 또는 스페이스: 낚싯대 꺼내기"
                : "WASD, 방향키로 호숫가까지 이동",
            rodOut: "클릭 또는 스페이스: 찌 던지기",
            preparing: "투척 준비 중…",
            uncertain: "응답을 확인하지 못했습니다. 클릭 또는 스페이스로 결과 확인",
            submitting: "지급 요청 접수 확인 중… 클릭 또는 스페이스로 결과 확인",
            pending: "아이템 지급 처리 중… 이동할 수 있습니다.",
            casting: "찌를 던지는 중…",
            waiting: "입질을 기다리세요. 느낌표가 뜨면 클릭!",
            bite: "지금 클릭!",
            reeling: "끌어올리는 중…",
            caught: "낚았다!",
            missed: this.message || "다시 던져 보세요.",
        }[this.state];
    }
}
