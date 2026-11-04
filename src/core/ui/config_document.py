"""配置页面的数据、严格校验与 YAML 保存。"""

from copy import deepcopy
from functools import cache
from importlib import import_module
from importlib.resources import files
from io import StringIO
from pathlib import Path
from pkgutil import iter_modules
from typing import Any, Literal

from pydantic import BaseModel
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from core.config import get_config_path, parse_env
from core.ui.document_version_store import DocumentConflictError, snapshot
from core.validation.bar import BarConfig
from core.validation.config import YasbConfig
from core.validation.desktop import DesktopConfig, validate_runtime
from core.widgets.registry import WIDGET_REGISTRY
from settings import IS_FROZEN

type ConfigPath = tuple[str | int, ...]


@cache
def widget_models() -> dict[str, type[BaseModel]]:
    for group in ("yasb", "komorebi", "glazewm"):
        package = import_module(f"core.widgets.{group}")
        for module in iter_modules(package.__path__, f"{package.__name__}."):
            if not module.ispkg:
                import_module(module.name)
    return {name: widget.validation_schema for name, widget in sorted(WIDGET_REGISTRY.items())}


ConfigChangedError = DocumentConflictError


def validate_config(data: dict[str, Any]) -> None:
    validate_file_structure("config", data)
    validate_runtime(YasbConfig.model_validate(parse_env(deepcopy(data))), DesktopConfig())


