"""Install the bundled agent glyphs for this user."""

import filecmp
import shutil
import sys
from pathlib import Path


def install():
    source = Path(__file__).parent / "agents-plugin/font/HerdrSidebarIcons-Regular.ttf"
    directory = "Library/Fonts" if sys.platform == "darwin" else ".local/share/fonts"
    target = Path.home() / directory / source.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ValueError(
            f"Refusing to install font over a symlink or special file: {target}"
        )
    if not target.exists() or not filecmp.cmp(source, target, shallow=False):
        shutil.copyfile(source, target)


if __name__ == "__main__":
    install()
