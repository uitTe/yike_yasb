"""运行实际冻结程序，核对原生内容窗口、按键和完整重载。"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import win32gui
from desktop_background_probe import sample_background, verify_background
from desktop_native_windows import desktop_windows
from explorer_desktop import ExplorerDesktop
from win32com.client import Dispatch

from cli import CLIHandler
from core.desktop.layout.state import BoxLayoutState
from core.desktop.organizer import DesktopOrganizer
from core.desktop.restart_supervisor import RestartRecord
from core.desktop.tidy.index import read_desktop_items


def wait_for(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.05)
    raise TimeoutError("冻结程序尚未满足检查条件。")


def inspect_windows(pid):
    hosts, _cards, views = desktop_windows(pid)
    return hosts, views


artifact, root = Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve()
root.mkdir(parents=True, exist_ok=True)
config, data = root / "config", root / "data"
config.mkdir()
data.mkdir()
if len(sys.argv) > 3:
    (data / "boxes.json").write_bytes(Path(sys.argv[3]).read_bytes())
(config / "config.yaml").write_text("bars: {}\nwidgets: {}\nwatch_config: false\nwatch_stylesheet: false\n"
                                    "show_systray: true\nsystem_colors: false\nwindow_animations: false\n", encoding="utf-8")
(config / "desktop.yaml").write_text("enabled: true\n", encoding="utf-8")
(config / "styles.css").write_text(".card { color: #dde8ff; }\n", encoding="utf-8")
variables = {**os.environ, "YASB_CONFIG_DIRECTORY": str(config), "YASB_DESKTOP_DATA_DIRECTORY": str(data)}
client = CLIHandler()
current = None
explorer = ExplorerDesktop()
original_desktop = explorer.snapshot()
original_items = read_desktop_items()


def verify_projection():
    state = BoxLayoutState.model_validate_json((data / "boxes.json").read_bytes())
    expected = {item.parsing_name.casefold() for item in original_items if not DesktopOrganizer.destination(item, state)}
    current = explorer.snapshot()
    assert {key: value for key, value in current.items() if key != "positions"} == {
        key: value for key, value in original_desktop.items() if key != "positions"}
    assert current["positions"] == {name: position for name, position in original_desktop["positions"].items() if name in expected}
    return len(expected)

desktop_shell = Dispatch("Shell.Application")
desktop_shell.MinimizeAll()
time.sleep(0.3)
wallpaper_before = sample_background()
desktop_shell.UndoMinimizeAll()
with (root / "process.log").open("wb") as output:
    process = subprocess.Popen([str(artifact / "yasb.exe")], env=variables, stdout=output, stderr=output,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        log = config / "yasb.log"
        wait_for(lambda: log.exists() and "桌面整理已就绪" in log.read_text(encoding="utf-8"))
        instances = [item for item in psutil.process_iter(["exe"]) if item.info["exe"]
                     and Path(item.info["exe"]) == artifact / "yasb.exe"]
        assert len(instances) == 1
        current = instances[0]
        hosts, views = inspect_windows(current.pid)
        assert hosts and views
        visible_count = verify_projection()
        wait_for(lambda: sum(win32gui.SendMessage(win32gui.FindWindowEx(view, 0, "SysListView32", None), 0x1004)
                              for view in views) + visible_count == len(original_items))
        for view in views:
            for key in (0x27, 0x25, 0x09, 0x1B):
                win32gui.PostMessage(view, 0x100, key, 0)
                win32gui.PostMessage(view, 0x101, key, 0)
        baseline = (data / "boxes.json").read_bytes()
        reloaded = subprocess.run([str(artifact / "yasbc.exe"), "reload", "--wait", "--timeout", "45"],
                                  env=variables, capture_output=True, text=True, encoding="utf-8", timeout=55,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        assert reloaded.returncode == 0, (reloaded.stdout, reloaded.stderr)
        records = list((data / "restart").glob("*/record.json"))
        assert len(records) == 1
        record = RestartRecord.model_validate_json(records[0].read_bytes())
        ready = {"ticket_id": record.ticket_id, "phase": record.phase}
        assert ready["phase"] == "ready"
        assert record.new is not None and all(record.cleanup.values())
        current = psutil.Process(record.new.pid)
        assert process.wait(timeout=15) == 0
        assert (data / "boxes.json").read_bytes() == baseline
        new_hosts, new_views = inspect_windows(current.pid)
        assert len(new_hosts) == len(hosts) and len(new_views) == len(views)
        assert verify_projection() == visible_count
        desktop_shell.MinimizeAll()
        try:
            time.sleep(0.5)
            wallpaper = sample_background()
        finally:
            desktop_shell.UndoMinimizeAll()
        wallpaper_matches = verify_background(wallpaper_before, wallpaper)
        result = {"frozen": True, "hosts": len(hosts), "views": len(views), "native_keyboard": True,
                  "reload": ready, "layout_preserved": True, "cleanup": record.cleanup,
                  "native_desktop_items": len(original_desktop["positions"]), "seeded_user_layout": len(sys.argv) > 3,
                  "outside_items": visible_count, "boxed_items_excluded": len(original_items) - visible_count,
                  "wallpaper_matches": wallpaper_matches}
    finally:
        if process.poll() is None or current is not None and current.is_running():
            stopped = client.send_command_to_application("stop")
            assert stopped and not stopped.get("error"), stopped
            if current is not None:
                assert current.wait(timeout=15) == 0
            else:
                assert process.wait(timeout=15) == 0
        assert explorer.snapshot() == original_desktop
(root / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(result, ensure_ascii=False))
