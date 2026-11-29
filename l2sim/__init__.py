"""四节点本地二层桥接模拟器（离散事件、纯标准库）。

模块划分：

- :mod:`l2sim.frame`   应用帧与终端主机模型
- :mod:`l2sim.bridge`  桥接设备：地址学习、转发/泛洪、阻塞、缓冲、老化
- :mod:`l2sim.stp`     以根桥最短路径树模拟 STP 收敛规则
- :mod:`l2sim.engine`  离散事件引擎、链路、统计记账
- :mod:`l2sim.network` 四节点环网组装、断链/抖动/地址移动
- :mod:`l2sim.scenario` 场景脚本与默认参数
- :mod:`l2sim.report`  中文报告与“不会不断转发”的有界性自检
"""

from .config import SimConfig
from .network import Network
from .scenario import build_scenario

__all__ = ["SimConfig", "Network", "build_scenario"]
