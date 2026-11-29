"""二层帧与终端主机模型。"""

from __future__ import annotations

from dataclasses import dataclass, field


#: 广播目的 MAC
BROADCAST_MAC = "ff:ff:ff:ff:ff:ff"


@dataclass
class Frame:
    """一个应用层下发的以太网帧（模拟器里不做重传）。

    ``frame_id`` 全局唯一；泛洪时同一帧会复制出多个副本，共享同一
    ``frame_id``，用 ``copy_id`` 区分，便于统计“每个应用帧到达几次”。
    """

    frame_id: int
    src_mac: str
    dst_mac: str
    flow: str
    #: 应用层发出时刻
    born_at: float
    #: 已经过的桥接设备数（每进一个设备 +1），硬性环路护栏用
    hops: int = 0
    #: 泛洪副本编号，单播为 0
    copy_id: int = 0
    #: 沿途经过的设备/端口，仅用于事件日志与路径展示
    path: list[str] = field(default_factory=list)
    #: 已累计的缓冲等待时长（可能多次暂存，总时长受 hold_timeout 约束）
    hold_accumulated: float = 0.0

    def spawn_copy(self, copy_id: int) -> "Frame":
        """生成泛洪副本（复制路径，独立 hop 计数起点相同）。"""
        return Frame(
            frame_id=self.frame_id,
            src_mac=self.src_mac,
            dst_mac=self.dst_mac,
            flow=self.flow,
            born_at=self.born_at,
            hops=self.hops,
            copy_id=copy_id,
            path=list(self.path),
            hold_accumulated=self.hold_accumulated,
        )

    @property
    def tag(self) -> str:
        """日志中使用的帧标签。"""
        cid = "" if self.copy_id == 0 else f"#c{self.copy_id}"
        return f"F{self.frame_id}{cid}"


class Host:
    """挂在某个桥接设备主机端口上的终端。

    主机本身不做二层转发，只负责发帧、收帧，并统计自己每个应用帧
    实际收到了多少个副本。
    """

    def __init__(self, mac: str, name: str):
        self.mac = mac
        self.name = name
        #: frame_id -> 收到的副本数
        self.received: dict[int, int] = {}
        #: 每次到达的 (frame_id, 时刻, 交付方式)
        self.arrivals: list[tuple[int, float, str]] = []

    def accept(self, frame: Frame, at: float, how: str) -> bool:
        """接收一个帧；目的 MAC 不匹配则拒绝。"""
        if frame.dst_mac != self.mac and frame.dst_mac != BROADCAST_MAC:
            return False
        self.received[frame.frame_id] = self.received.get(frame.frame_id, 0) + 1
        self.arrivals.append((frame.frame_id, at, how))
        return True

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"Host({self.name},{self.mac})"
