"""Path, Git branch and pane contributions to the Herdr tab bar."""

import os
from pathlib import Path

from question_remind import atomic_write


def _read_git_head_branch(git_dir):
    try:
        head = (git_dir / "HEAD").read_text().strip()
    except OSError:
        return ""
    return head[16:] if head.startswith("ref: refs/heads/") else ""


def _probe_git_info(cwd):
    try:
        path = Path(cwd).resolve()
    except OSError:
        return Path(cwd).name, "", ""
    for candidate in (path, *path.parents):
        marker = candidate / ".git"
        if marker.is_dir():
            return candidate.name, "", _read_git_head_branch(marker)
        if marker.is_file():
            try:
                line = marker.read_text().strip()
            except OSError:
                break
            if not line.startswith("gitdir:"):
                break
            git_dir = Path(line[7:].strip())
            if not git_dir.is_absolute():
                git_dir = (candidate / git_dir).resolve()
            else:
                git_dir = git_dir.resolve()
            branch = _read_git_head_branch(git_dir)
            common_file = git_dir / "commondir"
            if common_file.is_file():
                try:
                    raw = common_file.read_text().strip()
                except OSError:
                    raw = ""
                if raw:
                    common = Path(raw)
                    common = (
                        common.resolve()
                        if common.is_absolute()
                        else (git_dir / common).resolve()
                    )
                    if common != git_dir:
                        return common.parent.name, candidate.name, branch
            return candidate.name, "", branch
    return path.name, "", ""


def compose(panes, options):
    focused = next((pane for pane in panes if pane.get("focused")), {})
    cwd = focused.get("foreground_cwd") or focused.get("cwd")
    items = []
    if cwd:
        repo, tree, branch = _probe_git_info(cwd)
        if options["path"] == "Compact":
            items.append(tree or repo)
        elif options["path"] == "Full":
            home = Path.home()
            path = Path(cwd)
            if path.is_relative_to(home):
                cwd = str(Path("~") / path.relative_to(home))
            items.append(cwd)
        if options["branch"]:
            items.append(branch)
    if options["extras"]:
        items.extend(pane.get("tokens", {}).get("tabbar", "")[:32] for pane in panes)
    return " · ".join(" ".join(item.split()) for item in items if item)


def publish(line):
    socket = Path(os.environ["HERDR_SOCKET_PATH"])
    session = (
        "-" + socket.parent.name if socket.parent.parent.name == "sessions" else ""
    )
    path = Path.home() / ".claude" / f"sidebar{session}.txt"
    if not path.exists() or path.read_text().rstrip() != line:
        atomic_write(path, line)
