"""独立进程执行真实配置事务，供父进程检查中断边界。"""

import sys
from pathlib import Path

from core.desktop.shell.identity import checked
from core.ui.config_transaction import ConfigTransaction
from core.ui.document_version_store import snapshot
from core.utils.win32.bindings.kernel32 import kernel32


def main():
    root, phase = Path(sys.argv[1]), sys.argv[2]
    if phase == "lock":
        try:
            with ConfigTransaction(root).store.locked(timeout_ms=100):
                print("acquired", flush=True)
        except TimeoutError:
            print("timeout", flush=True)
        return
    if phase == "external":
        replacement = root / "external.yaml"
        replacement.write_bytes(b"bars: {external: {}}\nwidgets: {}\n")
        checked(kernel32.ReplaceFileW(str(root / "config.yaml"), str(replacement),
                                      str(root / "external-before.yaml"), 0, None, None))
        return
    transaction = ConfigTransaction(root)
    baseline = {name: snapshot(root / name, allow_absent=True) for name in ("config.yaml", "desktop.yaml")}
    documents = {"config.yaml": b"bars: {}\nwidgets: {}\ndebug: true\n",
                 "desktop.yaml": b"enabled: true\n"}
    with transaction.prepare(documents, baseline) as session:
        if phase == "first_published":
            session.publish_next()
        elif phase in ("first_confirmed", "second_published"):
            session.apply_next()
            if phase == "second_published":
                session.publish_next()
        elif phase == "pair_confirmed":
            session.apply_next()
            session.apply_next()
        elif phase != "prepared":
            raise ValueError(phase)
        print(session.record.txn_id, flush=True)
        sys.stdin.readline()


if __name__ == "__main__":
    main()
