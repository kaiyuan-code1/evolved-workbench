"use strict";

const ACTIVITY_KINDS = new Set(["started", "completed", "interacted"]);
const TURN_STATES = new Set(["inProgress", "pending", "completed", "failed", "interrupted", "cancelled", "unknown"]);
const OPERATION_KINDS = new Set(["commandExecution", "mcpToolCall"]);

function identifier(value, limit = 128) {
    return typeof value === "string" && value.length > 0 && value.length <= limit && !/[\u0000-\u001f]/u.test(value);
}

function seconds(value) {
    return Number.isSafeInteger(value) && value >= 0 ? value : null;
}

function bytes(value) {
    let size = 0;
    for (const char of JSON.stringify(value)) {
        const code = char.codePointAt(0);
        size += code < 128 ? 1 : code < 2048 ? 2 : code < 65536 ? 3 : 4;
    }
    return size;
}

function turnRecord(source, parentThread, allowed, requestedOperations) {
    const startedAt = seconds(source.startedAt);
    const completedAt = seconds(source.completedAt);
    if (startedAt !== null && completedAt !== null && startedAt > completedAt) return { conflict: true };
    const activities = [], operations = [];
    let truncated = false;
    let excluded = false;
    const seen = new Map();
    for (const item of Array.isArray(source.items) ? source.items : []) {
        if (!item || !identifier(item.id)) continue;
        const operation = requestedOperations.has(item.id) && OPERATION_KINDS.has(item.type);
        const dispatch = item.type === "subAgentActivity" && ACTIVITY_KINDS.has(item.kind)
            && identifier(item.agentThreadId) && identifier(item.agentPath, 256);
        if (!operation && !dispatch) continue;
        const fact = operation ? { item_id: item.id, kind: item.type,
            status: TURN_STATES.has(item.status) ? item.status : "unknown",
            ...(item.type === "commandExecution" && Number.isSafeInteger(item.exitCode) ? { exit_code: item.exitCode } : {})
        } : { item_id: item.id, kind: item.kind, child_thread_id: item.agentThreadId, agent_path: item.agentPath };
        if (dispatch && fact.kind === "started" && fact.child_thread_id === parentThread) return { conflict: true };
        if (seen.has(item.id)) {
            if (JSON.stringify(seen.get(item.id)) !== JSON.stringify(fact)) return { conflict: true };
            continue;
        }
        seen.set(item.id, fact);
        if (dispatch && !allowed.has(fact.child_thread_id)) {
            excluded = true;
            continue;
        }
        if (activities.length + operations.length === 128) {
            truncated = true;
            break;
        }
        (operation ? operations : activities).push(fact);
    }
    return {
        turn: { turn_id: source.id, status: TURN_STATES.has(source.status) ? source.status : "unknown",
            started_at: startedAt, completed_at: completedAt, activities,
            ...(operations.length ? { operation_items: operations } : {}) },
        truncated, excluded
    };
}

function exactResponse(response, requested, host) {
    if (!response || response.isError) throw new Error("host_unavailable");
    let payload = response.structuredContent;
    if (!payload) {
        const block = response.content?.find(entry => entry.type === "text");
        if (typeof block?.text !== "string") throw new Error("host_unavailable");
        try { payload = JSON.parse(block.text); } catch { throw new Error("host_unavailable"); }
    }
    if (payload.schemaVersion !== 1 || payload.thread?.id !== requested || payload.thread?.hostId !== host || !Array.isArray(payload.turns)
        || payload.turns.length > 2 || typeof payload.page?.hasMore !== "boolean") throw new Error("host_mismatch");
    return payload;
}

