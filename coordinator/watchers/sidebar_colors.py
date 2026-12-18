"""Stable colour assignments for architect groups."""

from collections import Counter

DEFAULT_COLOR = "Teal"
SWATCHES = {
    "Blue": "#4889d4",
    "Violet": "#a56bdb",
    "Ochre": "#b27b36",
    "Green": "#569737",
    "Pink": "#c831c8",
    "Indigo": "#747cdb",
    "Cyan": "#318fa8",
    "Teal": "#23867e",
}


def assign_colors(order, colors, pinned):
    names = list(SWATCHES)
    usage = Counter(colors.values())
    if pinned:
        usage[DEFAULT_COLOR] += 1
    pending = []
    for index, key in enumerate(order):
        if key in colors:
            continue
        preferred = names[index % len(names)]
        if usage[preferred]:
            pending.append(key)
        else:
            colors[key] = preferred
            usage[preferred] += 1
    for key in pending:
        name = min(names, key=usage.__getitem__)
        colors[key] = name
        usage[name] += 1
