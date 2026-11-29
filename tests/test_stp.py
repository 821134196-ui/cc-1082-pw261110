"""STP 树计算与无环性质测试。"""

import unittest

from l2sim.config import SimConfig
from l2sim.network import Network
from l2sim.stp import apply_tree, compute_tree


def _ring() -> Network:
    net = Network(SimConfig())
    for n in ("B1", "B2", "B3", "B4"):
        net.add_bridge(n)
    net.add_link("L12", "B1", "p12", "B2", "p21", 1)
    net.add_link("L23", "B2", "p23", "B3", "p32", 1)
    net.add_link("L34", "B3", "p34", "B4", "p43", 1)
    net.add_link("L41", "B4", "p41", "B1", "p14", 5)
    return net


class StpTest(unittest.TestCase):
    def test_root_is_lowest_bridge_id(self):
        net = _ring()
        tree = compute_tree(net.bridges, net.links)
        self.assertEqual(tree.root, "B1")
        self.assertIsNone(tree.root_port["B1"])

    def test_backup_link_blocked_in_steady_state(self):
        net = _ring()
        tree = compute_tree(net.bridges, net.links)
        # 高代价备用连线 L41 两端必须阻塞
        self.assertEqual(tree.roles[("B1", "p14")], "blocking")
        self.assertEqual(tree.roles[("B4", "p41")], "blocking")
        # 其余链路两端均为转发角色
        for pair in (("B1", "p12"), ("B2", "p21"), ("B3", "p32"), ("B4", "p43")):
            self.assertIn(tree.roles[pair], ("root", "designated"))

    def test_tree_remains_acyclic_after_failure_and_recovery(self):
        net = _ring()
        net.set_link_down("L23", 10.0)
        tree = compute_tree(net.bridges, net.links)
        # 断 L23 后备用链路必须接管
        self.assertIn(tree.roles[("B1", "p14")], ("root", "designated"))
        forwarding = [
            (l.port_a.bridge.name, l.port_b.bridge.name)
            for l in net.links
            if tree.roles[(l.port_a.bridge.name, l.port_a.name)] != "blocking"
            and l.port_a.is_up
        ]
        # 4 节点连通树恰有 3 条转发边
        self.assertEqual(len(forwarding), 3)

        net.set_link_up("L23", 14.0)
        tree2 = compute_tree(net.bridges, net.links)
        self.assertEqual(tree2.roles[("B1", "p14")], "blocking")

    def test_apply_tree_sets_port_flags(self):
        net = _ring()
        tree = compute_tree(net.bridges, net.links)
        apply_tree(tree, net.bridges)
        self.assertFalse(net.bridges["B4"].ports["p41"].stp_forwarding)
        self.assertTrue(net.bridges["B4"].ports["p43"].stp_forwarding)


if __name__ == "__main__":
    unittest.main()
