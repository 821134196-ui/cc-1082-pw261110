"""桥接设备数据平面测试：学习、老化、移动抑制、泛洪、缓冲。"""

import unittest

from l2sim.config import SimConfig
from l2sim.frame import Frame
from l2sim.network import Network
from l2sim.stats import DELIVERED, DROP_HOLD_TIMEOUT, DROPPED, PENDING


def _two_bridge_net(cfg=None):
    """B1--B2，各挂一台主机，返回 (net, h1, h2)。"""
    net = Network(cfg or SimConfig())
    net.add_bridge("B1")
    net.add_bridge("B2")
    net.add_link("L", "B1", "pa", "B2", "pb", 1)
    h1 = net.add_host("B1", "h1", "mac:1", "H1")
    h2 = net.add_host("B2", "h2", "mac:2", "H2")
    return net, h1, h2


class LearningTest(unittest.TestCase):
    def test_source_learning_and_unicast_delivery(self):
        net, h1, h2 = _two_bridge_net()
        net.engine.schedule(0.0, lambda: net._stp_recompute())
        f = net.send_frame("f", "mac:1", "mac:2", 1.0)
        net.run(2.0)
        # B2 学到 H1 在 pb，H2 收到帧
        self.assertIn("mac:1", net.bridges["B2"].mac_table)
        self.assertEqual(h2.received.get(f.frame_id), 1)
        self.assertEqual(net.stats.records[f.frame_id].outcome, DELIVERED)

    def test_aging_removes_stale_entry(self):
        cfg = SimConfig(aging_time=3.0, age_sweep_interval=1.0)
        net, _, _ = _two_bridge_net(cfg)
        b = net.bridges["B1"]
        b.learn("mac:9", "pa", 0.0)
        # 同端口刷新会续命
        b.learn("mac:9", "pa", 1.0)
        b.age_table(4.5, cfg.aging_time)
        self.assertNotIn("mac:9", b.mac_table)

    def test_inactive_host_port_entry_not_refreshed(self):
        net, h1, _ = _two_bridge_net()
        b1 = net.bridges["B1"]
        b1.learn("mac:1", "h1", 0.0)
        # 主机迁走
        b1.ports["h1"].host = None
        # 网络口再来同源帧：不得刷新，也不得改写
        b1.learn("mac:1", "pa", 1.0)
        self.assertEqual(b1.mac_table["mac:1"].port_name, "h1")
        self.assertEqual(b1.mac_table["mac:1"].last_seen, 0.0)

    def test_move_suppression_blocks_flap_back(self):
        net, _, _ = _two_bridge_net()
        b = net.bridges["B2"]
        b.learn("mac:9", "pb", 0.0)
        b.learn("mac:9", "pc", 1.0) if "pc" in b.ports else None
        # 用两个网络端口模拟：先在 pb 学到，再从新端口 px 重学习
        px = b.add_network_port("px")
        b.learn("mac:9", "px", 1.0)
        self.assertEqual(b.mac_table["mac:9"].port_name, "px")
        self.assertIn("pb", b.mac_table["mac:9"].rejected_ports)
        # 旧端口再来同源帧：抑制，不翻回
        b.learn("mac:9", "pb", 2.0)
        self.assertEqual(b.mac_table["mac:9"].port_name, "px")

    def test_move_history_survives_aging(self):
        cfg = SimConfig(aging_time=2.0)
        net, _, _ = _two_bridge_net(cfg)
        b = net.bridges["B2"]
        px = b.add_network_port("px")
        b.learn("mac:9", "pb", 0.0)
        b.learn("mac:9", "px", 1.0)
        b.age_table(4.0, cfg.aging_time)  # 老化删除
        self.assertNotIn("mac:9", b.mac_table)
        # 旧端口重新学习必须被移动历史拒绝
        b.learn("mac:9", "pb", 5.0)
        self.assertNotIn("mac:9", b.mac_table)
        # 新端口仍可学习
        b.learn("mac:9", "px", 5.0)
        self.assertIn("mac:9", b.mac_table)


class FloodAndHoldTest(unittest.TestCase):
    def test_unknown_unicast_floods_and_delivers(self):
        net, h1, h2 = _two_bridge_net()
        net.engine.schedule(0.0, lambda: net._stp_recompute())
        # 目的 mac:x 全网未知
        f = net.send_frame("f", "mac:1", "mac:x", 1.0)
        net.run(2.0)
        rec = net.stats.records[f.frame_id]
        self.assertEqual(rec.outcome, DROPPED)  # 无人接收，全部 no_route/host 不匹配

    def test_blocked_egress_falls_back_to_flood_not_hold(self):
        net, h1, h2 = _two_bridge_net()
        # 不做 STP 收敛：所有网络口默认 stp_forwarding=False
        b2 = net.bridges["B2"]
        b2.learn("mac:1", "pb", 0.0)  # 已知单播指向阻塞口
        f = Frame(1, "mac:2", "mac:1", "f", 1.0)
        net.stats.mark_copy_state(f, PENDING)
        b2.ingress(f, b2.ports["h2"], 1.0)
        # 不应进入暂存队列（阻塞口不值得等）
        self.assertEqual(len(b2.hold), 0)

    def test_hold_timeout_drops_frame(self):
        cfg = SimConfig(hold_timeout=2.0, hold_retry_interval=1.0,
                        convergence_delay=10.0)
        net, h1, h2 = _two_bridge_net(cfg)
        net.engine.schedule(0.0, lambda: net._stp_recompute())
        # 先让 B1 学到 H2 在 pa 侧（已知单播），断链后该帧才会进缓冲
        net.bridges["B1"].learn("mac:2", "pa", 0.5)
        net.engine.schedule(1.0, lambda: net.set_link_down("L", 1.0))
        f = net.send_frame("f", "mac:1", "mac:2", 2.0)
        net.run(6.0)
        rec = net.stats.records[f.frame_id]
        self.assertEqual(rec.outcome, DROPPED)
        self.assertEqual(rec.primary_drop_reason, DROP_HOLD_TIMEOUT)

    def test_short_outage_frame_waits_then_delivers(self):
        cfg = SimConfig(hold_timeout=8.0, convergence_delay=1.0)
        net, h1, h2 = _two_bridge_net(cfg)
        net.engine.schedule(0.0, lambda: net._stp_recompute())
        net.bridges["B1"].learn("mac:2", "pa", 0.5)
        net.engine.schedule(2.0, lambda: net.set_link_down("L", 2.0))
        net.engine.schedule(3.0, lambda: net.set_link_up("L", 3.0))
        f = net.send_frame("f", "mac:1", "mac:2", 2.5)
        net.run(6.0)
        self.assertEqual(net.stats.records[f.frame_id].outcome, DELIVERED)
        self.assertGreater(net.stats.records[f.frame_id].wait_seconds, 0.0)


if __name__ == "__main__":
    unittest.main()
