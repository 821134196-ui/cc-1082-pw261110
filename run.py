#!/usr/bin/env python3
"""模拟器启动包装。

使用 ``python3 -I run.py`` 运行：``-I`` 隔离模式会忽略 PYTHONPATH、
当前目录与用户 site 包；本脚本把自身所在目录（仓库根）显式加入
sys.path，使包内模块可导入，同时保持对第三方路径的隔离。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from l2sim.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
