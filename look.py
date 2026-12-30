"""How the windows look: calm, with one colour. On Milnux that's the colour of the
desktop; elsewhere it's what the desktop uses for selected things."""
import subprocess

from PyQt6.QtGui import QPalette

MILNUX = {"Turquoise": "#0b7a75", "Blue": "#2468c8", "Violet": "#7250cc",
          "Rose": "#c03470", "Orange": "#b6560f", "Green": "#2f7d3c"}


def accent(palette):
    try:
        theme = subprocess.run(["gsettings", "get", "org.cinnamon.desktop.interface", "gtk-theme"],
                               capture_output=True, text=True, timeout=5).stdout.strip(" '\n")
    except (OSError, subprocess.TimeoutExpired):
        theme = ""
    parts = theme.split("-")
    if parts[0] == "Milnux" and len(parts) > 1 and parts[1] in MILNUX:
        return MILNUX[parts[1]]
    return palette.color(QPalette.ColorRole.Highlight).name()


def apply(window):
    palette = window.palette()
    dark = palette.color(QPalette.ColorRole.Window).lightness() < 128
    colour = accent(palette)
    text = palette.color(QPalette.ColorRole.WindowText).name()
    card = "rgba(255,255,255,18)" if dark else "rgba(0,0,0,11)"
    soft = "rgba(255,255,255,165)" if dark else "rgba(0,0,0,160)"
    line = "rgba(255,255,255,45)" if dark else "rgba(0,0,0,38)"
    window.setStyleSheet(f"""
        QLabel {{ background: transparent; }}
        QLabel#title {{ font-size: 21px; font-weight: 700; }}
        QLabel#heading {{ font-size: 15px; font-weight: 600; margin-top: 6px; }}
        QLabel#soft {{ color: {soft}; }}
        QFrame#card {{ background: {card}; border-radius: 10px; }}
        QPushButton {{ color: {text}; background: {card}; border: 1px solid {line}; border-radius: 8px;
                       padding: 7px 16px; }}
        QPushButton:hover {{ background: {line}; }}
        QPushButton:focus {{ border: 1px solid {colour}; }}
        QPushButton:disabled {{ color: {soft}; }}
        QPushButton:flat {{ background: transparent; border: none; padding: 6px 2px; text-decoration: underline; }}
        QPushButton#main {{ background: {colour}; color: white; border: 1px solid {colour}; font-weight: 600; }}
        QPushButton#main:disabled {{ background: {card}; color: {soft}; border: 1px solid {line}; }}
        QProgressBar {{ background: {line}; border: none; border-radius: 4px; max-height: 8px; min-height: 8px; }}
        QProgressBar::chunk {{ background: {colour}; border-radius: 4px; }}
    """)
