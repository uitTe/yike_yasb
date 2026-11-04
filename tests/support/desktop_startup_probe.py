"""在实际 qasync 事件循环中验证联合配置读取。"""

import asyncio
import json

import qasync
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication

from core.config import get_runtime_config_async
from core.validation.desktop import validate_runtime

app = QApplication([])
loop = qasync.QEventLoop(app)


async def verify():
    count = 0
    done = asyncio.Event()

    async def heartbeat():
        nonlocal count
        while not done.is_set():
            count += 1
            await asyncio.sleep(0.001)

    task = asyncio.create_task(heartbeat())
    config, desktop = await get_runtime_config_async()
    done.set()
    await task
    validate_runtime(config, desktop)
    assert count > 0
    print(json.dumps({"joint_config_loaded": True, "event_loop_ticks": count}))


with loop:
    loop.run_until_complete(verify())
sip.delete(app)
