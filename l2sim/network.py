"""四节点环网组装：设备、链路、主机、断链/抖动、收敛、老化、地址移动。"""

from __future__ import annotations

from .bridge import Bridge
from .config import SimConfig
from .engine import Engine, Link
from .frame import Frame, Host
from .stats import PENDING, Stats
from .stp import apply_tree, compute_tree


class Network:
    """由四台透明桥组成的二层环网（含一条高代价备用连线）。"""

    def __init__(self, cfg: SimConfig | None = None):
        self.cfg = cfg or SimConfig()
        self.stats = Stats()
        self.engine = Engine(self)
        self.bridges: dict[str, Bridge] = {}
        self.links: list[Link] = []
        self.hosts: dict[str, Host] = {}
        #: 端口 -> 所属链路
        self.port_link: dict = {}
        #: 主机 MAC -> 当前所在主机端口
        self.host_port: dict[str, object] = {}
        self._frame_seq = 0
        self._stp_token = 0
        self._stp_history: list[tuple[float, object, list[str]]] = []

    # ------------------------------------------------------------------
    # 拓扑构建
    # ------------------------------------------------------------------
    def add_bridge(self, name: str) -> Bridge:
        bridge = Bridge(name)
        bridge.net = self
        self.bridges[name] = bridge
        return bridge

    def add_link(
        self, name: str, a: str, port_a: str, b: str, port_b: str, cost: int = 1
    ) -> Link:
        pa = self.bridges[a].add_network_port(port_a)
        pb = self.bridges[b].add_network_port(port_b)
        link = Link(name, pa, pb, cost=cost, delay=self.cfg.link_delay)
        self.links.append(link)
        self.port_link[self._port_key(pa)] = link
        self.port_link[self._port_key(pb)] = link
        return link

    @staticmethod
    def _port_key(port) -> str:
        return f"{port.bridge.name}.{port.name}"

    def add_host(self, bridge_name: str, port_name: str, mac: str, host_name: str) -> Host:
        host = Host(mac, host_name)
        port = self.bridges[bridge_name].add_host_port(port_name, host)
        self.hosts[mac] = host
        self.host_port[mac] = port
        return host

    def start(self) -> None:
        """上电：安排首次 STP 计算、周期老化与缓冲重试。"""
        self.engine.schedule(self.cfg.stp_init_time, self._stp_recompute)
        self._schedule_periodic(
            self.cfg.age_sweep_interval, self._aging_tick
        )
        self._schedule_periodic(
            self.cfg.hold_retry_interval, self._hold_tick
        )

    def _schedule_periodic(self, interval: float, fn) -> None:
        def _loop():
            fn()
            self.engine.schedule_after(interval, _loop)

        self.engine.schedule(interval, _loop)

    # ------------------------------------------------------------------
    # STP 收敛（含延迟与去抖）
    # ------------------------------------------------------------------
    def current_tree(self):
        return compute_tree(self.bridges, self.links)

    def _stp_recompute(self) -> None:
        at = self.engine.now
        tree = compute_tree(self.bridges, self.links)
        before = {
            (n, p.name): p.effective_forwarding
            for n, b in self.bridges.items()
            for p in b.ports.values()
        }
        changes = apply_tree(tree, self.bridges)
        self._stp_history.append((round(at, 6), tree, changes))
        self.stats.log(
            at,
            "stp",
            tree.root,
            f"STP 收敛完成：根桥 {tree.root}；" + ("；".join(changes) if changes else "端口角色无变化"),
        )
        # 新进入转发态的端口：立即冲刷暂存帧
        for (n, pname), was_forwarding in before.items():
            port = self.bridges[n].ports[pname]
            if not was_forwarding and port.effective_forwarding:
                self.bridges[n].release_port(pname, at)

    def notify_link_event(self, at: float) -> None:
        """链路状态变化后，延迟一个收敛窗口再重算 STP（去抖合并抖动）。"""
        token = self._stp_token + 1
        self._stp_token = token

        def _fire():
            if token == self._stp_token:
                self._stp_recompute()
            # 过期的抖动事件直接丢弃，不重复收敛

        self.engine.schedule(at + self.cfg.convergence_delay, _fire)

    def set_link_up(self, link_name: str, at: float) -> None:
        link = self._link(link_name)
        link.port_a.is_up = True
        link.port_b.is_up = True
        self.stats.log(at, "link", link_name, "链路恢复（STP 尚未收敛，端口角色仍旧）")
        self.notify_link_event(at)

    def set_link_down(self, link_name: str, at: float) -> None:
        link = self._link(link_name)
        link.port_a.is_up = False
        link.port_b.is_up = False
        # 数据平面立刻断；STP 角色保留旧值，等收敛窗口后更新
        link.port_a.stp_forwarding = False
        link.port_b.stp_forwarding = False
        self.stats.log(at, "link", link_name, "链路中断（数据面立即失效，等待 STP 收敛）")
        self.notify_link_event(at)

    def _link(self, name: str) -> Link:
        for link in self.links:
            if link.name == name:
                return link
        raise KeyError(name)

    # ------------------------------------------------------------------
    # 老化与缓冲
    # ------------------------------------------------------------------
    def _aging_tick(self) -> None:
        at = self.engine.now
        for bridge in self.bridges.values():
            bridge.age_table(at, self.cfg.aging_time)

    def _hold_tick(self) -> None:
        at = self.engine.now
        for bridge in self.bridges.values():
            bridge.hold_tick(at)

    # ------------------------------------------------------------------
    # 主机移动（地址移动）
    # ------------------------------------------------------------------
    def move_host(self, mac: str, dst_bridge: str, dst_port: str, at: float) -> None:
        old_port = self.host_port[mac]
        old_bridge = old_port.bridge
        old_bridge_name = old_bridge.name
        # 在旧接入设备登记移动历史：失活主机端口永远不能再学习该 MAC，
        # 否则泛洪帧会把陈旧表项重新建立到空端口上
        old_bridge.move_history.setdefault(mac, set()).add(old_port.name)
        old_port.host = None
        host = self.hosts[mac]
        new_port = self.bridges[dst_bridge].add_host_port(dst_port, host)
        self.host_port[mac] = new_port
        self.stats.log(
            at,
            "move",
            f"{old_bridge_name}->{dst_bridge}",
            f"主机 {mac} 从 {old_bridge_name}.{old_port.name} 移动到 {dst_bridge}.{dst_port}；"
            "全网旧学习结果暂不清除，只能靠重学习/老化纠正",
        )

    # ------------------------------------------------------------------
    # 流量与快照
    # ------------------------------------------------------------------
    def send_frame(self, flow: str, src_mac: str, dst_mac: str, at: float) -> Frame:
        self._frame_seq += 1
        frame = Frame(
            frame_id=self._frame_seq,
            src_mac=src_mac,
            dst_mac=dst_mac,
            flow=flow,
            born_at=at,
        )
        self.stats.mark_copy_state(frame, PENDING)
        port = self.host_port[src_mac]
        self.stats.log(at, "app", flow, f"应用帧 {frame.tag}：{src_mac} -> {dst_mac}")
        self.engine.inject_from_host(frame, port, at)
        return frame

    def add_constant_flow(
        self, flow: str, src_mac: str, dst_mac: str,
        start: float, stop: float, interval: float,
    ) -> None:
        """注册一个周期应用流（含端点）。"""
        t = start
        while t <= stop + 1e-9:
            self.send_frame(flow, src_mac, dst_mac, round(t, 6))
            t += interval

    def snapshot_mac_tables(self, at: float) -> None:
        self.engine.schedule(at, lambda: self._do_snapshot(at))

    def _do_snapshot(self, at: float) -> None:
        for name, bridge in self.bridges.items():
            self.stats.snapshot(at, name, bridge.mac_table)

    def run(self, until: float) -> Stats:
        self.start()
        self.engine.run(until)
        return self.stats
