"""独立重载监督进程的固定入口。"""

import logging
import sys


def main():
    role, *arguments = sys.argv[1:]
    if role == "restart_supervisor":
        from core.desktop.restart_supervisor import main as execute
    else:
        raise ValueError("未知桌面辅助进程入口。")
    try:
        return execute(arguments)
    except Exception:
        logging.exception("桌面独立进程执行失败：%s", role)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
