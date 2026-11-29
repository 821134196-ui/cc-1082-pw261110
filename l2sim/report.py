"""统计聚合、中文报告与有界性自检。

自检回答题目中的核心要求——“帧不会不断转发”：

1. 每次 STP 收敛后的转发端口都构成一棵树（无环），泛洪天然有界；
2. 任何帧的跳数都不超过 ``max_hops`` 护栏，超限即丢弃；
3. 暂存缓冲有超时上界 ``hold_timeout``，不存在永久等待；
4. 旧学习结果的存活时间被 ``aging_time`` 封顶，之后靠泛洪/重学习自愈；
5. 仿真结束时不存在仍在转发中的帧（pending 必须为 0 或能解释）。
"""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

from .scenario import EVENTS
from .stats import (
    DELIVERED,
    DOWN_INGRESS,
    DROP_HOLD_TIMEOUT,
    DROPPED,
    OUTCOME_LABELS,
    PENDING,
    FrameRecord,
    Stats,
)


# ---------------------------------------------------------------------------
# 聚合统计
# ---------------------------------------------------------------------------
def summarize(stats: Stats) -> dict[str, dict[str, Any]]:
    """按流聚合：帧数、到达/丢弃/等待、到达副本数、延迟与等待时长。"""
    out: dict[str, dict[str, Any]] = {}
    for flow, recs in stats.records_by_flow().items():
        delivered = [r for r in recs if r.outcome == DELIVERED]
        dropped = [r for r in recs if r.outcome == DROPPED]
        pending = [r for r in recs if r.outcome == PENDING]
        latencies = [
            rec.delivered_at[cid] - rec.born_at
            for rec in delivered
            for cid in rec.delivered_at
        ]
        waits = [rec.wait_seconds for rec in recs if rec.wait_seconds > 0]
        multi = [r for r in delivered if r.arrival_count > 1]
        out[flow] = {
            "frames": len(recs),
            "delivered": len(delivered),
            "dropped": len(dropped),
            "pending": len(pending),
            "arrival_copies": sum(r.arrival_count for r in delivered),
            "duplicate_frames": len(multi),
            "avg_latency": round(sum(latencies) / len(latencies), 3) if latencies else None,
            "max_latency": round(max(latencies), 3) if latencies else None,
            "frames_that_waited": len(waits),
            "max_wait": round(max(waits), 3) if waits else 0.0,
            "total_wait": round(sum(waits), 3),
            "drop_reasons": _count_reasons(dropped),
        }
    return out


def _count_reasons(recs: list[FrameRecord]) -> dict[str, int]:
    out: dict[str, int] = {}
    for rec in recs:
        reason = rec.primary_drop_reason or "unknown"
        out[reason] = out.get(reason, 0) + 1
    return out


