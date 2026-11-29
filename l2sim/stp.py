"""以根桥最短路径树模拟 STP 的收敛规则。

真实 STP 靠 BPDU 分布式选举；本模拟器用一个集中计算函数得到**等价结果**：

1. 桥 ID 最小者为根桥；
2. 每台设备以链路代价做 Dijkstra，选择到根的最短路径，
   代价相同时按“对端桥 ID → 本端口名”字典序破平（确定性）；
3. 最短路径上的端口为根端口（Root），每条链路离根较近、
   负责向下发数据的端口为指定端口（Designated），二者允许转发；
4. 其余端口为阻塞端口（Blocking），不参与数据平面。

设备并不会在链路变化瞬间拿到结果——:class:`~l2sim.network.Network`
会延迟 ``convergence_delay`` 才调用 :func:`apply_tree`，以此模拟
各设备局部更新存在收敛窗口。
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass


@dataclass(frozen=True)
class StpTree:
    """一次 STP 计算的结果。"""

    root: str
    #: 设备 -> 根端口名（根桥为 None）
    root_port: dict[str, str | None]
    #: (设备, 端口名) -> 角色：root / designated / blocking
    roles: dict[tuple[str, str], str]
    #: 设备 -> 到根的累计代价
    root_cost: dict[str, int]


def compute_tree(bridges: dict, links: list) -> StpTree:
    """在当前**可用**链路拓扑上计算根桥最短路径树。

    ``bridges`` 为名称 -> Bridge；``links`` 为 Link 列表，只统计
    两端端口都处于 up 的链路。
    """
    names = sorted(bridges)
    root = names[0]  # 桥 ID 最小者为根（名称即桥 ID）

    # 邻接表：node -> (邻居, 代价, 本端口名, 对端端口名)
    adj: dict[str, list[tuple[str, int, str, str]]] = {n: [] for n in names}
    for link in links:
        pa, pb = link.port_a, link.port_b
        if not pa.is_up or not pb.is_up:
            continue
        a, b = pa.bridge.name, pb.bridge.name
        adj[a].append((b, link.cost, pa.name, pb.name))
        adj[b].append((a, link.cost, pb.name, pa.name))

    # Dijkstra，破平键：(累计代价, 上游桥 ID, 上游选用的本端口名)
    inf = float("inf")
    dist: dict[str, tuple] = {n: (inf, "", "") for n in names}
    dist[root] = (0, "", "")
    prev: dict[str, tuple[str, str, str] | None] = {n: None for n in names}
    pq: list[tuple[int, str]] = [(0, root)]
    while pq:
        d, u = heapq.heappop(pq)
        if d != dist[u][0]:
            continue
        for v, cost, port_u, port_v in sorted(adj[u], key=lambda x: (x[0], x[1], x[2])):
            nd = d + cost
            cand = (nd, u, port_v)  # 走到 v 时：上游 u，v 侧入口端口 port_v
            if cand < dist[v]:
                dist[v] = cand
                prev[v] = (u, port_u, port_v)  # u 侧端口、v 侧端口
                heapq.heappush(pq, (nd, v))

    root_port: dict[str, str | None] = {n: None for n in names}
    root_cost: dict[str, int] = {}
    tree_edges: set[frozenset[str]] = set()
    for n in names:
        root_cost[n] = 0 if dist[n][0] == inf else dist[n][0]
        if n == root or prev[n] is None:
            continue
        u, _port_u, port_v = prev[n]
        root_port[n] = port_v
        tree_edges.add(frozenset((u, n)))

    # 逐端口定角色
    roles: dict[tuple[str, str], str] = {}
    for link in links:
        pa, pb = link.port_a, link.port_b
        a, b = pa.bridge.name, pb.bridge.name
        if not pa.is_up or not pb.is_up:
            roles[(a, pa.name)] = "blocking"
            roles[(b, pb.name)] = "blocking"
            continue
        if root_port.get(a) == pa.name or root_port.get(b) == pb.name:
            # 树链路：靠近根的一端 designated，另一端 root
            if root_port.get(a) == pa.name:
                roles[(a, pa.name)] = "root"
                roles[(b, pb.name)] = "designated"
            else:
                roles[(b, pb.name)] = "root"
                roles[(a, pa.name)] = "designated"
        else:
            # 存活但不在树上的链路：两端都阻塞，破平取桥 ID 小的一端
            # 作为 designated 候选（仍不转发），另一端 blocking
            roles[(a, pa.name)] = "blocking"
            roles[(b, pb.name)] = "blocking"

    return StpTree(root=root, root_port=root_port, roles=roles, root_cost=root_cost)


def apply_tree(tree: StpTree, bridges: dict) -> list[str]:
    """把计算结果落到各设备端口的 STP 角色/状态，返回变化描述。"""
    changes: list[str] = []
    for name, bridge in bridges.items():
        for port in bridge.ports.values():
            if port.kind != "network":
                continue
            role = tree.roles.get((name, port.name), "blocking")
            new_stp = role in ("root", "designated")
            old_stp = port.stp_forwarding
            if role != port.stp_role or new_stp != old_stp:
                changes.append(
                    f"{name}.{port.name}: {port.stp_role}->{role}"
                    f"({'转发' if new_stp else '阻塞'})"
                )
            port.stp_role = role
            port.stp_forwarding = new_stp and port.is_up
    return changes
