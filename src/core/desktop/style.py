"""桌面盒子的颜色与圆角样式。"""

BOX_BACKGROUND = "#1a202c"
BOX_BACKGROUND_OPACITY = 0.65
BOX_FOREGROUND = "#edf2fa"
BOX_CORNER_RADIUS = 12

DESKTOP_STYLES = """
.card { background-color: @background; color: @foreground;
        border: 1px solid rgba(166, 184, 212, 95); border-radius: @radiuspx; }
.card.editing { border: 2px solid #82aaff; }
.card .zone-title { color: #edf2fa; font-size: 13px; font-weight: 600; background: transparent; border: none; }
.card QScrollArea, .card QScrollArea > QWidget > QWidget { background: transparent; border: none; }
.card .icon-grid { background: transparent; border: none; color: #edf2fa; }
.card .icon-grid::item { padding: 6px; border-radius: 6px; }
.card .icon-grid::item:hover { background-color: rgba(130, 170, 255, 35); }
.card .icon-grid::item:selected { background-color: rgba(130, 170, 255, 70); }
.card .zone-empty { color: #a9b6ca; background: transparent; border: none; }
.desktop-entry-bar { background: rgba(26, 32, 44, 245); border: 1px solid #7183a2; border-radius: 10px; }
.desktop-entry-bar QPushButton { color: #edf2fa; padding: 8px; }
""".replace("@background", BOX_BACKGROUND).replace("@foreground", BOX_FOREGROUND).replace("@radius", str(BOX_CORNER_RADIUS))
