"""桥接设备：地址学习、转发/泛洪、STP 阻塞、出口缓冲、表项老化。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .frame import BROADCAST_MAC, Frame, Host
from .stats import (
    DROP_HOLD_TIMEOUT,
    DROP_HOST_GONE,
    DROP_LOOP_GUARD,
    DROP_NO_ROUTE,
    PENDING,
)


@dataclass
class Port:
    """设备端口。

    kind 为 ``network`` 时接桥间链路，为 ``host`` 时接终端主机。
    网络端口能否真正转发取决于链路状态 **与** STP 角色两者。
    """

    name: str
    kind: str
    bridge: "Bridge"
    is_up: bool = True
    #: STP 角色：root / designated / blocking / ""（主机口或未计算）
    stp_role: str = ""
    stp_forwarding: bool = True
    #: 主机口上挂的终端（主机迁走后为 None）
    host: Optional[Host] = None

    @property
    def effective_forwarding(self) -> bool:
        """数据平面是否允许从该口收发。"""
        if not self.is_up:
            return False
        if self.kind == "host":
            return True
        return self.stp_forwarding


@dataclass
class MacEntry:
    """MAC 地址表项（学习结果）。"""

    mac: str
    port_name: str
    learned_at: float
    last_seen: float  # 最近一次被源帧刷新的时刻，老化以此为准
    #: 已被移动判定否定的旧端口集合：这些端口再来同源 MAC 视为陈旧帧，
    #: 拒绝翻回，直到表项老化删除后才能重新学习
    rejected_ports: set[str] = field(default_factory=set)

@dataclass
class HoldEntry:
    """出口暂存项：出口还不能转发时先缓冲，等收敛或超时。"""

    frame: Frame
    port_name: str
    enqueued_at: float
    #: 已累计的等待时长（帧可能经历多次“暂存->送出->再暂存”）
    accumulated: float = 0.0


class Bridge:
    """一台透明桥（交换机）。"""

    def __init__(self, name: str):
        self.name = name
        self.ports: dict[str, Port] = {}
        self.mac_table: dict[str, MacEntry] = {}
        self.hold: list[HoldEntry] = []
        #: 跨老化保留的移动历史：mac -> 被否定端口集合。
        #: 主机迁移后旧路径仍可能持续送来同源帧，老化删除表项后若不加
        #: 记忆，陈旧方向会被“重新学习”，形成永久黑洞
        self.move_history: dict[str, set[str]] = {}
        #: 由 Network 注入：提供引擎发送、统计与配置
        self.net = None

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"Bridge({self.name})"

    def add_network_port(self, name: str) -> Port:
        port = Port(name=name, kind="network", bridge=self, stp_forwarding=False)
        self.ports[name] = port
        return port

    def add_host_port(self, name: str, host: Host) -> Port:
        port = Port(name=name, kind="host", bridge=self, host=host)
        self.ports[name] = port
        return port

    # ------------------------------------------------------------------
    # 地址学习
    # ------------------------------------------------------------------
    def learn(self, mac: str, port_name: str, at: float) -> None:
        if mac == BROADCAST_MAC:
            return
        in_port = self.ports[port_name]
        old = self.mac_table.get(mac)
        if old is None:
            # 移动历史检查：该端口曾因地址移动被否定，旧路径的持续流量
            # 不能在表项老化后重新建立陈旧表项
            if port_name in self.move_history.get(mac, set()):
                self.net.stats.log(
                    at,
                    "learn",
                    self.name,
                    f"拒绝在被否定端口 {port_name} 重新学习 {mac}（移动历史）",
                )
                return
            self.mac_table[mac] = MacEntry(
                mac, port_name, at, at,
                rejected_ports=set(self.move_history.get(mac, set())),
            )
            self.net.stats.log(
                at, "learn", self.name, f"学习 {mac} -> {port_name}"
            )
            return
        old_port = self.ports[old.port_name]
        # 指向失活主机端口的表项（主机已迁走）不再被任何源帧刷新，
        # 也不允许抢占改写，只能在一个老化周期内被删除
        if old_port.kind == "host" and old_port.host is None:
            return
        if old.port_name != port_name:
            # 主机端口表项只允许该主机自己的帧刷新：网络口收到同源 MAC
            # 时不抢占（主机已迁走的情形），也不刷新时间戳
            if old_port.kind == "host" and in_port.kind == "network":
                return
            # 移动抑制：该端口曾因地址移动被否定，旧路径上持续到达的
            # 同源帧视为陈旧帧，拒绝翻回，直到表项老化后重新学习。
            # 同一 MAC 不可能同时在两个端口持续发帧——旧方向的“移动
            # 信号”只可能来自尚未收敛的陈旧路径
            if port_name in old.rejected_ports:
                self.net.stats.log(
                    at,
                    "learn",
                    self.name,
                    f"抑制 {mac} 翻回旧端口 {port_name}（已被移动判定否定，"
                    "等待老化）",
                )
                return
            # 跨端口收到同源 MAC = 地址移动的权威信号，必须重学习。
            # 旧表项不再被刷新时间戳，新方向立即生效；这是“局部已更新、
            # 旧学习结果待纠正”在数据面的真实体现
            self.net.stats.log(
                at,
                "learn",
                self.name,
                f"重学习 {mac}: {old.port_name} -> {port_name}"
                f"（旧表项已存活 {at - old.last_seen:.1f}s）",
            )
            old.rejected_ports.add(old.port_name)
            # 同步移动历史，保证老化后陈旧方向仍被拒绝
            self.move_history.setdefault(mac, set()).add(old.port_name)
            old.port_name = port_name
            old.learned_at = at
            old.last_seen = at
            return
        # 仅当帧从表项所在端口进入时才刷新老化时间戳，
        # 避免绕回的泛洪副本给陈旧方向“续命”
        old.last_seen = at

    def age_table(self, now: float, aging_time: float) -> list[str]:
        """删除超过老化时间未刷新的表项，返回被老化的 MAC 列表。

        主机端口上的表项同样参与老化——主机迁走后不再有源帧刷新，
        旧学习结果必须能在一个老化周期内被清除，否则会永久黑洞。
        """
        expired = [
            mac
            for mac, e in self.mac_table.items()
            if now - e.last_seen >= aging_time
        ]
        for mac in expired:
            e = self.mac_table.pop(mac)
            # 把移动判定沉淀到跨老化历史，防止陈旧方向被重新学习
            if e.rejected_ports:
                self.move_history[mac] = set(e.rejected_ports)
            self.net.stats.log(
                now,
                "age",
                self.name,
                f"老化删除 {mac}（{e.port_name}，{now - e.last_seen:.1f}s 未刷新）",
            )
        return expired

    # ------------------------------------------------------------------
    # 入口处理
    # ------------------------------------------------------------------
    def ingress(self, frame: Frame, in_port: Port, at: float) -> None:
        """帧从某端口进入本设备后的完整处理。"""
        cfg = self.net.cfg
        frame.path.append(f"{self.name}.{in_port.name}")

        # 硬性环路护栏：跳数超限即丢弃，保证任何帧都不可能无限转发
        if frame.hops >= cfg.max_hops:
            self.net.stats.mark_dropped(frame, at, DROP_LOOP_GUARD, self.name)
            return
        frame.hops += 1

        # 源地址学习（主机口与网络口同样学习）
        self.learn(frame.src_mac, in_port.name, at)

        # 目的地址决策
        if frame.dst_mac == BROADCAST_MAC:
            self._flood(frame, in_port, at, how="broadcast")
            return

        entry = self.mac_table.get(frame.dst_mac)
        if entry is None:
            self.net.stats.log(
                at,
                "fwd",
                self.name,
                f"{frame.tag} 目的 {frame.dst_mac} 未知，按未知单播泛洪",
            )
            self._flood(frame, in_port, at, how="flooded-unknown")
            return

        egress = self.ports.get(entry.port_name)
        if egress is in_port:
            # 标准桥的发夹过滤：从学到目的的端口又收到该目的的帧，静默丢弃
            self.net.stats.mark_dropped(
                frame, at, "hairpin_filter", self.name
            )
            return
        if egress.kind == "network" and egress.is_up and not egress.stp_forwarding:
            # 出口链路正常但被 STP 阻塞：旧表项指向的方向已不在树上，
            # 不能缓冲（该口稳态下不会开），退回泛洪在实际转发口上找路
            self.net.stats.log(
                at,
                "fwd",
                self.name,
                f"{frame.tag} 表项出口 {egress.name} 被 STP 阻塞，退回泛洪",
            )
            self._flood(frame, in_port, at, how="flooded-blocked")
            return
        self._forward(frame, egress, at, how="unicast")

    # ------------------------------------------------------------------
    # 转发 / 泛洪 / 缓冲
    # ------------------------------------------------------------------
    def _forward(self, frame: Frame, egress: Port, at: float, how: str) -> None:
        if egress.kind == "host":
            self._deliver_to_host(frame, egress, at, how)
            return
        if egress.effective_forwarding:
            self.net.engine.transmit(frame, egress, at)
            return
        # 出口链路 down 或 STP 仍阻塞：缓冲等收敛（有界）
        self.net.stats.hold_enqueues += 1
        self.hold.append(
            HoldEntry(frame, egress.name, at, frame.hold_accumulated)
        )
        self.net.stats.mark_copy_state(frame, PENDING)
        self.net.stats.log(
            at,
            "hold",
            self.name,
            f"{frame.tag} 暂存于 {egress.name}（"
            f"{'链路断开' if not egress.is_up else 'STP阻塞'}，等待收敛）",
        )

    def _deliver_to_host(
        self, frame: Frame, port: Port, at: float, how: str
    ) -> None:
        host = port.host
        if host is None or not host.accept(frame, at, how):
            # 主机已迁走：旧主机端口上的过期投递
            self.net.stats.mark_dropped(frame, at, DROP_HOST_GONE, self.name)
            return
        self.net.stats.mark_delivered(frame, at, how)
        self.net.stats.log(
            at, "delivery", self.name, f"{frame.tag} 交付主机 {host.name}（{how}）"
        )

    def _flood(
        self, frame: Frame, in_port: Optional[Port], at: float, how: str
    ) -> None:
        candidates = [
            p
            for p in self.ports.values()
            if p is not in_port
            and p.effective_forwarding
            # 主机已迁走的失活主机口不参与泛洪，否则帧会被送到空端口
            and not (p.kind == "host" and p.host is None)
        ]
        if not candidates:
            self.net.stats.mark_dropped(frame, at, DROP_NO_ROUTE, self.name)
            return
        first = True
        for port in candidates:
            out = frame if first else frame.spawn_copy(self.net.engine.next_copy_id())
            first = False
            self.net.stats.mark_copy_state(out, PENDING)
            self._forward(out, port, at, how=how)

    # ------------------------------------------------------------------
    # 暂存队列：重试、超时、端口恢复时即时冲刷
    # ------------------------------------------------------------------
    def release_port(self, port_name: str, at: float) -> None:
        """端口进入转发态时立即冲刷该口上的暂存帧。"""
        remaining: list[HoldEntry] = []
        flushed = 0
        for item in self.hold:
            if item.port_name != port_name:
                remaining.append(item)
                continue
            port = self.ports[port_name]
            waited = item.accumulated + (at - item.enqueued_at)
            if waited >= self.net.cfg.hold_timeout:
                # 累计等待已超限：不再冲刷，交给 hold_tick 统一超时丢弃
                remaining.append(item)
                continue
            if port.effective_forwarding and self._still_live(item.frame):
                item.frame.hold_accumulated = waited
                self.net.stats.log(
                    at,
                    "hold",
                    self.name,
                    f"{item.frame.tag} 端口恢复，缓冲 {waited:.1f}s 后送出",
                )
                self.net.stats.add_wait(item.frame, at - item.enqueued_at)
                self.net.engine.transmit(item.frame, port, at)
                flushed += 1
            else:
                remaining.append(item)
        self.hold = remaining
        if flushed:
            self.net.stats.log(
                at, "stp", self.name, f"{port_name} 冲刷暂存帧 {flushed} 个"
            )

    def hold_tick(self, at: float) -> None:
        """周期性重试：超时丢弃，恢复则送出，否则继续等。

        总等待时长 = 历次缓冲段之和；重试送出后若再次被暂存，
        已等待时长通过 ``HoldEntry.accumulated`` 保留。
        """
        cfg = self.net.cfg
        remaining: list[HoldEntry] = []
        for item in self.hold:
            frame = item.frame
            if not self._still_live(frame):
                continue  # 已终结（理论上单播不会）
            waited = item.accumulated + (at - item.enqueued_at)
            if waited >= cfg.hold_timeout:
                self.net.stats.add_wait(
                    frame, cfg.hold_timeout - item.accumulated
                )
                self.net.stats.mark_dropped(
                    frame, at, DROP_HOLD_TIMEOUT, self.name
                )
                continue
            port = self.ports[item.port_name]
            if port.effective_forwarding:
                self.net.stats.add_wait(frame, at - item.enqueued_at)
                self.net.stats.log(
                    at,
                    "hold",
                    self.name,
                    f"{frame.tag} 重试成功，缓冲 {waited:.1f}s 后送出",
                )
                # 保留累计值：若下游再次暂存，总等待不超 hold_timeout
                frame.hold_accumulated = waited
                self.net.engine.transmit(frame, port, at)
            else:
                remaining.append(item)
        self.hold = remaining

    def _still_live(self, frame: Frame) -> bool:
        """该副本是否仍未终结（未交付、未丢弃）。"""
        rec = self.net.stats.records.get(frame.frame_id)
        if rec is None:
            return True
        return rec.copies.get(frame.copy_id, PENDING) == PENDING

    # ------------------------------------------------------------------
    # 仿真结束时仍未终结的暂存帧
    # ------------------------------------------------------------------
    def flush_pending_on_stop(self, at: float) -> None:
        for item in self.hold:
            self.net.stats.mark_copy_state(item.frame, PENDING)
