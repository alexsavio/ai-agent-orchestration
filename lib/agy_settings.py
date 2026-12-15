"""Trust the Gemini worker directory in Antigravity CLI settings."""

import argparse
import fcntl
import json
import os
import stat
import sys
import tempfile
from pathlib import Path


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
    parser.add_argument("cwd")
    args = parser.parse_args()

    shown = Path.home() / ".gemini/antigravity-cli/settings.json"
    try:
        path = shown.resolve()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.with_name(path.name + ".orch-lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            original = settings_snapshot(path)
            data = read_settings(original[0])
            if trust(data, args.cwd):
                write_settings(path, shown, data, original)
    except InvalidSettings as error:
        sys.exit(f"gemini-start.sh: {shown} {error}; fix it, then start again")
    except (OSError, RuntimeError, ValueError) as error:
        sys.exit(f"gemini-start.sh: cannot write {shown}: {error}")


if __name__ == "__main__":
    main()
