"""桌面项目到固定盒子的显示分组。"""

from core.desktop.models import BoxCategory, ShellDesktopItem
from core.desktop.tidy.rules import category_for


def group_items(items: tuple[ShellDesktopItem, ...]) -> tuple[tuple[BoxCategory, tuple[ShellDesktopItem, ...]], ...]:
    groups = {category: [] for category in BoxCategory}
    for item in sorted(items, key=lambda value: (value.name.casefold(), value.name, value.parsing_name)):
        groups[category_for(item)].append(item)
    return tuple((category, tuple(values)) for category, values in groups.items() if values)
