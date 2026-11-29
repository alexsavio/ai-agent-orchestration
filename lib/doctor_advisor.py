"""Local model catalogs and release checks. Commands are offered only for an identified install."""

import json
import platform
import re
import shutil
import tempfile
from functools import partial
from pathlib import Path
from urllib.request import Request, urlopen

import orch_settings as settings
from orch_doctor import Result

PACKAGES = {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex"}
TOOLS = ("claude", "codex", "agy", "herdr")
UPDATE_EXECUTABLES = {*TOOLS, "brew", "npm"}
REDACTED = "<redacted>"
MODEL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,95}")
DIAGNOSTIC_PRIVATE = re.compile(
    r"(?i)(?<=This copy is on branch )\S+(?=, not main, so it cannot be updated here\.)"
    r"|\b(?:sk-[\w-]+|gh[pousr]_[\w-]+|github_pat_[\w-]+|"
    r"xox[baprs]-[\w-]+|AIza[\w-]{20,})\b"
    r"|\b[a-z][a-z0-9+.-]*://[^\s'\"<>]+"
    r"|\b[\w.+-]+@(?:[\w.-]+:[^\s'\"<>]+|[\w-]+(?:\.[\w-]+)+)"
    r'|"(?:~?/|[a-z]:\\)(?:\\.|[^"\\\n])*"'
    r"|'(?:~?/|[a-z]:\\)[^'\n]+'"
    r"""|(?<![\w@])(?:~?/|[a-z]:\\)[^\s'"><,()]+"""
)


def safe_settings(values):
    """Closed vocabularies and bounded numeric values only. Free-form values stay local."""
    out = {}
    for setting in settings.listed("global"):
        value = values.get(setting.env, "")
        if (
            setting.choices
            and value
            and all(x in setting.choices for x in value.split(setting.sep))
        ):
            out[setting.key] = value
        elif setting.kind in ("int", "number", "bool") and re.fullmatch(
            r"-?\d{1,8}(?:\.\d{1,4})?", value
        ):
            out[setting.key] = value
        else:
            out[setting.key] = "configured" if value else "unset"
    return out


def diagnostic_redactor(ctx):
    settings_status = safe_settings(ctx.values)
    private_values = {
        ctx.values[setting.env]
        for setting in settings.listed("global")
        if settings_status[setting.key] == "configured"
    }
    private_values.difference_update(TOOLS)
    private_values.update((str(ctx.home), str(ctx.clone)))
    configured = re.compile(
        r"(?<!\w)(?:"
        + "|".join(
            re.escape(value) for value in sorted(private_values, key=len, reverse=True)
        )
        + r")(?!\w)"
    )

    def redact(text, *, argument=False, executable=False):
        if argument and re.match(r"(?:~?/|[a-z]:[\\/])", text, re.IGNORECASE):
            name = Path(text).name
            return name if executable and name in UPDATE_EXECUTABLES else REDACTED
        return configured.sub(REDACTED, DIAGNOSTIC_PRIVATE.sub(REDACTED, text))

    return redact


class StaleCatalog(ValueError):
    """The model cache belongs to an earlier or different client."""


