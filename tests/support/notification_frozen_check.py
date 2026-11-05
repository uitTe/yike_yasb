"""使用真实通知核对冻结程序的独立查询入口和失败退出。"""

import json
import os
import subprocess
import sys
from pathlib import Path

artifact, report = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
variables = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
command = [str(artifact / "yasb.exe"), "--notification-query"]
loaded = subprocess.run(command, input="[]", capture_output=True, encoding="utf-8", env=variables,
                        timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
assert loaded.returncode == 0, (loaded.returncode, loaded.stderr, loaded.stdout)
snapshot = json.loads(loaded.stdout)
assert snapshot["allowed"] and snapshot["records"]
assert all(record["app_id"] and record["app_name"] for record in snapshot["records"])
failed = subprocess.run(command, input="[-1]", capture_output=True, encoding="utf-8", env=variables,
                        timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
assert failed.returncode == 1
assert json.loads(failed.stdout)["error"]
assert "OverflowError" in failed.stderr
result = {"frozen_helper": True, "real_notification_count": len(snapshot["records"]),
          "native_records_read": True, "failure_exit": failed.returncode, "structured_failure": True}
report.write_text(json.dumps(result, indent=2), encoding="utf-8")
print(json.dumps(result))
