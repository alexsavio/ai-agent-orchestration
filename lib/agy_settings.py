"""Update Antigravity CLI settings for the installer and Gemini launcher."""

import argparse
import fcntl
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

COMMANDS = (
    "gh pr view",
    "gh pr list",
    "gh pr diff",
    "gh pr checks",
    "gh issue view",
    "gh issue list",
    "gh run view",
    "gh run list",
    "gh api graphql -f",
    "gh api graphql --raw-field",
    "git add",
    "git branch",
    "git checkout",
    "git commit",
    "git diff",
    "git fetch",
    "git log",
    "git merge",
    "git push",
    "git rev-parse",
    "git show",
    "git status",
    "git switch",
    "docker build",
    "docker buildx build",
    "docker run",
)


def git(*args):
    """Return Git stdout, or an empty string if Git fails or is unavailable."""
    try:
        result = subprocess.run(
            ["git", *args], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout if result.returncode == 0 else ""


def condition_holds(condition, folder):
    """Evaluate an includeIf in the installer’s Git context."""
    kind, _, pattern = condition.partition(":")
    if kind in ("gitdir", "gitdir/i") and pattern.startswith("./"):
        condition = f"{kind}:{os.path.realpath(folder)}/{pattern[2:]}"
    quoted = condition.replace("\\", "\\\\").replace('"', '\\"')
    with tempfile.TemporaryDirectory() as temp:
        marker, probe = os.path.join(temp, "marker"), os.path.join(temp, "probe")
        Path(marker).write_text("[orch]\n\tprobe = yes\n")
        Path(probe).write_text(f'[includeIf "{quoted}"]\n\tpath = "{marker}"\n')
        found = git("config", "--file", probe, "--includes", "orch.probe")
    return found.strip() == "yes"


def git_config_files():
    home = Path.home()
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "git"
    global_config = os.environ.get("GIT_CONFIG_GLOBAL")
    pending = [
        xdg / "config",
        Path(global_config).expanduser() if global_config else home / ".gitconfig",
    ]
    for scope in (("--global",), ("--file", str(xdg / "config"))):
        listed = git("config", *scope, "--includes", "--show-origin", "-z", "--list")
        pending.extend(
            Path(origin.removeprefix("file:"))
            for origin in listed.split("\0")[::2]
            if origin.startswith("file:")
        )
    files = [home / ".gitconfig", xdg / "ignore", xdg / "attributes"]
    seen = set()
    while pending:
        path = Path(os.path.abspath(pending.pop()))
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        files.append(path)
        config = ("config", "--file", str(path), "--no-includes", "-z")
        for entry in git(*config, "--list").split("\0"):
            key, _, value = entry.partition("\n")
            if not value:
                continue
            if key == "include.path" or (
                key.startswith("includeif.")
                and key.endswith(".path")
                and condition_holds(key[len("includeif.") : -len(".path")], path.parent)
            ):
                pending.append(path.parent / Path(value).expanduser())
        for key in ("core.excludesfile", "core.attributesfile"):
            files.extend(
                Path(value)
                for value in git(*config, "--path", "--get-all", key).split("\0")
                if value
            )
    return [path for path in files if path.is_file()]


def path_rules(action, paths):
    for path in paths:
        absolute = os.path.abspath(os.path.expanduser(path))
        yield f"{action}({absolute})"
        yield f"{action}({os.path.realpath(absolute)})"


def worker_rules(checkout, config, slots):
    home = Path.home()
    claude = home / ".claude"
    coordinator = claude / "coordinator"
    reports = claude / "worker-reports"
    yield from path_rules(
        "read_file", [checkout, coordinator, reports, config, *git_config_files()]
    )
    yield from path_rules("write_file", [reports, coordinator / "worker-signals"])
    if os.path.isabs(os.path.expanduser(slots)):
        yield from path_rules("write_file", [slots])
    else:
        print(
            f"warning: heavy_slots.dir must be absolute; skipped agy write rule for {slots!r}",
            file=sys.stderr,
        )
    for tool in ("orch-signal-agy", "heavy-slot", "github-write"):
        for command in (tool, f"~/.local/bin/{tool}", str(home / ".local/bin" / tool)):
            yield f"command({command})"
    yield from (f"command({command})" for command in COMMANDS)


class InvalidSettings(ValueError):
    pass


def reject_constant(value):
    raise ValueError(value)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidSettings("is not valid JSON (duplicate object key)")
        result[key] = value
    return result


def settings_snapshot(path):
    try:
        with path.open("rb") as stream:
            content = stream.read()
            info = os.fstat(stream.fileno())
    except FileNotFoundError:
        return None, 0o600, None
    version = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
    return content, stat.S_IMODE(info.st_mode), version


def read_settings(raw):
    if raw is None:
        return {}
    try:
        data = json.loads(
            raw.decode("utf-8"),
            parse_constant=reject_constant,
            object_pairs_hook=unique_object,
        )
    except InvalidSettings:
        raise
    except ValueError as error:
        raise InvalidSettings("is not valid JSON") from error
    if not isinstance(data, dict):
        raise InvalidSettings("is not a JSON object")
    return data


def write_settings(path, shown, data, original):
    _, mode, _ = original
    fd, temp = tempfile.mkstemp(prefix=".settings.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as stream:
            os.fchmod(stream.fileno(), mode)
            json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if shown.resolve() != path or settings_snapshot(path) != original:
            raise OSError(
                "settings changed during update; retry with the latest settings"
            )
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def allow(data, checkout, config, slots):
    permissions = data.setdefault("permissions", {})
    if not isinstance(permissions, dict):
        raise InvalidSettings("has a permissions value that is not an object")
    allowed = permissions.setdefault("allow", [])
    if not isinstance(allowed, list):
        raise InvalidSettings("has a permissions.allow value that is not a list")
    additions = [
        rule
        for rule in dict.fromkeys(worker_rules(checkout, config, slots))
        if rule not in allowed
    ]
    allowed.extend(additions)
    return bool(additions)


def trust(data, cwd):
    trusted = data.setdefault("trustedWorkspaces", [])
    if not isinstance(trusted, list):
        raise InvalidSettings("has a trustedWorkspaces that is not a list")
    folder = os.path.realpath(cwd)
    if folder in trusted:
        return False
    trusted.append(folder)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    trust_parser = commands.add_parser("trust")
    trust_parser.add_argument("cwd")
    allow_parser = commands.add_parser("allow")
    allow_parser.add_argument("checkout")
    allow_parser.add_argument("config")
    allow_parser.add_argument("slots")
    args = parser.parse_args()

    shown = Path.home() / ".gemini/antigravity-cli/settings.json"
    try:
        path = shown.resolve()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # The launcher and installer share this lock.
        with path.with_name(path.name + ".orch-lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            original = settings_snapshot(path)
            data = read_settings(original[0])
            changed = (
                trust(data, args.cwd)
                if args.command == "trust"
                else allow(data, args.checkout, args.config, args.slots)
            )
            if changed:
                write_settings(path, shown, data, original)
    except InvalidSettings as error:
        if args.command == "trust":
            sys.exit(f"gemini-start.sh: {shown} {error}; fix it, then start again")
        print(
            f"warning: {shown} {error}; skipped agy permission rules", file=sys.stderr
        )
    except (OSError, RuntimeError, ValueError) as error:
        if args.command == "trust":
            sys.exit(f"gemini-start.sh: cannot write {shown}: {error}")
        print(
            f"warning: could not update agy permissions in {shown}: {error}",
            file=sys.stderr,
        )


if __name__ == "__main__":
    main()