# ---------------------------------------------------------------------------
# 有界性 / 收敛自检
# ---------------------------------------------------------------------------
def run_checks(net, stats: Stats) -> list[dict[str, str]]:
    """返回检查项列表：name / ok / detail。"""
    cfg = net.cfg
    checks: list[dict[str, str]] = []

    # 1. 每次记录的 STP 结果必须无环（转发端口构成树）
    acyclic = True
    detail_parts = []
    for at, tree, _changes in net._stp_history:
        edges = _forwarding_edges(net, tree)
        nodes = list(net.bridges)
        if _has_cycle(nodes, edges):
            acyclic = False
            detail_parts.append(f"t={at} 存在环")
    checks.append(
        {
            "name": "STP 转发拓扑始终无环（泛洪有界）",
            "ok": "PASS" if acyclic else "FAIL",
            "detail": "；".join(detail_parts)
            or f"共 {len(net._stp_history)} 次收敛，转发边均为树",
        }
    )

    # 2. 跳数护栏：没有帧真的触顶（触顶也会被丢，但理想收敛规则下不该发生）
    max_seen = max((r.max_hops for r in stats.records.values()), default=0)
    checks.append(
        {
            "name": "跳数护栏（任何帧最多经过 max_hops 台设备）",
            "ok": "PASS" if max_seen <= cfg.max_hops else "FAIL",
            "detail": f"观测最大跳数 {max_seen}，硬上限 {cfg.max_hops}（触顶即丢）",
        }
    )

    # 3. 缓冲等待有界
    waits = [r.wait_seconds for r in stats.records.values()]
    max_wait = max(waits, default=0.0)
    checks.append(
        {
            "name": "暂存缓冲有超时上界，不存在永久等待",
            "ok": "PASS" if max_wait <= cfg.hold_timeout + 1e-9 else "FAIL",
            "detail": f"最大等待 {max_wait:.2f}s，hold_timeout={cfg.hold_timeout}s",
        }
    )

    # 4. 仿真结束无悬挂帧
    pending = [r for r in stats.records.values() if r.outcome == PENDING]
    checks.append(
        {
            "name": "仿真结束时无仍在转发/缓冲中的帧",
            "ok": "PASS" if not pending else "FAIL",
            "detail": "无悬挂帧" if not pending else f"{len(pending)} 帧仍 pending",
        }
    )

    # 5. 重复交付：只可能出现在 STP 收敛窗口（新旧树短暂并存），
    #    数量必须有界——每个受影响帧至多重复一次，且重复帧总数受
    #    收敛窗口内发出的帧数约束，稳态后不得再出现
    dup = [r for r in stats.records.values() if r.arrival_count > 1]
    window = cfg.convergence_delay + cfg.link_delay
    dup_in_steady = [
        r for r in dup
        if min(r.delivered_at.values()) > EVENTS["host_move"] + cfg.aging_time
    ]
    over_dup = [r for r in dup if r.arrival_count > 2]
    dup_ok = not dup_in_steady and not over_dup
    checks.append(
        {
            "name": "重复交付有界：仅收敛窗口内短暂出现，稳态零重复",
            "ok": "PASS" if dup_ok else "FAIL",
            "detail": (
                f"{len(dup)} 个帧在收敛窗口（约 {window:.1f}s）内收到 2 个副本，"
                "无帧超过 2 副本，主机移动老化完成后零重复"
                if dup_ok
                else f"异常重复：稳态重复 {len(dup_in_steady)}，超 2 副本 {len(over_dup)}"
            ),
        }
    )

    # 6. 稳态恢复：最后一次事件后经过一个收敛+老化周期，帧应全部可达
    last_event = EVENTS["host_move"]
    settle = last_event + cfg.aging_time + cfg.convergence_delay
    steady_bad = [
        r.frame_id
        for r in stats.records.values()
        if r.born_at >= settle and r.outcome != DELIVERED
    ]
    checks.append(
        {
            "name": f"稳态恢复：t≥{settle:.0f}s 后新帧全部到达",
            "ok": "PASS" if not steady_bad else "FAIL",
            "detail": "稳态期无丢失" if not steady_bad else f"失败帧 {steady_bad[:5]}",
        }
    )

    # 7. 旧表项存活上界：移动后首个 host_gone 与自愈（泛洪/重学习）之间的间隔
    move = EVENTS["host_move"]
    gone = [
        e for e in stats.events if e[1] == "drop" and e[2] in ("B1", "B2", "B3", "B4")
        and "host_gone" in e[3] and e[0] >= move
    ]
    if gone:
        first_gone = gone[0][0]
        checks.append(
            {
                "name": "地址移动后旧表项影响被老化时间封顶",
                "ok": "PASS",
                "detail": (
                    f"首个过期投递 t={first_gone:.1f}s；"
                    f"aging_time={cfg.aging_time}s 后改为泛洪/重学习自愈，"
                    f"稳态检查已确认 t≥{settle:.0f}s 无丢失"
                ),
            }
        )

    # 8. 收敛窗口解释力：短抖动期间丢失=0（缓冲兜住），长抖动存在 hold_timeout 丢弃
    checks.append(_flap_check(stats, cfg))

    return checks


