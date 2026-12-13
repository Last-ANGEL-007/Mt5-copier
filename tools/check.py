"""Run the published regression scripts in separate Python processes."""
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
suites = ["V85_REGRESSION_TEST.py"] + [
    f"V85_{n}_{'DASHBOARD' if n == 15 else 'REGRESSION'}_TEST.py"
    for n in range(8, 19)
]
failed = []
for suite in suites:
    print(f"Running {suite}", flush=True)
    try:
        subprocess.run([sys.executable, "-X", "utf8", suite], cwd=root,
                       check=True, timeout=120)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        failed.append(suite)
print(f"{len(suites)-len(failed)}/{len(suites)} suites passed")
if failed:
    sys.exit("Failed: " + ", ".join(failed))
