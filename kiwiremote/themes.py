# SPDX-License-Identifier: GPL-3.0-or-later
"""Colour themes: QPalette colours on the Fusion style, plus the few stylesheet
rules the window needs (Connect, Record, disabled controls, subtle text).

Shared in spirit with Icom Remote Next, so the two apps look alike: the same
scheme list and the same palette-not-stylesheet approach. Colour values come
from each scheme's published palette.

"system" is not a theme here: the GUI resolves it to "light" or "dark" from
the OS appearance.
"""

from dataclasses import dataclass

from PySide6.QtGui import QColor, QPalette


@dataclass(frozen=True)
class Theme:
    label: str
    dark: bool
    window: str        # window background
    base: str          # text fields, lists
    alt: str           # alternate rows, disabled button background
    button: str
    text: str
    subtext: str       # placeholder, hints and disabled text
    mid: str           # borders
    accent: str        # selection, checked buttons, Connect
    accent_text: str   # text on the accent colour
    red: str           # recording active, errors


THEMES = {
    "light": Theme("Light", False, "#f6f7f9", "#ffffff", "#eef2f7", "#ffffff", "#172334",
                   "#64748b", "#cbd3df", "#2563eb", "#ffffff", "#b42332"),
    "dark": Theme("Dark", True, "#181d25", "#0f172a", "#1e293b", "#1e293b", "#e2e8f0",
                  "#94a3b8", "#334155", "#3b82f6", "#ffffff", "#b42332"),
    "github_light": Theme("GitHub Light", False, "#f6f8fa", "#ffffff", "#eaeef2", "#f6f8fa",
                          "#1f2328", "#656d76", "#d0d7de", "#0969da", "#ffffff", "#cf222e"),
    "github_dark": Theme("GitHub Dark", True, "#161b22", "#0d1117", "#21262d", "#21262d",
                         "#e6edf3", "#7d8590", "#30363d", "#2f81f7", "#ffffff", "#da3633"),
    "catppuccin_latte": Theme("Catppuccin Latte", False, "#e6e9ef", "#eff1f5", "#dce0e8",
                              "#eff1f5", "#4c4f69", "#6c6f85", "#bcc0cc", "#1e66f5",
                              "#eff1f5", "#d20f39"),
    "catppuccin_mocha": Theme("Catppuccin Mocha", True, "#181825", "#1e1e2e", "#313244",
                              "#313244", "#cdd6f4", "#a6adc8", "#45475a", "#89b4fa",
                              "#11111b", "#e64553"),
    "nord": Theme("Nord", True, "#2e3440", "#3b4252", "#434c5e", "#434c5e", "#eceff4",
                  "#9aa5b8", "#4c566a", "#88c0d0", "#2e3440", "#bf616a"),
    "dracula": Theme("Dracula", True, "#21222c", "#282a36", "#343746", "#343746", "#f8f8f2",
                     "#a3a7c2", "#44475a", "#bd93f9", "#21222c", "#e0475b"),
    "one_dark": Theme("One Dark", True, "#21252b", "#282c34", "#2c313a", "#2c313a", "#abb2bf",
                      "#7f848e", "#3e4451", "#61afef", "#21252b", "#e06c75"),
    "monokai": Theme("Monokai", True, "#1e1f1c", "#272822", "#3e3d32", "#3e3d32", "#f8f8f2",
                     "#a59f85", "#49483e", "#a6e22e", "#272822", "#f92672"),
}

# Selector order: System first, then the plain pair, then named schemes.
CHOICES = ("system",) + tuple(THEMES)
# The desktop app starts in light mode until the user picks something else.
DEFAULT = "system"


def _rgba(hex_color, alpha):
    c = QColor(hex_color)
    return "rgba(%d, %d, %d, %d)" % (c.red(), c.green(), c.blue(), alpha)


def palette(theme):
    p = QPalette()
    for role, color in (
        (QPalette.Window, theme.window), (QPalette.WindowText, theme.text),
        (QPalette.Base, theme.base), (QPalette.AlternateBase, theme.alt),
        (QPalette.Text, theme.text), (QPalette.Button, theme.button),
        (QPalette.ButtonText, theme.text), (QPalette.ToolTipBase, theme.alt),
        (QPalette.ToolTipText, theme.text), (QPalette.Highlight, theme.accent),
        (QPalette.HighlightedText, theme.accent_text), (QPalette.Mid, theme.mid),
        (QPalette.Light, theme.alt if theme.dark else "#ffffff"),
        (QPalette.Dark, theme.base if theme.dark else QColor(theme.mid).darker(130).name()),
        (QPalette.PlaceholderText, theme.subtext), (QPalette.Link, theme.accent),
    ):
        p.setColor(role, QColor(color))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(theme.subtext))
    return p