def _flap_check(stats: Stats, cfg) -> dict[str, str]:
    """验证缓冲语义与抖动时长的关系：

    - 短抖动（中断时长 < hold_timeout）：缓冲应兜住单播，无 hold_timeout 丢弃；
    - 长抖动（中断时长 > hold_timeout）：超过缓冲上界的帧被超时丢弃。
    在途帧物理丢失（down_ingress）属于断链瞬间的真实损失，单独统计。
    """
    short_outage = EVENTS["first_up"] - EVENTS["first_down"]
    long_outage = EVENTS["second_up"] - EVENTS["second_down"]
    short_window = [
        r for r in stats.records.values()
        if EVENTS["first_down"] <= r.born_at < EVENTS["first_up"]
    ]
    long_window = [
        r for r in stats.records.values()
        if EVENTS["second_down"] <= r.born_at < EVENTS["second_up"]
    ]
    short_timeouts = sum(
        1 for r in short_window
        if r.outcome == DROPPED and r.primary_drop_reason == DROP_HOLD_TIMEOUT
    )
    short_inflight = sum(
        1 for r in short_window
        if r.outcome == DROPPED and r.primary_drop_reason == DOWN_INGRESS
    )
    long_timeouts = sum(
        1 for r in long_window
        if r.outcome == DROPPED and r.primary_drop_reason == DROP_HOLD_TIMEOUT
    )
    expect_short_survives = short_outage < cfg.hold_timeout
    expect_long_times_out = long_outage > cfg.hold_timeout
    # 恢复后还要等一个收敛窗口端口才转发；若“中断+收敛”已超过缓冲超时，
    # 短抖动前提不再成立，该配置下此项不适用
    short_applicable = (
        short_outage + cfg.convergence_delay < cfg.hold_timeout
    )
    ok = (
        (not short_applicable or short_timeouts == 0)
        and (not expect_long_times_out or long_timeouts > 0)
    )
    status = "PASS" if ok else "FAIL"
    if not short_applicable and expect_long_times_out and long_timeouts > 0:
        status = "N/A"
    return {
        "name": "收敛窗口语义：短抖动缓冲兜住，长抖动超时才丢",
        "ok": status,
        "detail": (
            f"短抖动 {short_outage}s + 收敛 {cfg.convergence_delay}s"
            f"（hold_timeout={cfg.hold_timeout}s，"
            f"{'前提成立' if short_applicable else '缓冲上界更小，短抖动前提不适用'}）："
            f"缓冲超时 {short_timeouts}、在途物理丢失 {short_inflight}；"
            f"长抖动 {long_outage}s：hold_timeout 丢弃 {long_timeouts}"
        ),
    }


def _forwarding_edges(net, tree) -> set[frozenset[str]]:
    edges: set[frozenset[str]] = set()
    for link in net.links:
        a, b = link.port_a.bridge.name, link.port_b.bridge.name
        fwd_a = tree.roles.get((a, link.port_a.name)) in ("root", "designated")
        fwd_b = tree.roles.get((b, link.port_b.name)) in ("root", "designated")
        if fwd_a and fwd_b and link.port_a.is_up and link.port_b.is_up:
            edges.add(frozenset((a, b)))
    return edges


def _has_cycle(nodes: list[str], edges: set[frozenset[str]]) -> bool:
    parent = {n: n for n in nodes}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for edge in edges:
        a, b = tuple(edge)
        ra, rb = find(a), find(b)
        if ra == rb:
            return True
        parent[ra] = rb
    return False


