"""命令行入口：python -m l2sim [--json] [--out DIR] [参数覆盖]。"""

from __future__ import annotations

import argparse
import pathlib

from .config import SimConfig
from .report import render_json, render_text_report
from .scenario import EVENTS, build_scenario


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="四节点本地二层桥接模拟器：观察断链后旧转发表与新链路的共同影响"
    )
    p.add_argument("--convergence-delay", type=float, default=SimConfig.convergence_delay)
    p.add_argument("--aging-time", type=float, default=SimConfig.aging_time)
    p.add_argument("--hold-timeout", type=float, default=SimConfig.hold_timeout)
    p.add_argument("--hold-retry", type=float, default=SimConfig.hold_retry_interval)
    p.add_argument("--max-hops", type=int, default=SimConfig.max_hops)
    p.add_argument("--link-delay", type=float, default=SimConfig.link_delay)
    p.add_argument("--until", type=float, default=EVENTS["end"])
    p.add_argument("--json", action="store_true", help="输出机读 JSON 而非文本报告")
    p.add_argument("--out", type=str, default=None, help="同时把报告写入该目录")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cfg = SimConfig(
        convergence_delay=args.convergence_delay,
        aging_time=args.aging_time,
        hold_timeout=args.hold_timeout,
        hold_retry_interval=args.hold_retry,
        max_hops=args.max_hops,
        link_delay=args.link_delay,
    )
    net = build_scenario(cfg, until=args.until)
    stats = net.run(args.until)

    if args.json:
        output = render_json(net, stats)
    else:
        output = render_text_report(net, stats)
    print(output)

    if args.out:
        out_dir = pathlib.Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        suffix = "json" if args.json else "txt"
        (out_dir / f"report.{suffix}").write_text(output, encoding="utf-8")
        if not args.json:
            (out_dir / "report.json").write_text(
                render_json(net, stats), encoding="utf-8"
            )
        print(f"\n报告已写入 {out_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
