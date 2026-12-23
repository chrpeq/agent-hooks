#!/usr/bin/env python3
"""Run every fixture suite in tests/ and print one summary line per suite plus a total.

Run: python3 tests/run-all.py   (exit 0 = every suite passed)
"""
import glob
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
total_passed = total_cases = 0
failed_suites = []
for suite in sorted(glob.glob(os.path.join(HERE, "test-*.py"))):
    proc = subprocess.run([sys.executable, suite], capture_output=True, text=True, timeout=600)
    summary = next((line for line in reversed(proc.stdout.splitlines()) if " passed" in line), "no summary line")
    match = re.search(r"(\d+)/(\d+) passed", summary)
    if match:
        total_passed += int(match.group(1))
        total_cases += int(match.group(2))
    status = "ok  " if proc.returncode == 0 else "FAIL"
    print(f"{status} {os.path.basename(suite):<28} {summary.split(': ', 1)[-1]}")
    if proc.returncode != 0:
        failed_suites.append(os.path.basename(suite))
        for line in proc.stdout.splitlines():
            if line.startswith("FAIL "):
                print("     " + line)
        if proc.stderr.strip():
            print("     stderr: " + proc.stderr.strip()[-500:])
print(f"total: {total_passed}/{total_cases} cases passed in {len(glob.glob(os.path.join(HERE, 'test-*.py')))} suites"
      + (f"; failed suites: {', '.join(failed_suites)}" if failed_suites else ""))
sys.exit(1 if failed_suites else 0)
