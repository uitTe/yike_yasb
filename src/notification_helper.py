"""独立读取 Windows 通知，在读取进程内终止原生接口异常。"""

import asyncio
import json
import os
import sys
import traceback
from dataclasses import asdict

from winrt.runtime import ApartmentType, init_apartment, uninit_apartment

from core.widgets.services.notifications.service import read_notifications


def report_failure(kind, error, frames):
    traceback.print_exception(kind, error, frames, file=sys.stderr)
    sys.stdout.write(json.dumps({"error": str(error)}))
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1)


def main():
    sys.excepthook = report_failure
    init_apartment(ApartmentType.SINGLE_THREADED)
    try:
        actions = tuple(json.load(sys.stdin))
        snapshot = asyncio.run(read_notifications(actions))
        records = [asdict(record) | {"created": record.created.isoformat()} for record in snapshot.records]
        sys.stdout.write(json.dumps({"allowed": snapshot.allowed, "records": records}))
        sys.stdout.flush()
    finally:
        uninit_apartment()


if __name__ == "__main__":
    main()
