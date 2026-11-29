#!/usr/bin/env python3
"""测试入口：python3 -I run_tests.py [unittest 参数]。

与 run.py 同理，-I 隔离模式下显式注入仓库根到 sys.path。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

if __name__ == "__main__":
    loader = unittest.TestLoader()
    suite = loader.discover("tests", pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
