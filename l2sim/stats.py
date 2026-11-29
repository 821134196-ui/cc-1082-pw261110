"""模拟器的统计记账：帧级记录、计数表、事件日志、MAC 表快照。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


# ---------------------------------------------------------------------------
# 帧结局分类（应用帧视角）
# ---------------------------------------------------------------------------
DELIVERED = "delivered"          # 至少一个副本到达目的主机
DROPPED = "dropped"              # 所有副本均被设备丢弃
PENDING = "pending"              # 仿真结束时仍在链路/缓冲中等待收敛

# 丢弃原因细分
DROP_NO_ROUTE = "no_route"            # 无任何可用转发端口（目的未知且无可泛洪口）
DROP_HOLD_TIMEOUT = "hold_timeout"    # 等收敛超时
DOWN_INGRESS = "down_ingress"         # 帧到达时入口链路已断（在途帧）
DROP_LOOP_GUARD = "loop_guard"        # 超过最大跳数护栏
DROP_HOST_GONE = "host_gone"          # 到达原主机端口但主机已迁走
DROP_PORT_DOWN = "port_down"          # 出口故障且未进入缓冲等细分场景
DUP_DELIVERY = "duplicate"            # 同一应用帧的重复副本到达

OUTCOME_LABELS = {
    DELIVERED: "到达",
    DROPPED: "丢弃",
    PENDING: "等待收敛",
}


@dataclass
class FrameRecord:
    """单个应用帧的完整生命周期记账。"""

    frame_id: int
    flow: str
    src_mac: str
    dst_mac: str
    born_at: float
    #: 每个副本的最后状态：delivered / dropped / pending
    copies: dict[int, str] = field(default_factory=dict)
    #: 副本 -> 丢弃原因
    drop_reasons: dict[int, str] = field(default_factory=dict)
    #: 副本 -> 首次到达时刻
    delivered_at: dict[int, float] = field(default_factory=dict)
    #: 副本 -> 交付方式（unicast / flooded-unknown）
    delivery_how: dict[int, str] = field(default_factory=dict)
    #: 副本 -> 最终结束时刻
    finished_at: dict[int, float] = field(default_factory=dict)
    #: 该帧累计被缓冲等待的时长（所有副本求和）
    wait_seconds: float = 0.0
    #: 该帧生命周期内观察到的最大跳数
    max_hops: int = 0

    @property
    def outcome(self) -> str:
        if self.delivered_at:
            return DELIVERED
        if all(s == DROPPED for s in self.copies.values()):
            return DROPPED
        return PENDING

    @property
    def arrival_count(self) -> int:
        """目的主机实际收到的副本数。"""
        return len(self.delivered_at)

    @property
    def primary_drop_reason(self) -> Optional[str]:
        if not self.drop_reasons:
            return None
            # 出现频率最高的原因
        reasons = list(self.drop_reasons.values())
        return max(set(reasons), key=reasons.count)


class Stats:
    """集中式统计器（引擎与设备都往这里记账）。"""

    def __init__(self) -> None:
        self.records: dict[int, FrameRecord] = {}
        #: 事件日志：(时刻, 类别, 设备, 消息)
        self.events: list[tuple[float, str, str, str]] = []
        #: MAC 表快照：(时刻, 设备, {mac: (端口, 学习时刻)})
        self.mac_snapshots: list[tuple[float, str, dict[str, tuple[str, float]]]] = []
        #: 全局丢弃原因计数（按副本）
        self.drop_counter: dict[str, int] = {}
        #: 全局到达计数（按副本）
        self.delivered_copies = 0
        #: 重复到达计数（首递之后的额外副本）
        self.duplicate_arrivals = 0
        #: 进入暂存缓冲的次数
        self.hold_enqueues = 0

    # -- 帧记录 ----------------------------------------------------------
    def record(self, frame) -> FrameRecord:
        rec = self.records.get(frame.frame_id)
        if rec is None:
            rec = FrameRecord(
                frame_id=frame.frame_id,
                flow=frame.flow,
                src_mac=frame.src_mac,
                dst_mac=frame.dst_mac,
                born_at=frame.born_at,
            )
            self.records[frame.frame_id] = rec
        rec.max_hops = max(rec.max_hops, frame.hops)
        return rec

    def mark_copy_state(self, frame, state: str) -> None:
        rec = self.record(frame)
        rec.copies[frame.copy_id] = state

    def mark_delivered(self, frame, at: float, how: str) -> None:
        rec = self.record(frame)
        if frame.copy_id in rec.delivered_at:
            self.duplicate_arrivals += 1
            self.events.append(
                (at, "delivery", "", f"{frame.tag} 重复到达目的主机({how})")
            )
            return
        rec.delivered_at[frame.copy_id] = at
        rec.delivery_how[frame.copy_id] = how
        rec.copies[frame.copy_id] = DELIVERED
        rec.finished_at[frame.copy_id] = at
        self.delivered_copies += 1

    def mark_dropped(self, frame, at: float, reason: str, device: str = "") -> None:
        rec = self.record(frame)
        rec.drop_reasons[frame.copy_id] = reason
        rec.copies[frame.copy_id] = DROPPED
        rec.finished_at[frame.copy_id] = at
        self.drop_counter[reason] = self.drop_counter.get(reason, 0) + 1
        self.events.append(
            (at, "drop", device, f"{frame.tag} 丢弃：{reason}")
        )

    def add_wait(self, frame, seconds: float) -> None:
        self.record(frame).wait_seconds += seconds

    # -- 日志与快照 -------------------------------------------------------
    def log(self, at: float, category: str, device: str, msg: str) -> None:
        self.events.append((round(at, 6), category, device, msg))

    def snapshot(self, at: float, bridge_name: str, table: dict) -> None:
        snap = {
            mac: (entry.port_name, entry.learned_at) for mac, entry in table.items()
        }
        self.mac_snapshots.append((round(at, 6), bridge_name, snap))

    # -- 查询 ------------------------------------------------------------
    def records_by_flow(self) -> dict[str, list[FrameRecord]]:
        out: dict[str, list[FrameRecord]] = {}
        for rec in self.records.values():
            out.setdefault(rec.flow, []).append(rec)
        for recs in out.values():
            recs.sort(key=lambda r: r.frame_id)
        return out
