"""端到端默认场景测试：断链、收敛、地址移动、有界性。"""

import unittest

from l2sim.report import run_checks, summarize
from l2sim.scenario import EVENTS, build_scenario
from l2sim.stats import DELIVERED


class ScenarioTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.net = build_scenario()
        cls.stats = cls.net.run(EVENTS["end"])

    def test_all_boundedness_checks_pass(self):
        for chk in run_checks(self.net, self.stats):
            self.assertEqual(chk["ok"], "PASS", f"{chk['name']}: {chk['detail']}")

    def test_no_frame_exceeds_hop_guard(self):
        for rec in self.stats.records.values():
            self.assertLessEqual(rec.max_hops, self.net.cfg.max_hops)

    def test_no_pending_frame_at_end(self):
        pending = [r for r in self.stats.records.values() if r.outcome == "pending"]
        self.assertEqual(pending, [])

    def test_steady_state_zero_loss_after_settling(self):
        cfg = self.net.cfg
        settle = EVENTS["host_move"] + cfg.aging_time + cfg.convergence_delay
        late = [
            r for r in self.stats.records.values()
            if r.born_at >= settle and r.outcome != DELIVERED
        ]
        self.assertEqual(late, [])

    def test_short_flap_no_hold_timeout_long_flap_has(self):
        short = [
            r for r in self.stats.records.values()
            if EVENTS["first_down"] <= r.born_at < EVENTS["first_up"]
        ]
        long = [
            r for r in self.stats.records.values()
            if EVENTS["second_down"] <= r.born_at < EVENTS["second_up"]
        ]
        self.assertFalse(
            any(r.primary_drop_reason == "hold_timeout" for r in short)
        )
        self.assertTrue(
            any(r.primary_drop_reason == "hold_timeout" for r in long)
        )

    def test_duplicate_delivery_only_in_convergence_window(self):
        cfg = self.net.cfg
        dup = [r for r in self.stats.records.values() if r.arrival_count > 1]
        # 有重复也是有界的：每帧最多 2 副本
        for r in dup:
            self.assertLessEqual(r.arrival_count, 2)
        # 主机移动老化完成后不再出现
        settle = EVENTS["host_move"] + cfg.aging_time
        self.assertFalse(
            any(min(r.delivered_at.values()) > settle for r in dup)
        )

    def test_host_move_causes_bounded_then_recovered_loss(self):
        summary = summarize(self.stats)
        d = summary["D:H2->H1(移动后)"]
        # 移动后存在一段旧表项导致的丢弃……
        self.assertGreater(d["dropped"], 0)
        # ……但老化窗口后开始恢复交付
        self.assertGreater(d["delivered"], 0)
        # 反向流量流 E 依靠重学习全程无损
        self.assertEqual(summary["E:H1->H2(移动后)"]["dropped"], 0)

    def test_stp_history_always_acyclic(self):
        from l2sim.report import _forwarding_edges, _has_cycle
        nodes = list(self.net.bridges)
        for _at, tree, _changes in self.net._stp_history:
            self.assertFalse(_has_cycle(nodes, _forwarding_edges(self.net, tree)))


if __name__ == "__main__":
    unittest.main()
