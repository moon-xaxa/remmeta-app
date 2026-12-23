"""Die drei Selbsttests im echten Fenster gegen ein gebautes Programm: python fenster_selbsttests.py PROGRAMMORDNER"""

import subprocess
import sys
from pathlib import Path

import tests_parallel

tests_parallel.PROGRAM = Path(sys.argv[1]).resolve()
sys.exit(subprocess.call([*tests_parallel.pytest_cmd(), "-q", "-p", "no:cacheprovider", "tests", "-k", "window_selftest"],
                         cwd=tests_parallel.ROOT, timeout=300))
