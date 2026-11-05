"""登记实际构建文件、源码和依赖指纹，核对冻结资源。"""

import hashlib
import importlib.metadata
import json
import platform
import subprocess
import sys
import zipfile
from pathlib import Path

project = Path(__file__).resolve().parents[2]
artifact, output = Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve()
if artifact.drive.upper() != 'D:' or output.drive.upper() != 'D:':
    raise ValueError('构建清单必须保存在 D 盘。')


def fingerprint(path):
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return {'path': str(path.relative_to(artifact)), 'bytes': path.stat().st_size, 'sha256': digest}


files = [fingerprint(path) for path in sorted(artifact.rglob('*')) if path.is_file()]
for name in ('yasb.exe', 'yasbc.exe', 'yasb_settings.exe', 'yasb_taskbar.exe',
             'desktop.schema.json', 'schema.json', 'Desktop-Host.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md',
             'YASBDesktopFilter.dll'):
    if not (artifact / name).is_file():
        raise FileNotFoundError(name)
if any(path.suffix == '.log' or 'config_txn' in path.parts for path in (artifact / 'defaults').rglob('*')):
    raise ValueError('构建默认配置包含运行材料。')
with zipfile.ZipFile(artifact / 'lib/library.zip') as archive:
    names = set(archive.namelist())
    for name in ('core/desktop/shell/com_interfaces.pyc', 'core/desktop/shell/view.pyc',
                 'notification_helper.pyc',
                 'core/desktop/shell/native_filter.pyc',
                 'core/desktop/shell/appearance.pyc',
                 'core/desktop/shell/background_menu.pyc',
                 'core/desktop/shell/layout_drop.pyc', 'core/desktop/cards/backdrop.pyc',
                 'core/ui/views/configuration_recovery.pyc', 'core/ui/views/desktop_page.pyc',
                 'core/locales/zh_cn.pyc', 'core/default_desktop.yaml'):
        if name not in names:
            raise ValueError(f'冻结模块或资源缺失：{name}')
    for name in ('core/desktop/guard.pyc', 'core/desktop/actions.pyc', 'core/desktop/cards/widget_card.pyc',
                 'core/desktop/shell/file_ops.pyc', 'core/desktop/tidy/undo.pyc', 'core/ui/views/host_desktop_page.pyc',
                 'core/desktop/icons.pyc', 'core/desktop/window/loose_desktop.pyc',
                 'core/desktop/shell/wallpaper.pyc', 'core/desktop/shell/context_menu.pyc'):
        if name in names:
            raise ValueError(f'构建包含已删除模块：{name}')
source = []
for path in sorted((project / 'src').rglob('*')):
    if path.is_file() and path.suffix in ('.py', '.yaml', '.css', '.cpp', '.h', '.ps1') and not any(
            part in ('config_txn', '__pycache__', 'build', 'dist') or part.endswith('.egg-info') for part in path.parts):
        with path.open('rb') as stream:
            source.append({'path': str(path.relative_to(project)), 'sha256': hashlib.file_digest(stream, 'sha256').hexdigest()})
report = {'project_commit': subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=project, check=True, capture_output=True,
           text=True).stdout.strip(), 'uncommitted_source': True, 'artifact': str(artifact), 'file_count': len(files),
          'bytes': sum(item['bytes'] for item in files), 'files': files, 'source': source,
          'source_digest': hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest(),
          'organizer_modules_checked': True, 'build_optimization': 1, 'windows': platform.platform(),
          'dependencies': {name: importlib.metadata.version(name) for name in
              ('PyQt6', 'pydantic', 'pywin32', 'comtypes', 'cx-Freeze', 'watchdog', 'qasync', 'ruamel.yaml')}}
output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({key: report[key] for key in ('file_count', 'bytes', 'source_digest', 'organizer_modules_checked')}))