def validate_file_structure(kind: Literal["config", "desktop"], data: dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ValueError("配置文件必须包含 YAML 对象。")
    expanded = parse_env(deepcopy(data))
    if kind == "desktop":
        DesktopConfig.model_validate(expanded)
        return
    config = YasbConfig.model_validate(expanded)
    models = widget_models()
    for name, entry in expanded.get("widgets", {}).items():
        if not isinstance(entry, dict) or set(entry) - {"type", "options"}:
            raise ValueError(f"组件 {name} 需要 type 和 options 配置。")
        widget_type = entry.get("type")
        if widget_type not in models:
            raise ValueError(f"组件 {name} 的类型无效：{widget_type}")
        try:
            models[widget_type].model_validate(entry.get("options", {}))
        except ValueError as error:
            raise ValueError(f"组件 {name}：\n{error}") from error
    references = []
    for name, bar in config.bars.items():
        for side in ("left", "center", "right"):
            references.append((f"{name}.{side}", getattr(bar.widgets, side)))
    groups = {}
    for name, entry in expanded.get("widgets", {}).items():
        if entry["type"] == "yasb.grouper.GrouperWidget":
            groups[name] = entry.get("options", {}).get("widgets", [])
            references.append((name, groups[name]))
    for name, names in references:
        missing = set(names) - set(config.widgets)
        if missing:
            raise ValueError(f"{name} 引用了不存在的组件：{', '.join(sorted(missing))}")

    def visit(name: str, parents: set[str]) -> None:
        if name in parents:
            raise ValueError(f"组件分组存在循环引用：{name}")
        for child in groups.get(name, []):
            visit(child, parents | {name})

    for name in groups:
        visit(name, set())


class ConfigDocument:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path is not None else Path(get_config_path())
        self.kind: Literal["config", "desktop"] = "desktop" if self.path.name == "desktop.yaml" else "config"
        if self.path.name not in ("config.yaml", "desktop.yaml"):
            raise ValueError("正式配置文档名称必须为 config.yaml 或 desktop.yaml。")
        self.yaml = YAML(typ="rt", pure=True)
        self.yaml.preserve_quotes = True
        self.yaml.width = 4096
        self.yaml.indent(mapping=2, sequence=4, offset=2)
        self.reload()

    def reload(self) -> None:
        from core.ui.config_transaction import ConfigTransaction
        from core.ui.config_worker import run_config_action

        committed = run_config_action(lambda: ConfigTransaction(self.path.parent).read())
        self.baseline = committed.snapshots()
        original_bytes = self.baseline[self.path.name].content
        if original_bytes is None:
            if self.kind == "config":
                raise FileNotFoundError(self.path)
            original_bytes = self._default_desktop_bytes()
        data = self.yaml.load(original_bytes.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("配置文件必须包含 YAML 对象。")
        validate_file_structure(self.kind, data)
        self.original_bytes = original_bytes
        self.yaml.line_break = "\r\n" if b"\r\n" in original_bytes else "\n"
        self.data = data
        self.original = deepcopy(data)

    @property
    def dirty(self) -> bool:
        return self.data != self.original

    def value(self, path: ConfigPath, default: Any = None) -> Any:
        current = self.data
        for key in path:
            if isinstance(current, dict) and key not in current:
                return deepcopy(default)
            current = current[key]
        return current

    def assign(self, path: ConfigPath, value: Any) -> None:
        if not path:
            raise ValueError("不能替换配置根对象。")
        target = self.data
        for key in path[:-1]:
            if isinstance(target, dict) and key not in target:
                target[key] = CommentedMap()
            target = target[key]
        target[path[-1]] = deepcopy(value)

    def restore_defaults(self) -> None:
        """将独立默认模板载入编辑内容，保存前保持配置文件不变。"""
        name = "desktop.yaml" if self.kind == "desktop" else "config.yaml"
        template = (files("core").joinpath(f"default_{name}") if IS_FROZEN
                    else Path(__file__).resolve().parents[2] / "defaults" / name)
        data = self.yaml.load(template.read_text(encoding="utf-8"))
        validate_file_structure(self.kind, data)
        self.data = data

    def exists(self, path: ConfigPath) -> bool:
        current = self.data
        for key in path:
            if isinstance(current, dict) and key not in current:
                return False
            if isinstance(current, list) and (not isinstance(key, int) or key >= len(current)):
                return False
            current = current[key]
        return True

    def schema(self, path: ConfigPath) -> dict[str, Any]:
        if self.kind == "desktop":
            return DesktopConfig.model_json_schema()
        if not path:
            schema = YasbConfig.model_json_schema()
            schema["properties"] = {k: v for k, v in schema["properties"].items() if k not in ("bars", "widgets")}
            return schema
        if path[0] == "bars":
            return BarConfig.model_json_schema()
        return widget_models()[self.value(path)["type"]].model_json_schema()

    def add(self, category: str, name: str, widget_type: str | None = None) -> ConfigPath:
        name = name.strip()
        if not name or name in self.data.get(category, {}):
            raise ValueError("名称不能为空，也不能与已有名称重复。")
        if category == "bars":
            value = BarConfig().model_dump(mode="json")
        else:
            if widget_type not in widget_models():
                raise ValueError("请选择组件类型。")
            value = {"type": widget_type, "options": {}}
        self.assign((category, name), value)
        return (category, name)

    def _references(self):
        for bar in self.data.get("bars", {}).values():
            for side in ("left", "center", "right"):
                if side in bar.get("widgets", {}):
                    yield bar["widgets"][side]
        for widget in self.data.get("widgets", {}).values():
            if widget["type"] == "yasb.grouper.GrouperWidget":
                options = widget.get("options", {})
                if "widgets" in options:
                    yield options["widgets"]
                if "exclude_widgets" in options.get("collapse_options", {}):
                    yield options["collapse_options"]["exclude_widgets"]

    def rename(self, path: ConfigPath, name: str) -> ConfigPath:
        name = name.strip()
        mapping = self.data[path[0]]
        old = path[1]
        if not name or (name != old and name in mapping):
            raise ValueError("名称不能为空，也不能与已有名称重复。")
        if name == old:
            return path
        index = list(mapping).index(old)
        value = mapping.pop(old)
        if isinstance(mapping, CommentedMap):
            mapping.insert(index, name, value)
            if old in mapping.ca.items:
                mapping.ca.items[name] = mapping.ca.items.pop(old)
        else:
            mapping[name] = value
        if path[0] == "widgets":
            for items in self._references():
                for index, item in enumerate(items):
                    if item == old:
                        items[index] = name
        return (path[0], name)

    def remove(self, path: ConfigPath) -> None:
        if path[0] == "bars":
            candidate = deepcopy(self.data)
            del candidate[path[0]][path[1]]
            self._validate_pair(candidate)
        if path[0] == "widgets":
            for items in self._references():
                items[:] = [item for item in items if item != path[1]]
        del self.data[path[0]][path[1]]

    def draft_bytes(self) -> bytes:
        if not self.dirty:
            return self.original_bytes
        stream = StringIO()
        self.yaml.dump(self.data, stream)
        return stream.getvalue().encode('utf-8')

    def save(self, *, companion=None, resolve: bool = False, resolution_baseline=None,
             resolution_transactions: tuple[str, ...] = ()) -> None:
        from core.ui.config_transaction import ConfigTransaction
        from core.ui.config_worker import run_config_action

        if getattr(self, "_saving", False):
            raise RuntimeError("当前配置文档正在保存。")
        validate_file_structure(self.kind, self.data)
        if resolve and resolution_baseline is None:
            raise ValueError('请先查看当前磁盘版本，再确认保留的编辑内容。')
        if companion is not None:
            if companion.path.parent != self.path.parent or companion.kind == self.kind:
                raise ValueError('联合保存需要同目录内的两份不同配置文档。')
            validate_file_structure(companion.kind, companion.data)
            if companion.baseline != self.baseline and not resolve:
                raise ConfigChangedError('两份编辑内容的磁盘基线已经不同，请选择需要保留的版本。')
        if not resolve:
            for name, baseline in self.baseline.items():
                if snapshot(self.path.parent / name, allow_absent=True) != baseline:
                    raise ConfigChangedError("配置文件已被其他程序修改，请重新读取后再编辑。")
        if not self.dirty and (companion is None or not companion.dirty) and not resolve:
            return
        saved_data = deepcopy(self.data)
        encoded = self.draft_bytes()
        documents = {name: value.content for name, value in self.baseline.items()}
        if documents["desktop.yaml"] is None:
            documents["desktop.yaml"] = self._default_desktop_bytes()
        documents[self.path.name] = encoded
        if companion is not None:
            documents[companion.path.name] = companion.draft_bytes()
        self._saving = True
        try:
            def commit():
                transaction = ConfigTransaction(self.path.parent)
                if resolve:
                    return transaction.resolve(documents, resolution_baseline, resolution_transactions)
                return transaction.save(documents, self.baseline)

            result = run_config_action(commit)
        finally:
            self._saving = False
        self.last_commit = result
        self.baseline = result.snapshots()
        self.original_bytes = encoded
        self.original = saved_data
        if companion is not None:
            companion.last_commit = result
            companion.baseline = result.snapshots()
            companion.original_bytes = documents[companion.path.name]
            companion.original = deepcopy(companion.data)

    @staticmethod
    def _default_desktop_bytes() -> bytes:
        stream = StringIO()
        YAML(typ="safe", pure=True).dump(DesktopConfig().model_dump(mode="json"), stream)
        return stream.getvalue().encode("utf-8")

    def _validate_pair(self, data: dict[str, Any]) -> None:
        companion = self.baseline["desktop.yaml" if self.kind == "config" else "config.yaml"].content
        if self.kind == "config":
            desktop = DesktopConfig.model_validate(parse_env(self.yaml.load(companion.decode())) if companion else {})
            validate_runtime(YasbConfig.model_validate(parse_env(deepcopy(data))), desktop)
        else:
            if companion is None:
                raise ValueError("主配置文档缺失。")
            validate_runtime(YasbConfig.model_validate(parse_env(self.yaml.load(companion.decode()))),
                             DesktopConfig.model_validate(parse_env(deepcopy(data))))
