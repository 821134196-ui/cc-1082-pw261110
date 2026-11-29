"""测试包：以仓库根为 sys.path 起点，支持 python3 -I 运行。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
