"""使用独立配置运行实际主程序、CLI 和重载监督。"""

import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest
import win32file
import win32gui
import win32pipe
import win32process
import yaml

from cli import CLIHandler
from core.cli.pipe import LOG_SERVER_PIPE_NAME
from core.desktop.restart_supervisor import load_record
from core.desktop.runtime import identity_of, owner_alive
from core.utils.win32.bindings.kernel32 import CloseHandle, OpenMutex
from core.utils.win32.constants import SYNCHRONIZE
from core.validation.bar import BarAnimation, BarConfig
from core.validation.config import YasbConfig
from core.validation.desktop import DesktopConfig

pytestmark = pytest.mark.native_host


def wait_until(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.05)
    raise TimeoutError("实际应用状态尚未到达检查条件。")


@pytest.mark.parametrize("mode", ["normal", "hold", "orphan"])
def test_actual_main_cli_reload_and_final_exit_release_all_resources(tmp_path, mode):
    existing = OpenMutex(SYNCHRONIZE, False, "yasb_reborn")
    if existing:
        CloseHandle(existing)
        pytest.skip("已有用户应用持有单实例锁，保留当前会话。")
    config_root, data_root = tmp_path / "config", tmp_path / "data"
    config_root.mkdir()
    bars = {"test": BarConfig(screens=["primary"], animation=BarAnimation(enabled=False))} if mode == "normal" else {}
    config = YasbConfig(bars=bars, widgets={}, watch_config=False, watch_stylesheet=False,
                        show_systray=False, system_colors=False, window_animations=False)
    desktop = DesktopConfig(enabled=True)
    for name, model in (("config.yaml", config), ("desktop.yaml", desktop)):
        (config_root / name).write_text(yaml.safe_dump(model.model_dump(mode="json"), allow_unicode=True), encoding="utf-8")
    (config_root / "styles.css").write_text(".card { color: #dde8ff; }", encoding="utf-8")
    variables = {**os.environ, "YASB_CONFIG_DIRECTORY": str(config_root),
                 "YASB_DESKTOP_DATA_DIRECTORY": str(data_root), "PYTHONDONTWRITEBYTECODE": "1",
                 "YASB_TEST_EXIT_HOLD_SECONDS": "11"}
    client = CLIHandler()
    identities = []
    manual = None
    log_client = None
    with (tmp_path / "main-output.log").open("wb") as output:
        entry = "tests/support/desktop_restart_parent.py" if mode != "normal" else "src/main.py"
        launcher = subprocess.Popen([sys.executable, "-B", entry], env=variables,
                                    stdout=output, stderr=output, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            log = config_root / "yasb.log"
            wait_until(lambda: log.exists() and "桌面整理已就绪" in log.read_text(encoding="utf-8"))
            initial = identity_of(launcher.pid)
            identities.append((initial.pid, initial.created))
            if mode == "normal":
                win32pipe.WaitNamedPipe(LOG_SERVER_PIPE_NAME, 5000)
                log_client = win32file.CreateFile(LOG_SERVER_PIPE_NAME, 0xC0000000, 0, None, 3, 0, None)
            response = client.send_command_to_application("reload")
            assert response is not None and response["error"] is None and response["receipt"] is not None
            receipt = response["receipt"]
            folder = Path(receipt["status_endpoint"]).parent
            if mode == "orphan":
                supervisor = load_record(folder).supervisor
                process = psutil.Process(supervisor.pid)
                process.terminate()
                process.wait(timeout=5)
                with pytest.raises(RuntimeError, match="监督进程"):
                    client.wait_for_reload(receipt, 5)
                assert launcher.wait(timeout=20) == 0
                manual = subprocess.Popen([sys.executable, "-B", "src/main.py"], env=variables,
                                          stdout=output, stderr=output, creationflags=subprocess.CREATE_NO_WINDOW)
                wait_until(lambda: log.read_text(encoding="utf-8").count("桌面整理已就绪") >= 2)
                current = identity_of(manual.pid)
                identities.append((current.pid, current.created))
                process = psutil.Process(current.pid)
                record = load_record(folder)
                assert record.phase == "committed" and record.new is None
            else:
                if mode == "hold":
                    time.sleep(0.15)
                    assert client.send_command_to_application("stop") is None
                    time.sleep(9.95)
                    waiting = load_record(folder)
                    assert waiting.phase == "committed" and waiting.new is None
                    assert owner_alive(waiting.old.pid, waiting.old.created)
                result = client.wait_for_reload(receipt, 40)
                record = load_record(folder)
                assert result["phase"] == "ready" and record.new is not None
                identities.append((record.new.pid, record.new.created))
                process = psutil.Process(record.new.pid)
            assert not owner_alive(record.old.pid, record.old.created)
            assert all(record.cleanup[key] for key in ("layout_saved", "desktop_restored", "hooks_removed",
                                                       "views_released", "index_stopped", "hosts_closed"))
            assert record.config_root == str(config_root) and record.data_root == str(data_root)
            assert launcher.wait(timeout=10) == 0
            if mode == "normal":
                windows = []
                win32gui.EnumWindows(lambda hwnd, _data: windows.append(hwnd)
                    if win32process.GetWindowThreadProcessId(hwnd)[1] == record.new.pid
                    and win32gui.GetWindowText(hwnd) == "YasbBar" else None, None)
                assert len(windows) == 1
                win32gui.PostMessage(windows[0], 0x10, 0, 0)
            else:
                final = client.send_command_to_application("stop")
                assert final is not None and final["error"] is None
            assert process.wait(timeout=15) == 0
            assert (data_root / "boxes.json").is_file()
            assert "程序停止尚未确认" not in log.read_text(encoding="utf-8")
            assert "Exception in thread" not in (tmp_path / "main-output.log").read_text(encoding="utf-8")
            if mode == "orphan":
                assert "未完成重载" in log.read_text(encoding="utf-8") and manual.wait(timeout=10) == 0
        finally:
            if log_client is not None:
                log_client.Close()
            for pid, created in identities:
                if owner_alive(pid, created):
                    client.send_command_to_application("stop")
                    psutil.Process(pid).wait(timeout=15)
            if launcher.poll() is None:
                launcher.wait(timeout=15)
            if manual is not None and manual.poll() is None:
                manual.wait(timeout=15)
