"""Colors and sizes shared by all views."""

BG = "#0d1117"
PANEL = "#161b22"
PANEL_ALT = "#1c2230"
BORDER = "#2a3140"
TEXT = "#e6edf3"
MUTED = "#8b949e"
ACCENT = "#3ddc97"
ADD_BG = "#12301f"
DEL_BG = "#3a1a1e"
ADD_FG = "#56d364"
DEL_FG = "#ff7b72"
SELECT_BG = "#1f2b3d"

# One color per lane; lanes wrap around when there are more branches than colors.
LANE_COLORS = ["#3ddc97", "#58a6ff", "#d2a8ff", "#ffa657", "#ff7b72", "#f2cc60", "#79c0ff", "#ff9bce"]

ROW_HEIGHT = 34
LANE_WIDTH = 16
MONO = "monospace"


def lane_color(lane: int) -> str:
    return LANE_COLORS[lane % len(LANE_COLORS)]