def stylesheet(theme):
    btn_border = QColor(theme.mid).lighter(125).name() if theme.dark else QColor(theme.mid).darker(115).name()
    btn_hover = QColor(theme.button).lighter(118).name() if theme.dark else QColor(theme.button).darker(106).name()
    btn_pressed = QColor(theme.button).darker(115).name() if theme.dark else QColor(theme.button).darker(112).name()
    btn_disabled_bg = theme.base if theme.dark else theme.alt
    tab_bg = theme.base if theme.dark else theme.alt
    return """
        QTabWidget::pane { background: %(window)s; border: 1px solid %(mid)s;
                           border-radius: 4px; top: -1px; }
        QTabBar::tab { background: %(tab_bg)s; color: %(subtext)s;
                       border: 1px solid %(mid)s; border-bottom: none;
                       border-top-left-radius: 4px; border-top-right-radius: 4px;
                       padding: 5px 11px; margin-right: 2px; }
        QTabBar::tab:selected { background: %(window)s; color: %(text)s;
                                border-color: %(btn_border)s; font-weight: 600; }
        QTabBar::tab:hover:!selected { background: %(button)s; color: %(text)s; }
        QGroupBox { font-weight: 600; border: 1px solid %(btn_border)s;
                    border-radius: 6px; margin-top: 9px; padding: 10px 8px 6px;
                    background: %(window)s; }
        QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; }
        QGroupBox#waterfallBox { margin-top: 0; padding: 6px 8px 6px; }
        QCheckBox#waterfallToggle { font-weight: 600; }
        QPushButton { background: %(button)s; color: %(text)s;
                      border: 1px solid %(btn_border)s; border-radius: 4px;
                      min-height: 22px; padding: 2px 9px; }
        QPushButton:hover { background: %(btn_hover)s; border-color: %(accent)s; }
        QPushButton:pressed { background: %(btn_pressed)s; }
        QToolButton#levelsButton { background: %(button)s; color: %(text)s;
                                   border: 1px solid %(btn_border)s; border-radius: 4px;
                                   min-height: 22px; padding: 2px 20px 2px 9px; }
        QToolButton#levelsButton:hover { background: %(btn_hover)s; border-color: %(accent)s; }
        QToolButton#levelsButton:pressed { background: %(btn_pressed)s; }
        QToolButton#levelsButton::menu-indicator { subcontrol-position: right center; right: 6px; }
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { min-height: 22px; }
        QProgressBar { border: 1px solid %(btn_border)s; border-radius: 4px;
                       background: %(base)s; color: %(text)s; text-align: center; }
        QProgressBar::chunk { background: %(accent)s; border-radius: 3px; }
        QPushButton:checked { background: %(checked)s; color: %(text)s;
                              border: 2px solid %(accent)s; border-radius: 4px;
                              font-weight: 600; }
        QPushButton#connectAction { background: %(accent)s; color: %(accent_text)s;
                                    border: 1px solid %(accent)s; border-radius: 4px;
                                    font-weight: 600; }
        QPushButton#connectAction:hover { background: %(accent_hover)s; }
        QPushButton#recordAction:checked {
            background: %(red)s; color: white; border: 2px solid %(red)s;
            border-radius: 4px; font-weight: 600; }
        QLabel#subtleText { color: %(subtext)s; }
        QLabel#errorText { color: %(red)s; }
        QPushButton:disabled, QToolButton#levelsButton:disabled {
            color: %(subtext)s; background: %(btn_disabled_bg)s;
            border: 1px solid %(mid)s; border-radius: 4px; }
    """ % {
        "window": theme.window, "base": theme.base, "button": theme.button,
        "tab_bg": tab_bg, "btn_border": btn_border, "btn_hover": btn_hover,
        "btn_pressed": btn_pressed, "btn_disabled_bg": btn_disabled_bg,
        "checked": _rgba(theme.accent, 95 if theme.dark else 55), "text": theme.text,
        "accent": theme.accent, "accent_text": theme.accent_text,
        "accent_hover": _rgba(theme.accent, 220), "red": theme.red,
        "subtext": theme.subtext, "alt": theme.alt, "mid": theme.mid,
    }
