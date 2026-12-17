"""Managed Herdr layout sections."""

import json
import os
import re
import tempfile
import tomllib
from pathlib import Path

from sidebar_rows import BOLD_FOR_LEADS, FADED, GLYPHS, SWATCHES, stripe

TAB_COMMAND = 'cat "$HOME/.claude/sidebar${HERDR_SESSION:+-$HERDR_SESSION}.txt"'
COLOURS = {
    "working": "#c78b1f",
    "done": "#4c9a5a",
    "blocked": "#de8d39",
    "fresh": "#8c8e9c",
    "idle": "#868c99",
    "stale": "#707784",
    "unknown": "#888888",
}


def cell(name, colour, bold=False):
    weight = ", bold = true" if bold else ""
    return f'{{token = "$side_{name}", fg = "{colour}"{weight}}}'


def layout(theme):
    band_rules = ", ".join(
        f'{{equals = "{stripe(name, worker)}", fg = "{colour}"}}'
        for name, colour in SWATCHES.items()
        for worker in (False, True)
    )
    band = f'{{token = "$side_band", rules = [{band_rules}]}}'

    titles = [
        cell(name, colour, name not in BOLD_FOR_LEADS)
        for name, colour in COLOURS.items()
    ]
    titles.extend(cell("lead_" + name, COLOURS[name], True) for name in BOLD_FOR_LEADS)
    faded = [cell(name + "_icon", COLOURS[name]) for name in FADED]
    brands = {
        "claude": "#d97757",
        "gemini": "#4285f4",
        "pi": "#ac84db",
    }
    if theme != "System":
        ink = "#000000" if theme == "Light" else "#e9e9f0"
        brands.update(gpt=ink, agy=ink)
    rules = ", ".join(
        f'{{equals = "{symbol}", fg = "{hex_code}"}}'
        for name, hex_code in brands.items()
        for symbol in (GLYPHS[name], "Codex" if name == "gpt" else name.title())
    )
    icon = f'{{token = "$side_icon", rules = [{rules}]}}'
    icons = ", ".join([icon, *faded])
    row = ", ".join([band, icons, *titles])
    return f"""[ui.sidebar.agents]
row_gap = 0
rows = [
  [{{token = "$side_group", bold = true}}],
  [{row}],
  ["$side_gap"],
]

[ui.sidebar.spaces]
rows = [["state_icon", "workspace", {icons}], ["branch", "git_status"]]"""


def block(name, body):
    return f"# >>> combinaut.agents {name}\n{body}\n# <<< combinaut.agents {name}\n"


def strip_blocks(text):
    for name in ("rows", "tabs", "theme", "palette"):
        start, end = f"# >>> combinaut.agents {name}", f"# <<< combinaut.agents {name}"
        if start not in text and end not in text:
            continue
        if (
            text.count(start) != 1
            or text.count(end) != 1
            or text.index(start) > text.index(end)
        ):
            raise ValueError(f"Invalid sidebar markers for {name}")
        text = re.sub(
            f"^{re.escape(start)}$.*?^{re.escape(end)}$\\n?",
            "",
            text,
            flags=re.M | re.S,
        )
    return text


def insert(text, table, section):
    header = re.search(rf"^\s*\[{table}\][^\n]*\n", text, re.M)
    if header:
        return text[: header.end()] + section + text[header.end() :]
    return text + f"[{table}]\n" + section


def background(theme, palette):
    dark, selected = {"Plum": ("#291b47", "#483b70"), "Slate": ("#172032", "#354569")}[
        palette
    ]
    light = 'sidebar_bg = "#f9f5d7"\nactive_row_bg = "#ddd8f4"'
    night = f'sidebar_bg = "{dark}"\nactive_row_bg = "{selected}"'
    if theme == "System":
        return (
            f'[theme.custom.dark]\n{night}\noverlay0 = "#d8d5eb"\noverlay1 = "#d8d5eb"\n'
            f'[theme.custom.light]\n{light}\noverlay0 = "#44415a"\noverlay1 = "#44415a"'
        )
    return "[theme.custom]\n" + (light if theme == "Light" else night)


def render(text, theme, palette="Plum"):
    text = strip_blocks(text)
    data = tomllib.loads(text)
    if text and not text.endswith("\n"):
        text += "\n"
    ui = data.get("ui", {})
    if "tab_bar_right" not in ui:
        entry = f'tab_bar_right = [{{type = "command", command = {json.dumps(TAB_COMMAND)}, interval_seconds = 3, timeout_seconds = 2}}]'
        text = insert(text, "ui", block("tabs", entry))
    owned = data.get("theme", {})
    if "auto_switch" not in owned and "name" not in owned:
        choice = {
            "System": "auto_switch = true",
            "Light": 'name = "gruvbox-light"',
            "Dark": 'name = "gruvbox"',
        }
        text = insert(text, "theme", block("theme", choice[theme]))
        if "custom" not in owned and palette != "Herdr":
            text += block("palette", background(theme, palette))
    if not any(key in ui.get("sidebar", {}) for key in ("agents", "spaces")):
        text += block("rows", layout(theme))
    tomllib.loads(text)
    return text


def configure(options):
    root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    path = (root / "herdr/config.toml").resolve()
    old = path.read_bytes() if path.exists() else b""
    newline = "\r\n" if b"\r\n" in old else "\n"
    new = (
        render(old.decode().replace("\r\n", "\n"), options["theme"], options["palette"])
        .replace("\n", newline)
        .encode()
    )
    if old == new:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(new)
            stream.flush()
            if path.exists():
                tmp.chmod(path.stat().st_mode & 0o777)
            if (path.read_bytes() if path.exists() else b"") != old:
                raise RuntimeError("Herdr configuration changed. Retry.")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    return True
