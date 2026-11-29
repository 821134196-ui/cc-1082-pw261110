"""模拟器可调参数。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SimConfig:
    """一组收敛规则参数。

    所有时间单位均为仿真秒。
    """

    #: STP 拓扑变化后，各设备把新端口角色落到转发平面的延迟（收敛窗口）
    convergence_delay: float = 2.0
    #: MAC 地址表项老化时间；期内没有再被源帧刷新就删除
    aging_time: float = 10.0
    #: 出口暂存（等收敛）帧的最大缓冲时长，超时即丢弃
    hold_timeout: float = 8.0
    #: 暂存帧重试间隔
    hold_retry_interval: float = 1.0
    #: 帧在桥接网络中允许经过的最大设备跳数（硬性环路护栏）
    max_hops: int = 12
    #: 链路传播延迟
    link_delay: float = 0.2
    #: 首次 STP 计算时刻（上电后）
    stp_init_time: float = 0.5
    #: 老化扫描间隔
    age_sweep_interval: float = 1.0