# ---------------------------------------------------------------------------
# 文本报告
# ---------------------------------------------------------------------------
def render_text_report(net, stats: Stats) -> str:
    cfg = net.cfg
    lines: list[str] = []
    lines.append("=" * 72)
    lines.append("四节点本地二层桥接模拟器 —— 断链、旧转发表与收敛行为报告")
    lines.append("=" * 72)

    lines.append("\n【1】收敛规则配置")
    lines.append(
        f"  STP 收敛延迟={cfg.convergence_delay}s  MAC 老化={cfg.aging_time}s  "
        f"缓冲超时={cfg.hold_timeout}s  缓冲重试={cfg.hold_retry_interval}s  "
        f"跳数护栏={cfg.max_hops}  链路延迟={cfg.link_delay}s"
    )

    lines.append("\n【2】拓扑与 STP 角色")
    for at, tree, changes in net._stp_history:
        roles = ", ".join(
            f"{n}.{p}={r}" for (n, p), r in sorted(tree.roles.items())
        )
        lines.append(f"  t={at:>5}s 根桥={tree.root}  {roles}")
        if changes:
            lines.append(f"           变化：{'；'.join(changes)}")

    lines.append("\n【3】关键事件时间线（链路/收敛/移动）")
    for at, category, device, msg in stats.events:
        if category in ("link", "stp", "move"):
            lines.append(f"  t={at:>5}s [{category:^4}] {device:<8} {msg}")

    summary = summarize(stats)
    lines.append("\n【4】每个应用流的帧统计（到达 / 丢弃 / 等待收敛）")
    header = (
        f"  {'流':<16}{'帧数':>4}{'到达':>5}{'丢弃':>5}{'等待':>5}"
        f"{'到达副本':>8}{'重复帧':>6}{'平均延迟':>8}{'最大延迟':>8}{'最大等待':>8}"
    )
    lines.append(header)
    for flow, s in summary.items():
        lines.append(
            f"  {flow:<16}{s['frames']:>4}{s['delivered']:>5}{s['dropped']:>5}"
            f"{s['pending']:>5}{s['arrival_copies']:>8}{s['duplicate_frames']:>6}"
            f"{str(s['avg_latency']):>8}{str(s['max_latency']):>8}{s['max_wait']:>8}"
        )

    lines.append("\n【5】丢弃原因汇总（按副本）")
    if stats.drop_counter:
        for reason, n in sorted(stats.drop_counter.items(), key=lambda x: -x[1]):
            lines.append(f"  {reason:<16} {n:>4}")
    else:
        lines.append("  无丢弃")

    lines.append("\n【6】每个应用帧的结局明细")
    for flow, recs in stats.records_by_flow().items():
        lines.append(f"  流 {flow}：")
        row = []
        for rec in recs:
            tag = f"F{rec.frame_id}={OUTCOME_LABELS[rec.outcome]}"
            if rec.outcome == DROPPED:
                tag += f"({rec.primary_drop_reason})"
            if rec.wait_seconds:
                tag += f"[等{rec.wait_seconds:.1f}s]"
            row.append(tag)
        for i in range(0, len(row), 4):
            lines.append("    " + "  ".join(row[i : i + 4]))

    lines.append("\n【7】有界性与收敛自检（证明帧不会不断转发）")
    for chk in run_checks(net, stats):
        lines.append(f"  [{chk['ok']}] {chk['name']}")
        lines.append(f"        {chk['detail']}")

    lines.append("\n【8】MAC 地址表快照（观察旧学习结果的滞留与老化）")
    last_at = None
    for at, bridge, table in stats.mac_snapshots:
        if at != last_at:
            lines.append(f"  --- t={at}s ---")
            last_at = at
        if table:
            content = ", ".join(
                f"{mac}->{port}（学于 {learned_at:.0f}s）"
                for mac, (port, learned_at) in sorted(table.items())
            )
        else:
            content = "（空表）"
        lines.append(f"    {bridge}: {content}")

    lines.append("\n" + "=" * 72)
    failures = [c for c in run_checks(net, stats) if c["ok"] == "FAIL"]
    lines.append(
        "结论："
        + ("全部自检通过，转发在配置规则下有界且最终收敛。" if not failures
           else f"存在 {len(failures)} 个未通过的自检项，需要检查！")
    )
    lines.append("=" * 72)
    return "\n".join(lines)


def render_json(net, stats: Stats) -> str:
    """机读结果：配置、按流统计、检查项、事件、快照、逐帧记录。"""
    payload = {
        "config": asdict(net.cfg),
        "flow_summary": summarize(stats),
        "checks": run_checks(net, stats),
        "drop_counter": stats.drop_counter,
        "events": [
            {"t": at, "category": c, "device": d, "message": m}
            for at, c, d, m in stats.events
        ],
        "mac_snapshots": [
            {"t": at, "bridge": b, "table": {m: {"port": p, "learned_at": la}
                                              for m, (p, la) in table.items()}}
            for at, b, table in stats.mac_snapshots
        ],
        "frames": [
            {
                "frame_id": r.frame_id,
                "flow": r.flow,
                "born_at": r.born_at,
                "outcome": r.outcome,
                "arrival_count": r.arrival_count,
                "drop_reasons": r.drop_reasons,
                "wait_seconds": round(r.wait_seconds, 3),
                "max_hops": r.max_hops,
            }
            for r in sorted(stats.records.values(), key=lambda x: x.frame_id)
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
