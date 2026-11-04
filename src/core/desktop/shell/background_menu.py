"""通过当前用户的 Windows Shell 注册桌面空白处菜单。"""

import subprocess
import sys
from pathlib import Path


class DesktopBackgroundMenu:
    root = r"Software\Classes\DesktopBackground\Shell"
    verbs = (("YASBYike.NewBox", "新建盒子", "new-box"), ("YASBYike.Arrange", "整理桌面", "arrange"))

    @classmethod
    def commands(cls):
        executable = Path(sys.executable)
        arguments = [str(executable)] if getattr(sys, "frozen", False) else [
            str(executable.with_name("pythonw.exe")), str(Path(__file__).resolve().parents[3] / "main.py")]
        return [subprocess.list2cmdline([*arguments, "--desktop-action", action])
                for _verb, _label, action in cls.verbs]
