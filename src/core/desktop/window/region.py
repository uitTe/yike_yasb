"""通过 GDI 区域限定跨进程真实输入范围。"""

from core.desktop.shell.identity import checked
from core.utils.win32.bindings.gdi32 import gdi32
from core.utils.win32.bindings.user32 import user32


def apply_region(hwnd: int, rectangles, ratio: float, *, full_size=None) -> None:
    combined = 0
    try:
        if full_size is not None:
            combined = gdi32.CreateRectRgn(0, 0, round(full_size.width() * ratio), round(full_size.height() * ratio))
            checked(combined)
        else:
            for rect, radius in rectangles:
                left, top = round(rect.x() * ratio), round(rect.y() * ratio)
                right, bottom = round((rect.x() + rect.width()) * ratio), round((rect.y() + rect.height()) * ratio)
                region = gdi32.CreateRoundRectRgn(left, top, right + 1, bottom + 1, round(radius * ratio) * 2,
                                                 round(radius * ratio) * 2)
                checked(region)
                if not combined:
                    combined = region
                else:
                    try:
                        checked(gdi32.CombineRgn(combined, combined, region, 2))
                    finally:
                        checked(gdi32.DeleteObject(region))
            if not combined:
                combined = gdi32.CreateRectRgn(0, 0, 0, 0)
                checked(combined)
        checked(user32.SetWindowRgn(hwnd, combined, True))
        combined = 0
    finally:
        if combined:
            checked(gdi32.DeleteObject(combined))
