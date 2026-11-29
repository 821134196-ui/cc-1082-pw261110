"""默认四节点场景：备用连线、主链路短/长抖动、主机地址移动。

拓扑（环）::

            B1 (根桥)
          /            \\
      L12(代价1)      L41(代价5, 备用连线)
        /                \\
      B2 ---- L23(1) ---- B3 ---- L34(1) ---- B4
                           \\_________________/

主机：H1 在 B1，H2 在 B2，H3 在 B3，H4 在 B4。

事件脚本（仿真秒）：

| 时刻  | 事件 |
|------|------|
| 0.5  | 首次 STP 收敛，L41 因代价高被阻塞 |
| 2+   | 四条应用流周期发帧（间隔 1s） |
| 10   | 主链路 L23 中断 |
| 14   | L23 恢复（短抖动 4s，< 缓冲超时 8s） |
| 20   | L23 再次中断（长抖动） |
| 30   | L23 恢复（中断 10s，> 缓冲超时 8s） |
| 32   | H1 从 B1 移动到 B3（地址移动，旧表不主动清除） |
| 50   | 仿真结束 |
"""

from __future__ import annotations

from .config import SimConfig
from .network import Network

#: 主机 MAC 常量
H1, H2, H3, H4 = "aa:00:00:00:00:01", "aa:00:00:00:00:02", "aa:00:00:00:00:03", "aa:00:00:00:00:04"

#: 关键事件时刻，供报告与测试引用
EVENTS = {
    "stp_init": 0.5,
    "flow_start": 2.0,
    "first_down": 10.0,
    "first_up": 14.0,
    "second_down": 20.0,
    "second_up": 30.0,
    "host_move": 32.0,
    "end": 50.0,
}

SNAPSHOT_TIMES = [3.0, 9.0, 12.0, 16.0, 26.0, 31.0, 36.0, 44.0, 49.0]


def build_scenario(cfg: SimConfig | None = None, until: float | None = None) -> Network:
    """组装默认场景并注册全部事件，返回待运行的网络。"""
    cfg = cfg or SimConfig()
    until = EVENTS["end"] if until is None else until
    net = Network(cfg)

    for name in ("B1", "B2", "B3", "B4"):
        net.add_bridge(name)

    # 环网链路：L41 是高代价备用连线，稳态下被 STP 阻塞
    net.add_link("L12", "B1", "p12", "B2", "p21", cost=1)
    net.add_link("L23", "B2", "p23", "B3", "p32", cost=1)
    net.add_link("L34", "B3", "p34", "B4", "p43", cost=1)
    net.add_link("L41", "B4", "p41", "B1", "p14", cost=5)

    net.add_host("B1", "h1", H1, "H1")
    net.add_host("B2", "h2", H2, "H2")
    net.add_host("B3", "h3", H3, "H3")
    net.add_host("B4", "h4", H4, "H4")

    # 五条应用流
    net.add_constant_flow("A:H1->H3", H1, H3, EVENTS["flow_start"], until - 1, 1.0)
    net.add_constant_flow("B:H2->H4", H2, H4, EVENTS["flow_start"], until - 1, 1.0)
    net.add_constant_flow("C:H4->H1", H4, H1, EVENTS["flow_start"], until - 1, 1.0)
    # 地址移动后才开始：专门暴露 B2/B1 上指向旧位置的过期表项
    net.add_constant_flow("D:H2->H1(移动后)", H2, H1, 33.0, until - 1, 1.0)
    # 移动后 H1 从新位置 B3 主动发帧：源 MAC 沿路径逐跳重学习，
    # 演示“有反向流量即可快速自愈”，与流 D 的纯老化路径对照
    net.add_constant_flow("E:H1->H2(移动后)", H1, H2, 33.0, until - 1, 1.0)

    # 主链路两次抖动
    net.engine.schedule(EVENTS["first_down"], lambda: net.set_link_down("L23", EVENTS["first_down"]))
    net.engine.schedule(EVENTS["first_up"], lambda: net.set_link_up("L23", EVENTS["first_up"]))
    net.engine.schedule(EVENTS["second_down"], lambda: net.set_link_down("L23", EVENTS["second_down"]))
    net.engine.schedule(EVENTS["second_up"], lambda: net.set_link_up("L23", EVENTS["second_up"]))

    # 地址移动
    net.engine.schedule(
        EVENTS["host_move"],
        lambda: net.move_host(H1, "B3", "h1b", EVENTS["host_move"]),
    )

    for t in SNAPSHOT_TIMES:
        net.snapshot_mac_tables(t)

    return net