def catalog(ctx, family):
    if family == "codex":
        base = Path(ctx.env.get("CODEX_HOME") or ctx.home / ".codex")
        cache = json.loads((base / "models_cache.json").read_text())
        client = cache.get("client_version")
        if client and ctx.run("codex", "--version").split()[-1:] != [client]:
            raise StaleCatalog(
                "Refresh the Codex CLI model list. Its cache was written by a different client version."
            )
        rows = cache["models"]
        ids = [m["slug"] for m in rows if m.get("visibility") == "list"]
        return ids, {m["slug"]: m["upgrade"]["model"] for m in rows if m.get("upgrade")}
    if family == "claude":
        base = (
            Path(ctx.env.get("CLAUDE_CONFIG_DIR") or ctx.home / ".claude")
            / "cache/model-catalog"
        )
        files = sorted(base.glob("*-cc.json"), key=lambda p: p.stat().st_mtime)
        if not files:
            raise ValueError("missing Claude catalog")
        cfg = json.loads(files[-1].read_text())["catalog"]["config"]
        ids = [m["id"] for m in cfg["models"]]
        aliases = {
            k: v["default"]
            for k, v in cfg.get("provider_alias_targets", {}).items()
            if v.get("default") in ids
        }
        return ids + list(aliases), {}
    if family == "pi":
        table = ctx.run("pi", "--list-models")
        return [
            f"{row[0]}/{row[1]}"
            for line in table.splitlines()
            if len(row := line.split()) >= 2
            and row[0].lower() != "provider"
            and MODEL_ID.fullmatch(row[1])
        ], {}
    if family == "gemini":
        lines = ctx.run("agy", "models", env={"AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
        return [
            line.partition("\t")[0] for line in lines.splitlines() if "\t" in line
        ], {}
    lines = ctx.run("cursor-agent", "--list-models")
    return [
        m[1]
        for line in lines.splitlines()
        if (m := re.match(r"^\s*([\w./-]+)\s+[-–]", line))
    ], {}


def versioned_model(model):
    # Keep the tier, provider and variant fixed when comparing numerical generations.
    model = re.sub(r"-[0-9]{8}$", "", model)
    match = re.search(r"(?<![a-z0-9])([0-9]+(?:[.-][0-9]+)*)(?![a-z0-9])", model)
    if not match:
        return model, ()
    shape = model[: match.start()] + "#" + model[match.end() :]
    return shape, tuple(int(n) for n in re.split(r"[.-]", match[0]))


def model_advice(ctx, provider):
    try:
        models, upgrades = catalog(ctx, provider.name)
    except StaleCatalog as error:
        return Result(False, str(error))
    models = [m for m in models if MODEL_ID.fullmatch(m)]
    if not models:
        raise ValueError("empty catalog")
    changes, issues = [], []
    for key in provider.models:
        setting = settings.BY_ENV[key]
        for current in ctx.values.get(key, "").split(","):
            if not settings.filled(current):
                continue
            shape, version = versioned_model(current)
            newer = [
                m
                for m in models
                if versioned_model(m)[0] == shape and versioned_model(m)[1] > version
            ]
            pick = upgrades.get(current)
            reason = "the CLI names this successor"
            if pick not in models:
                pick = max(
                    newer, key=lambda model: versioned_model(model)[1], default=None
                )
                reason = "newer listed generation in the same tier"
            if current not in models and not pick:
                issues.append(
                    f"{setting.key} is absent from the catalog. Check the CLI model list for an alternative."
                )
            if pick:
                issues.append(f"{setting.key} → {pick} ({reason}).")
                if setting.kind == "str" and key not in ctx.env:
                    changes.append(dict(key=setting.key, current=current, model=pick))
    return Result(
        not issues,
        " ".join(issues) or "Configured models match the CLI catalog.",
        changes=changes,
    )


def release(url, key=None):
    request = Request(url, headers={"User-Agent": "orch-doctor/1.0"})
    with urlopen(request, timeout=5) as response:
        raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("oversize metadata")
    return json.loads(raw)[key] if key else raw.decode().strip()


def program(ctx, tool):
    name = (
        (ctx.env.get("HERDR_BIN_PATH") or ctx.values.get("ORCH_HERDR_BIN"))
        if tool == "herdr"
        else None
    )
    found = shutil.which(name or tool, path=ctx.env.get("PATH"))
    return Path(found).absolute() if found else None


def agy_release():
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64"}[platform.machine()]
    host = {"Darwin": "darwin", "Linux": "linux"}[platform.system()]
    musl = host == "linux" and any(Path("/lib").glob("libc.musl-*.so.1"))
    target = f"{host}_{arch}" + ("_musl" if musl else "")
    return release(
        "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/"
        + target
        + ".json",
        "version",
    )


def distribution(ctx, tool, binary):
    path = binary.resolve()
    if binary.parent.name == "shims" and binary.parent.parent.name == "mise":
        if tool == "claude":
            with tempfile.TemporaryDirectory() as cwd:
                report = ctx.run(binary, "--safe-mode", "doctor", cwd=cwd)
            match = re.search(r"^Path: (/[^\n]+)$", report, re.M)
            if not match:
                raise ValueError("Claude did not identify its executable")
            path = Path(match[1]).resolve()
        else:
            path = Path(ctx.run("mise", "which", tool)).resolve()
    if tool == "herdr":
        channel = ctx.run(binary, "channel", "show")
        if channel == "preview":
            latest = release("https://herdr.dev/preview.json", "build_id")
        elif channel == "stable":
            latest = release("https://herdr.dev/latest.json", "version")
        else:
            raise ValueError("unknown Herdr channel")
        return latest, [str(binary), "update", "--handoff"]
    if "Caskroom" in path.parts or "Cellar" in path.parts:
        brew = program(ctx, "brew")
        if not brew:
            raise ValueError("missing brew")
        base = Path(ctx.run(brew, "--prefix")).resolve()
        for folder, kind in (("Caskroom", "cask"), ("Cellar", "formula")):
            if path.is_relative_to(base / folder):
                name = path.relative_to(base / folder).parts[0]
                if not re.fullmatch(r"[a-z0-9][a-z0-9@.+-]*", name):
                    raise ValueError("unknown brew package")
                url = f"https://formulae.brew.sh/api/{kind}/{name}.json"
                latest = (
                    release(url, "version")
                    if kind == "cask"
                    else release(url, "versions")["stable"]
                )
                return latest, [str(brew), "upgrade", "--" + kind, name]
    package = PACKAGES.get(tool)
    if package and "node_modules" in path.parts and (npm := program(ctx, "npm")):
        root = Path(ctx.run(npm, "root", "-g")).resolve() / package
        if (
            path.is_relative_to(root)
            and json.loads((root / "package.json").read_text()).get("name") == package
        ):
            return release(f"https://registry.npmjs.org/{package}/latest", "version"), [
                str(npm),
                "install",
                "-g",
                package + "@latest",
            ]
    if tool == "claude" and path.parent == ctx.home / ".local/share/claude/versions":
        return release("https://downloads.claude.ai/claude-code-releases/latest"), [
            str(binary),
            "update",
        ]
    if tool == "agy" and path == ctx.home / ".local/bin/agy":
        return agy_release(), [str(binary), "update"]
    raise ValueError("unrecognized installer")


def tool_version(ctx, tool):
    binary = program(ctx, tool)
    if not binary:
        if (
            tool == "agy"
            and ctx.values
            and "gemini" not in settings.enabled_providers(ctx.values)
        ):
            return Result(True, "Gemini is disabled and agy is not installed.")
        return Result(False, f"{tool} is absent from PATH. Check its installation.")
    current = ctx.run(binary, "--version", env={"AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
    latest, command = distribution(ctx, tool, binary)
    if tool == "herdr" and re.fullmatch(r"\d{4}-\d\d-\d\d-[0-9a-f]+", latest):
        build = re.search(r"\d{4}-\d\d-\d\d-[0-9a-f]+", current)
        if not build:
            return Result(False, "Cannot verify the installed Herdr preview build.")
        pending = latest[:10] > build[0][:10] or (
            latest[:10] == build[0][:10] and latest != build[0]
        )
        installed = build[0]
    else:
        installed = re.search(r"(?<![\w.])v?(\d+\.\d+\.\d+)(?![\w.-])", current)
        if not installed or not re.fullmatch(r"\d+\.\d+\.\d+", latest):
            raise ValueError("unrecognized version")
        installed = installed[1]
        pending = tuple(map(int, latest.split("."))) > tuple(
            map(int, installed.split("."))
        )
    if pending:
        return Result(False, f"{installed} → {latest}.", command=command)
    return Result(True, f"{installed} is current.")


def advisor_checks(ctx):
    enabled = settings.enabled_providers(ctx.values) if ctx.values else []
    return [
        (
            p.name + " models",
            partial(model_advice, provider=p),
            f"Refresh the {p.name} CLI model list.",
        )
        for p in settings.PROVIDERS
        if p.name in enabled
    ] + [
        (
            tool + " version",
            partial(tool_version, tool=tool),
            f"Verify the {tool} installation, updater and release source.",
        )
        for tool in TOOLS
    ]
