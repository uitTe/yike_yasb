"""让真实旧实例完成清理后继续存活，检查监督的进程等待。"""

import os
import time

from core.log import init_logger
from core.utils.controller import start_cli_server
from core.utils.single_instance import single_instance_lock
from env import load_env, set_font_engine
from main import main

init_logger()
load_env()
set_font_engine()
with single_instance_lock():
    start_cli_server()
    main()
    time.sleep(float(os.environ["YASB_TEST_EXIT_HOLD_SECONDS"]))
