"""离散事件引擎与桥间链路。"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from typing import Callable

from .bridge import Port
from .frame import Frame
from .stats import DOWN_INGRESS, PENDING


@dataclass
class Link:
    """一条桥间链路（两端口 + 代价 + 传播延迟）。"""

    name: str
    port_a: Port
    port_b: Port
    cost: int = 1
    delay: float = 0.2

    def other(self, port: Port) -> Port:
        if port is self.port_a:
            return self.port_b
        if port is self.port_b:
            return self.port_a
        raise ValueError(f"端口 {port} 不属于链路 {self.name}")


class Engine:
    """最小离散事件调度器：时间堆 + 单调事件序号。"""

    def __init__(self, net):
        self.net = net
        self._heap: list[tuple[float, int, Callable]] = []
        self._seq = 0
        self.now = 0.0
        self._copy_seq = 0
        self.stop_time: float | None = None

    def next_copy_id(self) -> int:
        self._copy_seq += 1
        return self._copy_seq

    def schedule(self, at: float, fn: Callable) -> None:
        heapq.heappush(self._heap, (max(at, self.now), self._seq, fn))
        self._seq += 1

    def schedule_after(self, delay: float, fn: Callable) -> None:
        self.schedule(self.now + delay, fn)

    def run(self, until: float) -> None:
        """推进到 ``until``；结束时把仍在缓冲/在途的帧标记为等待收敛。"""
        self.stop_time = until
        while self._heap:
            at, _seq, fn = heapq.heappop(self._heap)
            if at > until:
                break
            self.now = at
            fn()
        self.now = until
        # 仿真结束：仍在缓冲队列中的帧明确标记为“等待收敛”
        for bridge in self.net.bridges.values():
            bridge.flush_pending_on_stop(until)
        # 在途帧（没有任何副本记录处于终结态的）同样保持 pending
        for rec in self.net.stats.records.values():
            for cid, state in list(rec.copies.items()):
                if state not in ("delivered", "dropped"):
                    rec.copies[cid] = PENDING

    # ------------------------------------------------------------------
    # 数据平面动作
    # ------------------------------------------------------------------
    def inject_from_host(self, frame: Frame, port: Port, at: float) -> None:
        """终端主机把帧送上本机主机端口（零延迟事件）。"""
        frame.path.append(f"主机{frame.src_mac}")

        def _go():
            port.bridge.ingress(frame, port, at)

        self.schedule(at, _go)

    def transmit(self, frame: Frame, egress: Port, at: float) -> None:
        """从某网络端口发出，经链路传播后在对端入口上处理。"""
        link = self.net.port_link[self.net._port_key(egress)]
        target = link.other(egress)

        def _arrive():
            # 在途帧：到达时入口链路已断则丢弃（抖动期间的真实损失）
            if not target.is_up or not egress.is_up:
                self.net.stats.mark_dropped(
                    frame, self.now, DOWN_INGRESS, target.bridge.name
                )
                return
            target.bridge.ingress(frame, target, self.now)

        self.schedule(at + link.delay, _arrive)