async function readExact(readThread, identity, allowed, requestedOperations, host, binding) {
    const permitted = allowed.get(identity);
    let cursor;
    const seenCursors = new Set();
    const gaps = new Set();
    const turns = new Map();
    const rejected = new Set();
    let pages = 0;
    while (pages < 4) {
        let result;
        try {
            result = exactResponse(await readThread({ hostId: host, threadId: identity,
                includeOutputs: false, maxOutputCharsPerItem: 0, turnLimit: 2, ...(cursor ? { cursor } : {}) }), identity, host);
        } catch (error) {
            gaps.add(error?.message === "host_mismatch" ? "host_mismatch" : "host_unavailable");
            break;
        }
        pages += 1;
        const selected = [];
        for (const source of result.turns) {
            if (!source || !permitted.includes(source.id) || rejected.has(source.id)) continue;
            const items = new Set(requestedOperations.get(identity)?.get(source.id));
            const { turn, truncated, excluded, conflict } = turnRecord(source, identity, allowed, items);
            if (conflict) {
                gaps.add("host_mismatch");
                rejected.add(source.id);
                turns.delete(source.id);
                continue;
            }
            if (truncated) gaps.add("limit_reached");
            if (excluded) gaps.add("not_authorized");
            if ([...items].some(id => !turn.operation_items?.some(item => item.item_id === id))) {
                gaps.add("operation_causality_unavailable");
            }
            selected.push(turn);
        }
        if (bytes(selected) > 128 * 1024) {
            gaps.add("limit_reached");
            break;
        }
        for (const turn of selected) {
            if (rejected.has(turn.turn_id)) continue;
            const previous = turns.get(turn.turn_id);
            if (previous && JSON.stringify(previous) !== JSON.stringify(turn)) {
                gaps.add("host_mismatch");
                rejected.add(turn.turn_id);
                turns.delete(turn.turn_id);
                continue;
            }
            turns.set(turn.turn_id, turn);
        }
        if (turns.size === permitted.length || !result.page.hasMore) break;
        cursor = result.page.nextCursor;
        if (typeof cursor !== "string" || cursor.length < 1 || cursor.length > 4096 || seenCursors.has(cursor)) {
            gaps.add("host_mismatch");
            break;
        }
        seenCursors.add(cursor);
    }
    if (turns.size < permitted.length) {
        if (pages === 4) gaps.add("limit_reached");
        gaps.add("turn_unavailable");
    }
    return { op: "observe", binding, schema: 1, host_id: host, thread_id: identity,
        turns: [...turns.values()], coverage: { pages, gaps: [...gaps].sort(), requested_turn_ids: [...permitted] } };
}

async function captureHost(readThread, options) {
    const { hostId, binding, rootThreadId, turns, operationItems = {} } = options || {};
    if (typeof readThread !== "function" || !identifier(hostId) || !identifier(rootThreadId)
        || !Number.isSafeInteger(binding) || binding < 1 || !turns || typeof turns !== "object" || Array.isArray(turns)) {
        throw new TypeError("exact enrolled host, binding, root and turn allowlist required");
    }
    const allowed = new Map(Object.entries(turns));
    if (!allowed.has(rootThreadId) || allowed.size > 8 || [...allowed].some(([thread, list]) => !identifier(thread)
        || !Array.isArray(list) || list.length < 1 || list.length > 8 || list.some(id => !identifier(id))
        || new Set(list).size !== list.length)) throw new TypeError("invalid exact host turn allowlist");
    if (!operationItems || typeof operationItems !== "object" || Array.isArray(operationItems)) {
        throw new TypeError("operation item allowlist must identify exact observed turns");
    }
    const requestedOperations = new Map();
    for (const [thread, entries] of Object.entries(operationItems)) {
        if (!allowed.has(thread) || !entries || typeof entries !== "object" || Array.isArray(entries)) {
            throw new TypeError("operation item thread falls outside the host scope");
        }
        const requested = new Map(Object.entries(entries));
        if ([...requested].some(([turn, items]) => !allowed.get(thread).includes(turn) || !Array.isArray(items)
            || items.length > 128 || items.some(id => !identifier(id)) || new Set(items).size !== items.length)) {
            throw new TypeError("operation item falls outside the exact turn or exceeds its bound");
        }
        requestedOperations.set(thread, requested);
    }
    const waiting = [{ id: rootThreadId, depth: 0 }];
    const scheduled = new Set([rootThreadId]);
    const observations = [];
    for (const { id, depth } of waiting) {
        const packet = await readExact(readThread, id, allowed, requestedOperations, hostId, binding);
        observations.push(packet);
        if (depth === 2) continue;
        for (const turn of packet.turns) {
            for (const item of turn.activities) {
                if (item.kind !== "started" || scheduled.has(item.child_thread_id)) continue;
                scheduled.add(item.child_thread_id);
                waiting.push({ id: item.child_thread_id, depth: depth + 1 });
            }
        }
    }
    return observations;
}

if (typeof module !== "undefined") module.exports = { captureHost };
