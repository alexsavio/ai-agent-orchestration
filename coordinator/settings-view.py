#!/usr/bin/env python3
"""Editor for the global settings file, in a terminal or a Herdr popup."""

import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "watchers"))
sys.path.insert(0, str(ROOT.parent / "lib"))
import doctor_tab  # noqa: E402
import feed_attach  # noqa: E402
import orch_settings  # noqa: E402
import popup_terminal  # noqa: E402
import sidebar_tab  # noqa: E402
import todo_popup  # noqa: E402
import update_check  # noqa: E402
import usage_data  # noqa: E402
from popup_terminal import ESCAPES, fit, split_input  # noqa: E402
from reminder_picker import RESET, cells, wrap  # noqa: E402
from sidebar_tabbar import _probe_git_info  # noqa: E402

RUN = "at the next script run"
SESSION = "new agent starts use it; a running session at its next recycle"
WATCHER = (
    "after the watchers restart (install.sh restarts services when the file changed)"
)
BOTH = "next script run; watchers after they restart"
INSTALL = "after you run install.sh"
WATCHER_POPUP = "after the watchers restart; plugin setup after you run install.sh"
SCRIPTS_AND_SERVICES = "next script run; services after you run install.sh"
USAGE_WATCHER = "next usage watcher pass and install.sh for service registration"
WATCHER_SESSION = "watchers after they restart; sessions at their next recycle"
SCRIPTS_AND_SESSIONS = "next script run; a running session at its next recycle"
ALL_READERS = "next script run; watchers after restart; sessions at next recycle"
COORDINATOR_PANE = "at the next Coordinator start or recycle (todo-pane.sh)"


def _applies(when, *keys):
    return dict.fromkeys(keys, when)


APPLIES = {
    **_applies(
        RUN,
        "doctor.ai",
        "doctor.timeout_s",
        "heavy_slots.kill_grace",
        "heavy_slots.long_run",
        "models.pi_models",
        "watchers.closed_dir",
        "workers.ask_timeout_s",
        "pr_tabs.repos",
        "pr_tabs.terminal_app",
        "pr_tabs.org",
        "pr_tabs.default_repo",
        "pr_tabs.open_all",
        "statusline.blocks",
    ),
    **_applies(
        SESSION,
        "providers.enabled",
        "providers.claude",
        "models.coordinator",
        "models.architect",
        "models.coordinator_effort",
        "models.architect_effort",
        "models.worker_effort",
        "models.reviewer_effort",
        "models.codex_worker",
        "models.codex_smart",
        "models.codex_smart_reasoning_effort",
        "models.codex_worker_reasoning_effort",
        "models.codex_review_reasoning_effort",
        "models.pi_worker",
        "models.pi_smart",
        "models.cursor_worker",
        "models.cursor_smart",
        "models.gemini_worker",
        "models.gemini_smart",
        "remote_control.architects",
        "recycle.park_idle",
        "review.finalize_comment",
    ),
    **_applies(
        WATCHER,
        "pr.since",
        "pr.bot_reviewer_login",
        "audit.packs_max",
        "audit.worktrees_max",
        "audit.page_prs",
        "audit.page_nodes",
        "legacy.scans_max",
        "host.pressure_min_pct",
        "host.swap_max_mb",
        "host.procs_max",
        "host.files_max",
        "host.load_max",
        "alerts.escalate_ratio",
        "alerts.digest_s",
        "alerts.quiet_s",
        "hog.gb",
        "hog.git_gb",
        "hog.git_age_s",
        "workers.wait_s",
        "workers.wait_repeat_s",
        "workers.idle_s",
        "architects.idle_s",
    ),
    **_applies(
        BOTH,
        "legacy.reads_max",
        "heavy_slots.dir",
        "recycle.worker_soft_tokens",
        "recycle.worker_hard_tokens",
        "recycle.worker_ask_timeout_s",
        "watchers.pr_scope",
        "watchers.worker_model",
        "watchers.primary_repo",
        "user_todo.status_dir",
        "user_todo.output",
        "user_todo.state",
        "user_questions.dir",
    ),
    **_applies(
        INSTALL,
        "legacy.map_repo",
        "install.repo_path",
        "install.env",
        "watchers.service",
        "watchers.path",
        "herdr.socket",
        "herdr.todo_popup",
        "herdr.settings_popup",
        "herdr.usage_popup",
    ),
    **_applies(
        SCRIPTS_AND_SERVICES,
        "pr.author",
        "watchers.python3",
        "herdr.bin",
    ),
    **_applies(ALL_READERS, "heavy_slots.max", "recycle.pct"),
    "recycle.tokens": WATCHER_SESSION,
    "review.finalize_commands": SCRIPTS_AND_SESSIONS,
    "herdr.todo_pane": COORDINATOR_PANE,
    "herdr.usage_auto_refresh": USAGE_WATCHER,
    "herdr.update_popup": WATCHER_POPUP,
    "herdr.quota_popup": WATCHER_POPUP,
}

EFFECT = {
    RUN: "Takes effect on the next run.",
    SESSION: "Takes effect when the session starts or recycles.",
    WATCHER: "Takes effect after the watchers restart.",
    BOTH: "Takes effect on the next run and after the watchers restart.",
    INSTALL: "Takes effect after you rerun the installer.",
    WATCHER_POPUP: "Takes effect after the watchers restart. Enabling may need the installer.",
    SCRIPTS_AND_SERVICES: "Takes effect on the next run and for services after reinstalling.",
    USAGE_WATCHER: "Applies when the popup opens and on the running usage watcher's next pass. Reinstall to register or remove the service.",
    WATCHER_SESSION: "Takes effect after watcher restart and session recycle.",
    SCRIPTS_AND_SESSIONS: "Takes effect on the next run and at session recycle.",
    ALL_READERS: "Takes effect on the next run, watcher restart or session recycle.",
    COORDINATOR_PANE: "Takes effect after Apply or at the next Coordinator start or recycle.",
}

HELP = {
    "doctor.ai": "Offers AI advice in the Doctor tab.",
    "doctor.timeout_s": "Limits how long Doctor waits for AI advice.",
    "pr.author": "Identifies the account used by the audit and acceptance gate.",
    "pr.since": "Sets the earliest update date for pull requests in the audit.",
    "pr.bot_reviewer_login": "Chooses which review bot can trigger an alert.",
    "audit.packs_max": "Sets the Git pack file count that triggers an alert.",
    "audit.worktrees_max": "Sets the Git worktree count that triggers an alert.",
    "audit.page_prs": "Sets the number of pull requests per search page.",
    "audit.page_nodes": "Sets the page size for nested query results.",
    "legacy.scans_max": "Limits how many pull requests each audit checks for legacy code.",
    "legacy.reads_max": "Limits extra file reads when scanning a pull request for legacy code.",
    "legacy.map_repo": "Chooses the checkout used to build the daily legacy code map.",
    "heavy_slots.max": "Limits how many heavy jobs can run at once.",
    "heavy_slots.dir": "Sets the folder that tracks active heavy jobs.",
    "heavy_slots.kill_grace": "Sets how long a stopped job has to exit on its own.",
    "heavy_slots.long_run": "Sets how long a heavy job can run before raising an alert.",
    "providers.enabled": "Chooses which agent providers can run workers.",
    "providers.claude": "Chooses which Claude tiers workers can use.",
    "models.coordinator": "Chooses the Coordinator's model.",
    "models.architect": "Chooses the architects' model.",
    "models.coordinator_effort": "Sets the Coordinator's reasoning effort.",
    "models.architect_effort": "Sets the architects' reasoning effort.",
    "models.worker_effort": "Sets reasoning effort for Claude workers.",
    "models.reviewer_effort": "Sets reasoning effort for Claude reviewers.",
    "models.codex_worker": "Chooses the Codex model for routine work.",
    "models.codex_smart": "Chooses the Codex model for complex work.",
    "models.codex_smart_reasoning_effort": "Sets reasoning effort for Codex workers on complex tasks.",
    "models.codex_worker_reasoning_effort": "Sets reasoning effort for Codex workers on routine tasks.",
    "models.codex_review_reasoning_effort": "Sets reasoning effort for Codex reviewers.",
    "models.pi_worker": "Chooses the Pi model for routine work.",
    "models.pi_smart": "Chooses the Pi model for complex work.",
    "models.pi_models": "Adds more Pi models to the choices for a task.",
    "models.cursor_worker": "Chooses the Cursor model for routine work.",
    "models.cursor_smart": "Chooses the Cursor model for complex work.",
    "models.gemini_worker": "Chooses the Gemini model for routine work.",
    "models.gemini_smart": "Chooses the Gemini model for complex work.",
    "remote_control.architects": "Enables Remote Control for architect sessions.",
    "recycle.tokens": "Sets how many tokens trigger a fresh session.",
    "recycle.worker_soft_tokens": "Sets when a worker is asked to find a point to restart.",
    "recycle.worker_hard_tokens": "Sets the upper token limit for a worker session.",
    "recycle.worker_ask_timeout_s": "Sets how long to wait for a worker to give a restart point.",
    "recycle.pct": "Sets the context limit for restarting sessions when token counts are unavailable.",
    "recycle.park_idle": "Parks architects that have no active work.",
    "install.repo_path": "Chooses the orchestrator checkout to install and update.",
    "install.env": "Chooses which environment integration to install.",
    "watchers.service": "Runs watchers as background services.",
    "watchers.python3": "Chooses the Python executable used by watchers.",
    "watchers.pr_scope": "Chooses which GitHub pull requests the watchers search.",
    "watchers.worker_model": "Sets the model label shown in dispatch records.",
    "watchers.primary_repo": "Sets the main repository shown in dispatch records.",
    "watchers.path": "Sets where background services and the Chrome host look for commands.",
    "watchers.closed_dir": "Sets the folder that tracks intentionally closed panes.",
    "herdr.bin": "Sets the location of the Herdr executable.",
    "herdr.socket": "Sets the connection used to talk to Herdr.",
    "herdr.todo_popup": "Enables the keyboard shortcut for opening your to-do list in a popup.",
    "herdr.todo_pane": "Shows your to-do list beside the Coordinator.",
    "herdr.settings_popup": "Enables the keyboard shortcut for opening this settings popup.",
    "herdr.usage_popup": "Enables the keyboard shortcut for opening the AI usage popup.",
    "herdr.usage_auto_refresh": "Refreshes AI usage automatically in the background and while the popup is open. Quota alerts (herdr.quota_popup) probe independently.",
    "herdr.update_popup": "Shows a popup when a new orchestrator version is ready.",
    "herdr.quota_popup": "Warns when a weekly or 5-hour AI quota is below 25% and may run out before reset.",
    "user_todo.status_dir": "Sets the folder the to-do list reads for work status.",
    "user_todo.output": "Sets where the to-do list is written.",
    "user_todo.state": "Sets where the to-do list stores its state.",
    "user_questions.dir": "Sets the folder where worker questions are stored.",
    "host.pressure_min_pct": "Sets the free memory percentage that triggers an alert.",
    "host.swap_max_mb": "Sets how much swap use triggers an alert.",
    "host.procs_max": "Sets the process count that triggers an alert.",
    "host.files_max": "Sets the open file count that triggers an alert.",
    "host.load_max": "Sets the system load that triggers an alert.",
    "alerts.escalate_ratio": "Sets how much a problem must grow before its alert escalates.",
    "alerts.digest_s": "Sets how often the feed summarizes active alerts.",
    "alerts.quiet_s": "Sets how long a problem must stay clear before the feed reports it.",
    "hog.gb": "Sets the process memory use that triggers an alert.",
    "hog.git_gb": "Sets the Git process memory use that triggers an alert.",
    "hog.git_age_s": "Sets how long a Git process can run before raising an alert.",
    "workers.ask_timeout_s": "Sets how long a worker waits for an answer.",
    "workers.wait_s": "Sets how long a worker can be idle or done before the first waiting alert.",
    "workers.wait_repeat_s": "Sets how often waiting and failed-answer alerts repeat.",
    "workers.idle_s": "Sets how long a worker without an open pull request can sit idle before an alert.",
    "architects.idle_s": "Sets how long a tagged architect can sit idle or done before an alert goes to the Coordinator.",
    "pr_tabs.org": "Chooses the organization for the PR Tabs extension.",
    "pr_tabs.default_repo": "Chooses the default repository for pull request numbers.",
    "pr_tabs.repos": "Chooses which repositories can be opened by pull request number.",
    "pr_tabs.open_all": "Sets the search used by the Open all button.",
    "pr_tabs.terminal_app": "Chooses which terminal app opens when you jump to a pane from PR Tabs.",
    "statusline.blocks": "Chooses which blocks the status line shows and in what order.",
    "review.finalize_commands": "Chooses the checks workers run before handing off a pull request.",
    "review.finalize_comment": "Posts review sweep findings on the pull request.",
}

SOURCE_SECTIONS = {
    "pr": "Pull requests",
    "pr_tabs": "PR tabs",
    "audit": "Audits",
    "legacy": "Legacy check",
}
ADVANCED_SECTIONS = {
    "workers": "Workers",
    "recycle": "Recycle",
    "heavy_slots": "Heavy slots",
    "review": "Review",
    "guard": "Guard",
    "focus": "Focus",
    "watchers": "Watchers",
    "architects": "Architects",
    "alerts": "Alerts",
    "hog": "Resource hogs",
    "host": "Host",
    "install": "Install",
    "doctor": "Doctor",
    "statusline": "Status line",
}
SECTION_HEADINGS = SOURCE_SECTIONS | ADVANCED_SECTIONS
TABS = (
    ("Sidebar", ()),
    ("Herdr", ("herdr", "user_todo", "user_questions", "remote_control")),
    ("Source control", tuple(SOURCE_SECTIONS)),
    ("Models", ("providers", "models", "pi")),
    ("Doctor", ()),
    ("Update", ()),
    ("Advanced", tuple(ADVANCED_SECTIONS)),
)
TAB_INDEX = {name: index for index, (name, _) in enumerate(TABS)}
SIDEBAR_TAB = TAB_INDEX["Sidebar"]
DOCTOR_TAB = TAB_INDEX["Doctor"]
UPDATE_TAB = TAB_INDEX["Update"]
ADVANCED_TAB = TAB_INDEX["Advanced"]
STATUSLINE_KEY = "statusline.blocks"
# (id, label, sample, ansi_color, icon, hide_note)
STATUSLINE_SPEC = (
    ("model", "Model", "Opus 5.5", "\033[32m", "", ""),
    ("context", "Context", "81% 191k", "\033[0;37m", "", ""),
    ("repo", "Repo", "my-repo", "\033[33m", "", ""),
    ("worktree", "Worktree", "feat-demo", "\033[34m", "\uf402 ", ""),
    ("branch", "Branch", "main", "\033[36m", "\ue725 ", "hidden in a worktree"),
    ("style", "Output style", "concise", "\033[35m", "", "hidden when default"),
    ("usage", "AI usage", "C 24% · X 12% · G 8%", "", "", ""),
)
STATUSLINE_BY_ID = {spec[0]: spec for spec in STATUSLINE_SPEC}
STATUSLINE_HINT = (
    "↑↓ select · space toggle · Shift+↑↓ move · s save · r reset · ←→ tab · q close"
)
ACTIVE_TAB = "\033[1;48;5;141;38;5;16m"
TABLE_ORDER = [table for _, tables in TABS for table in tables]
FIELD_MAX = 4096
LIST_MAX = 200
FILTER_MAX = 64
# "> ", the longest setting name and two spaces come before a value.
VALUE_COLUMN = max(len(x.name) for x in orch_settings.listed("global")) + 5
FIELD_ROOM = 20
REFRESH_S = 3
BROKEN_FILE = "Fix the settings file first."
ENV_NOTE = "Overridden in this editor."
CLOSE_HINT = "Unsaved changes. a Apply · s Skip · Esc back"
RETRY_CLOSE_HINT = "Apply pending. a Retry · s Skip · Esc back"
MAIN_HINT = (
    "←→ tab · ↑↓ select · Enter edit · u default · a Apply · / filter · Esc/q close"
)
UPDATE_HINT = "←→ tab · a Apply · / filter · Esc/q close"
OFFER_HINT = "u Update now · " + UPDATE_HINT
SENT = "Sent to the Coordinator"
LIST_HINT = "Enter edit · a add · x delete · J/K move · s confirm · Esc discard"
CHECK_HINT = "↑↓ select · space tick · s confirm · Esc discard"
FIELD_HINT = "Enter confirm · Esc cancel"
ENTRY_HINT = "Enter ok · Ctrl-U clear · Esc discard"
ARROWS = {"A": "up", "B": "down", "C": "right", "D": "left"}
ARROW = re.compile(r"\x1b[\[O]([ABCD])")
SHIFT_ARROWS = {"A": "shift_up", "B": "shift_down", "a": "shift_up", "b": "shift_down"}
SHIFT_ARROW = re.compile(r"\x1b\[(?:1;2([AB])|([ab]))")
MOUSE = re.compile(r"\x1b\[<0;(\d+);(\d+)M")


def probe_statusline_values(environ, cwd=None):
    """Cheap session values for the status line preview without starting subprocesses."""
    home = Path(environ.get("HOME") or Path.home())
    try:
        work_dir = cwd or os.getcwd()
    except OSError:
        work_dir = ""
    repo, worktree, branch = _probe_git_info(work_dir) if work_dir else ("", "", "")
    style = ""
    try:
        data = json.loads((home / ".claude/settings.json").read_text())
        if isinstance(data, dict) and isinstance(data.get("outputStyle"), str):
            style = data["outputStyle"]
    except (OSError, ValueError):
        pass
    usage = ""
    usage_preview = ""
    use_color = not environ.get("NO_COLOR")
    try:
        cache = usage_data.cache_path(home)
        if cache.is_file():
            limits, _ = usage_data.read_cache(cache)
            now = time.time()
            usage = usage_data.summary_line(limits, now)
            usage_preview = usage_data.summary_line(limits, now, color=use_color)
    except (OSError, ValueError):
        pass
    if not usage_preview:
        usage_preview = " · ".join(
            f"{usage_data.style(tag, provider, use_color)} {usage_data.style(pct, 'good', use_color)}"
            for (provider, tag), pct in zip(
                usage_data.PROVIDER_TAGS, ("24%", "12%", "8%")
            )
        )
    return {
        "model": STATUSLINE_BY_ID["model"][2],
        "context": STATUSLINE_BY_ID["context"][2],
        "repo": repo or STATUSLINE_BY_ID["repo"][2],
        "worktree": worktree,
        "branch": branch,
        "style": style,
        "usage": usage or STATUSLINE_BY_ID["usage"][2],
        "usage_preview": usage_preview,
    }


def editor_kind(setting):
    if setting.kind == "bool":
        return "toggle"
    if setting.kind == "list":
        return "checklist" if setting.choices else "list"
    if setting.kind in ("int", "number"):
        return "number"
    return "cycle" if setting.choices else "text"


def clean(text):
    return "".join(c if c.isprintable() else "�" for c in str(text))


def apply_line(keys, now):
    """The Coordinator feed line that asks it to apply the settings named by keys."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now))
    return f"{stamp} settings: SETTINGS APPLY {', '.join(keys)} (start)\n"


def section_headings(previous, table, searching):
    if table not in SECTION_HEADINGS:
        return
    if previous and not searching:
        between = TABLE_ORDER[
            TABLE_ORDER.index(previous) + 1 : TABLE_ORDER.index(table)
        ]
        for section in between:
            yield f"\033[1m{SECTION_HEADINGS[section]}{RESET}"
            names = ", ".join(
                x.name for x in orch_settings.SETTINGS if x.table == section
            )
            yield f"  {names} · edit in .orchestration.toml"
    yield f"\033[1m{SECTION_HEADINGS[table]}{RESET}"


def tab_of(setting):
    return next(i for i, (_, tables) in enumerate(TABS) if setting.table in tables)


def tail(text, room):
    """The end of text that fits in room terminal cells."""
    start, used = len(text), 0
    while start and used + cells(text[start - 1]) <= room:
        start -= 1
        used += cells(text[start])
    return text[start:]


def choice_label(value):
    if isinstance(value, bool):
        return "on" if value else "off"
    return value or "empty"


def typed_value(setting, text):
    """The value a field's text stands for."""
    if setting.kind == "str":
        return text
    text = text.strip()
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    if setting.kind == "int":
        raise ValueError(f"{setting.key}: not a whole number")
    if re.fullmatch(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", text):
        return float(text)
    raise ValueError(f"{setting.key}: not a number")


class Field:
    """A value being edited in its row: typed text, or one of fixed choices."""

    def __init__(self, text, done, choices=None, entry=None):
        self.text, self.done, self.error = text, done, ""
        self.choices, self.entry = choices, entry

    def shown(self, room):
        if self.choices:
            return f"‹ {clean(choice_label(self.text))} ›"
        return f"[{tail(clean(self.text), max(1, room - 3))}▏]"


class Editor:
    """The entries of a list setting. Confirmation stages the edits."""

    def __init__(self, setting, original):
        self.setting, self.original = setting, original
        self.checks = setting.choices is not None
        self.items = list(original)
        self.index, self.error = 0, ""

    def rows(self):
        return self.setting.choices if self.checks else self.items

    def move(self, step):
        self.index = min(max(0, self.index + step), max(0, len(self.rows()) - 1))


class App:
    """Screen state, driven by feed(), lone_escape() and tick(); needs no terminal."""

    def __init__(
        self,
        environ,
        out,
        size,
        feed=feed_attach.FEED,
        updates=None,
        doctor=None,
        statusline_preview=None,
    ):
        self.environ, self.out, self.size = environ, out, size
        self.doctor = doctor or doctor_tab.DoctorTab(environ)
        self.sidebar = sidebar_tab.SidebarTab()
        self.on_doctor = False
        self.updates = updates or update_check.Updater()
        self.on_update, self.shown_update = False, None
        self.feed_path = Path(feed)
        self.pending, self.unsent = {}, {}
        self.closing = self.confirm_close = False
        self.buf, self.status, self.error = "", "", ""
        self.filter, self.filtering = "", False
        self.field, self.editor = None, None
        self.selected, self.top, self.hits = 0, 0, {}
        self.statusline_probe = statusline_preview or (
            lambda: probe_statusline_values(self.environ)
        )
        self.statusline_preview_values = None
        self.statusline_index = 0
        self.statusline_items, self.statusline_synced = [], None
        self.statusline_hits = {}
        self.values, self.path, self.create = {}, "", False
        # The imported schema cannot judge a file written for newer code.
        self.code_changed = update_check.file_watch(orch_settings.__file__)
        self.outdated = False
        self.last_refresh, self.shown_size = None, None
        self.settings = sorted(
            orch_settings.listed("global"), key=lambda x: TABLE_ORDER.index(x.table)
        )
        self.show_tab(SIDEBAR_TAB)

    # --- the file ---

    def load(self):
        values = self.values
        self.values, self.error, self.create = {}, "", False
        try:
            self.path = orch_settings.config_path(self.environ)
            data = orch_settings.read_bytes(self.path)
            self.create = data is None
            if data is not None:
                self.values = orch_settings.read_file(self.path, "global")
                orch_settings.check_resolves(self.path, self.path)
        except (orch_settings.ConfigError, OSError) as error:
            self.error = f"ERROR: {error}"
        if self.code_changed():
            self.outdated = True
            self.values = values
            # Any error text blocks every edit.
            installing = self.updates.ran and self.updates.busy()
            self.error = (
                update_check.INSTALLING
                if installing
                else update_check.reopen_line(self.updates)
            )
        self.last_refresh = time.monotonic()

    def value(self, setting):
        if setting in self.pending:
            return self.pending[setting][1]
        return self.values.get(setting, setting.default)

    def blocked(self, setting):
        if self.error:
            return self.error
        if setting.env in self.environ:
            return f"env {setting.env} wins; nothing written"
        return ""

    def save(self, setting, value, original):
        """Stages one value and returns any validation error."""
        self.load()
        reason = self.blocked(setting)
        if reason:
            return reason
        current = self.values.get(setting, setting.default)
        baseline, _ = self.pending.get(setting, (current, current))
        if current != baseline:
            if self.doctor_open():
                return (
                    f"Changed on disk. Search for {setting.key} with /, then press r."
                )
            if self.field or self.editor:
                return "changed in the file. Esc, then r to revert this edit."
            return "changed in the file. Press r to revert this edit."
        if self.value(setting) != original:
            return "changed in the file while you edited. Press Esc and reopen it."
        try:
            orch_settings.validate_edit(self.path, setting, value, self.environ)
        except orch_settings.ConfigError as error:
            return str(error).removeprefix(f"{self.path}: ")
        if value == baseline:
            self.pending.pop(setting, None)
        else:
            self.pending[setting] = (baseline, value)
        self.status = self.missing_models(setting)
        return ""

    def missing_models(self, setting):
        if setting.table not in ("providers", "models"):
            return ""
        try:
            values = {
                **orch_settings.as_env({row: self.value(row) for row in self.settings}),
                **self.environ,
            }
            missing = [
                name
                for name in orch_settings.required_models(values)
                if not orch_settings.filled(values.get(name, ""))
            ]
        except orch_settings.ConfigError as error:
            return str(error)
        return f"Still to set {' '.join(missing)}" if missing else ""

    # --- apply ---

    def apply(self):
        if not (self.pending or self.unsent):
            self.status = "nothing to apply"
            return True
        now = time.time()
        try:
            monitor = self.feed_path.with_name(feed_attach.MONITOR_NAME)
            if not feed_attach.follower_runs(monitor, now):
                self.status = "not sent: no Coordinator Feed Monitor is running"
                return False
            if self.pending:
                self.load()
                if self.error:
                    self.status = self.error
                    return False
                statusline_setting = self.statusline_setting()
                applied_statusline = (
                    self.pending[statusline_setting][1]
                    if statusline_setting in self.pending
                    else None
                )
                orch_settings.edit_settings(
                    self.path, self.pending, self.environ, create=self.create
                )
                if applied_statusline is not None:
                    self._refresh_statusline_cache(applied_statusline)
                self.unsent.update(
                    dict.fromkeys(setting.key for setting in self.pending)
                )
                self.pending.clear()
                self.load()
            feed_attach.append_line(self.feed_path, apply_line(self.unsent, now))
        except orch_settings.ConfigError as error:
            self.status = str(error).removeprefix(f"{self.path}: ")
            return False
        except OSError as error:
            self.status = f"not sent: {error.strerror or error}"
            return False
        self.unsent.clear()
        self.status = SENT
        return True

    def sidebar_open(self):
        return self.tab == SIDEBAR_TAB and not self.searching()

    # --- update ---

    def doctor_open(self):
        return self.tab == DOCTOR_TAB and not self.searching()

    def update_open(self):
        return self.tab == UPDATE_TAB and not self.searching()

    def clone(self):
        """The folder install.sh keeps up to date: the environment, the file, the default."""
        setting = orch_settings.BY_KEY["install.repo_path"]
        path = self.environ.get(setting.env, self.values.get(setting, setting.default))
        return os.path.expanduser(path or "~/.claude/ai-agent-orchestration")

    def clone_unknown(self):
        """True when current code cannot load the file and the environment names no clone."""
        setting = orch_settings.BY_KEY["install.repo_path"]
        if self.outdated:
            return False
        return bool(self.error) and setting.env not in self.environ

    def offered(self):
        return self.updates.offer and not self.clone_unknown() and not self.outdated

    def update_state(self):
        return list(self.updates.lines), self.updates.offer

    def watch_update(self):
        """Checks once each time the update tab comes into view."""
        opened = self.update_open() and not self.clone_unknown() and not self.outdated
        if opened and not self.on_update:
            self.updates.check(self.clone())
        self.on_update = opened

    # --- status line ---

    def statusline_setting(self):
        return orch_settings.BY_KEY[STATUSLINE_KEY]

    def in_statusline(self):
        return (
            self.tab == ADVANCED_TAB
            and not self.searching()
            and self.current() is self.statusline_setting()
        )

    def statusline_value(self):
        setting = self.statusline_setting()
        if setting.env in self.environ:
            raw = self.environ[setting.env]
            return [item for item in raw.split(setting.sep) if item] if raw else []
        return list(self.value(setting))

    def sync_statusline(self):
        current = self.statusline_value()
        if self.statusline_synced == current and self.statusline_items:
            return
        seen, items = set(), []
        for block_id in current:
            if block_id in STATUSLINE_BY_ID and block_id not in seen:
                items.append([block_id, True])
                seen.add(block_id)
        for block_id in orch_settings.STATUSLINE_BLOCKS:
            if block_id not in seen:
                items.append([block_id, False])
        self.statusline_items = items
        self.statusline_synced = list(current)
        self.statusline_index = min(
            self.statusline_index, max(0, len(self.statusline_items) - 1)
        )

    def commit_statusline(self, items):
        setting = self.statusline_setting()
        enabled = [block_id for block_id, on in items if on]
        error = self.save(setting, enabled, self.value(setting))
        if error:
            self.status = error
            return False
        self.statusline_items = items
        self.statusline_synced = list(enabled)
        return True

    def _refresh_statusline_cache(self, blocks):
        try:
            orch_settings.write_statusline_cache(blocks, self.environ, source=self.path)
        except OSError:
            pass

    def save_statusline(self):
        setting = self.statusline_setting()
        self.load()
        reason = self.blocked(setting)
        if reason:
            self.status = reason
            return False
        if setting not in self.pending:
            self.status = "nothing to save"
            return True
        entry = self.pending[setting]
        try:
            orch_settings.edit_settings(
                self.path, {setting: entry}, self.environ, create=self.create
            )
        except (orch_settings.ConfigError, OSError) as error:
            self.status = str(error).removeprefix(f"{self.path}: ")
            return False
        self._refresh_statusline_cache(entry[1])
        self.pending.pop(setting, None)
        self.load()
        self.status = "Saved status line"
        return True

    def statusline_key(self, token):
        self.sync_statusline()
        if token in ("\r", "\n"):
            return True
        if token == "up":
            if self.statusline_index > 0:
                self.statusline_index -= 1
                self.status = ""
            elif self.selected > 0:
                self.selected -= 1
                self.status = ""
            return True
        if token == "down":
            self.statusline_index = min(
                len(self.statusline_items) - 1, self.statusline_index + 1
            )
            self.status = ""
            return True
        if token == " ":
            items = [list(row) for row in self.statusline_items]
            items[self.statusline_index][1] = not items[self.statusline_index][1]
            self.commit_statusline(items)
            return True
        if token in ("shift_up", "shift_down"):
            step = -1 if token == "shift_up" else 1
            target = self.statusline_index + step
            if 0 <= target < len(self.statusline_items):
                items = [list(row) for row in self.statusline_items]
                items[self.statusline_index], items[target] = (
                    items[target],
                    items[self.statusline_index],
                )
                if self.commit_statusline(items):
                    self.statusline_index = target
            return True
        if token in ("r", "u"):
            setting = self.statusline_setting()
            if setting in self.pending:
                self.load()
                if self.error:
                    self.status = self.error
                    return True
                current = self.values.get(setting, setting.default)
                if current != self.pending[setting][0]:
                    del self.pending[setting]
                    self.statusline_synced = None
                    self.sync_statusline()
                    self.status = ""
                    return True
            items = [[block_id, True] for block_id in orch_settings.STATUSLINE_BLOCKS]
            self.commit_statusline(items)
            return True
        if token == "s":
            self.save_statusline()
            return True
        return False

    def statusline_preview_line(self):
        values = self.statusline_preview_values
        if values is None:
            values = self.statusline_preview_values = self.statusline_probe()
        segments = []
        for block_id, enabled in self.statusline_items:
            if not enabled:
                continue
            _, _, _, color, icon, _ = STATUSLINE_BY_ID[block_id]
            val = values.get(block_id, "")
            if block_id == "branch" and values.get("worktree"):
                continue
            if block_id == "style" and (not val or val == "default"):
                continue
            if not val:
                continue
            if block_id == "usage" and values.get("usage_preview"):
                segments.append(values["usage_preview"])
                continue
            piece = f"{icon}{clean(val)}"
            segments.append(f"{color}{piece}{RESET}" if color else piece)
        rendered = (
            f" \033[2m|{RESET} ".join(segments)
            if segments
            else f"\033[2m(empty){RESET}"
        )
        return f"Preview: {rendered}"

    # --- input ---

    def current(self):
        return self.rows[self.selected] if self.selected < len(self.rows) else None

    def searching(self):
        return bool(self.filtering or self.filter)

    def show_tab(self, index):
        self.tab = index % len(TABS)
        self.rows = [x for x in self.settings if tab_of(x) == self.tab]
        self.selected, self.top, self.status = 0, 0, ""
        if self.tab == SIDEBAR_TAB:
            self.sidebar.open(self)
        if self.tab == ADVANCED_TAB:
            self.statusline_index = 0
            self.statusline_preview_values = self.statusline_probe()

    def apply_filter(self):
        """The matches from every tab; without a filter, the selected row's tab."""
        chosen = self.current()
        if self.searching():
            wanted = self.filter.lower()
            self.rows = [x for x in self.settings if wanted in x.key.lower()]
        else:
            if chosen:
                self.tab = tab_of(chosen)
            self.rows = [x for x in self.settings if tab_of(x) == self.tab]
        self.selected = self.rows.index(chosen) if chosen in self.rows else 0

    def close_filter(self):
        """Keep the current special-purpose tab when the filter selected no setting."""
        if self.tab in (UPDATE_TAB, DOCTOR_TAB, SIDEBAR_TAB) and not self.filter:
            self.rows = []
        self.filtering, self.filter = False, ""
        self.apply_filter()

    def change(self, action):
        """Enter, space or u on the selected setting."""
        setting = self.current()
        if setting is None:
            return
        reason = self.blocked(setting)
        if reason:
            self.status = reason
            return
        kind, value = editor_kind(setting), self.value(setting)
        if action == "default":
            self.status = self.save(setting, setting.default, value) or self.status
        elif kind == "toggle" and action == "space":
            self.status = self.save(setting, not value, value) or self.status
        elif kind == "cycle" and action == "space":
            choices = ["", *setting.choices]
            chosen = choices[(choices.index(value) + 1) % len(choices)]
            self.status = self.save(setting, chosen, value) or self.status
        elif action != "enter":
            return
        elif setting.key == STATUSLINE_KEY:
            self.filtering, self.filter = False, ""
            self.apply_filter()
            self.statusline_index = 0
            self.statusline_preview_values = self.statusline_probe()
        elif kind in ("list", "checklist"):
            self.editor = Editor(setting, value)
        elif kind in ("toggle", "cycle"):
            choices = [True, False] if kind == "toggle" else ["", *setting.choices]
            self.field = Field(
                value, lambda new: self.save(setting, new, value), choices
            )
        else:

            def done(text):
                try:
                    new = typed_value(setting, text)
                except ValueError as error:
                    return str(error)
                return self.save(setting, new, value)

            self.field = Field(str(value), done)

    def field_key(self, token):
        field = self.field
        if token in "\r\n":
            field.error = field.done(field.text)
            if not field.error:
                self.field = None
        elif field.choices:
            if token in ("left", "right"):
                step = -1 if token == "left" else 1
                index = field.choices.index(field.text) + step
                field.text = field.choices[index % len(field.choices)]
        elif token in ("\x7f", "\b"):
            field.text = field.text[:-1]
        elif token == "\x15":
            field.text = ""
        elif len(token) == 1 and token.isprintable() and len(field.text) < FIELD_MAX:
            field.text += token

    def entry_field(self, position):
        """The field for the list entry at position; None adds one at the end."""
        editor = self.editor

        def done(text):
            if not text:
                return "an entry cannot be empty"
            if position is None:
                editor.items.append(text)
                editor.index = len(editor.items) - 1
            else:
                editor.items[position] = text
            return ""

        self.field = Field(
            "" if position is None else editor.items[position],
            done,
            entry=len(editor.items) if position is None else position,
        )

    def editor_key(self, token):
        editor = self.editor
        if token in ("up", "down"):
            editor.move(-1 if token == "up" else 1)
        elif token == "s":
            items = editor.items
            if editor.checks:
                items = [x for x in editor.setting.choices if x in items]
            editor.error = self.save(editor.setting, items, editor.original)
            if not editor.error:
                self.editor = None
        elif editor.checks:
            if token == " ":
                choice = editor.setting.choices[editor.index]
                if choice in editor.items:
                    editor.items.remove(choice)
                else:
                    editor.items.append(choice)
        elif token == "a":
            if len(editor.items) < LIST_MAX:
                self.entry_field(None)
            else:
                editor.error = f"at most {LIST_MAX} entries"
        elif not editor.items:
            return
        elif token in "\r\n":
            self.entry_field(editor.index)
        elif token == "x":
            del editor.items[editor.index]
            editor.move(0)
        elif token in ("J", "K"):
            old = editor.index
            editor.move(1 if token == "J" else -1)
            items = editor.items
            items[old], items[editor.index] = items[editor.index], items[old]

    def check_code(self):
        """Input can arrive before the next refresh notices new code."""
        if not self.outdated and self.code_changed():
            self.load()

    def key(self, token):
        arrow = ARROW.fullmatch(token)
        shift_arrow = SHIFT_ARROW.fullmatch(token)
        if arrow:
            token = ARROWS[arrow[1]]
        elif shift_arrow:
            token = SHIFT_ARROWS[shift_arrow[1] or shift_arrow[2]]
        elif len(token) != 1:
            return
        self.check_code()
        if self.confirm_close:
            if token == "a":
                self.closing = self.apply()
            elif token == "s":
                self.pending.clear()
                self.unsent.clear()
                self.closing = True
        elif self.field:
            self.field_key(token)
        elif self.editor:
            self.editor_key(token)
        elif self.filtering:
            if token in ("\r", "\n"):
                if self.filter:
                    self.filtering = False
                else:
                    self.close_filter()
            elif token in ("\x7f", "\b"):
                self.filter = self.filter[:-1]
            elif len(token) == 1 and token.isprintable():
                self.filter = (self.filter + token)[:FILTER_MAX]
            self.apply_filter()
        elif self.doctor_open() and not self.outdated and self.doctor.key(token, self):
            return
        elif (
            self.sidebar_open() and not self.outdated and self.sidebar.key(token, self)
        ):
            return
        elif self.in_statusline() and self.statusline_key(token):
            return
        elif token in ("up", "down"):
            step = -1 if token == "up" else 1
            self.selected = min(
                max(0, self.selected + step), max(0, len(self.rows) - 1)
            )
            if self.in_statusline():
                self.statusline_index = 0
            self.status = ""
        elif token == "/":
            self.filtering = True
            self.apply_filter()
        elif token in ("left", "right"):
            if not self.filter:
                self.show_tab(self.tab + (-1 if token == "left" else 1))
        elif token == "q":
            self.request_close()
        elif token == "a":
            self.apply()
        elif token == "r" and (setting := self.current()) in self.pending:
            del self.pending[setting]
            self.load()
            self.status = ""
        elif token == "u" and self.update_open():
            self.load()
            if not self.clone_unknown() and not self.outdated:
                self.updates.update(self.clone())
        else:
            action = {
                "\r": "enter",
                "\n": "enter",
                " ": "space",
                "u": "default",
            }.get(token)
            if action:
                self.change(action)

    def request_close(self):
        self.confirm_close = bool(self.pending or self.unsent)
        self.closing = not self.confirm_close

    def escape(self):
        self.check_code()
        if self.confirm_close:
            self.confirm_close = False
            return
        if self.doctor_open() and not self.outdated and self.doctor.escape():
            return
        if self.field:
            self.field = None
        elif self.editor:
            self.editor, self.status = None, "list changes discarded"
        elif self.filtering or self.filter:
            self.close_filter()
        else:
            self.request_close()

    def click(self, column, line):
        self.check_code()
        if self.confirm_close or self.field or self.editor:
            return
        if line in self.statusline_hits:
            self.selected = self.rows.index(self.statusline_setting())
            self.statusline_index = self.statusline_hits[line]
            self.status = ""
            return
        if line not in self.hits:
            return
        self.selected, self.status = self.hits[line], ""
        if column >= VALUE_COLUMN:
            self.change("enter")

    def feed(self, data):
        tokens, self.buf = split_input(self.buf + data)
        for token in tokens:
            clicked = MOUSE.fullmatch(token)
            if token in ESCAPES:
                self.escape()
            elif clicked:
                self.click(int(clicked[1]), int(clicked[2]))
            else:
                self.key(token)
            if self.closing:
                return
            self.render()

    def lone_escape(self):
        if self.buf == "\x1b":
            self.buf = ""
            self.escape()
            if not self.closing:
                self.render()

    def tick(self):
        size = self.size()
        stale = (
            self.last_refresh is None
            or time.monotonic() - self.last_refresh > REFRESH_S
        )
        self.updates.poll()
        if stale:
            self.load()
        doctor_changed = self.doctor.poll() if self.on_doctor else False
        if (
            doctor_changed
            or stale
            or size != self.shown_size
            or self.update_state() != self.shown_update
        ):
            self.shown_size = size
            self.render()

    # --- screen ---

    def shown(self, setting):
        kind = editor_kind(setting)
        if setting.env in self.environ:
            return f"{clean(self.environ[setting.env])}  env {setting.env} wins"
        value = self.value(setting)
        if kind == "toggle":
            text = "[x] on" if value else "[ ] off"
        elif kind == "cycle":
            text = choice_label(value)
        elif kind == "checklist":
            empty = "(empty)" if setting.key == STATUSLINE_KEY else "automatic"
            text = f"{', '.join(value) or empty} >"
        elif kind == "list":
            text = f"{len(value)} {'entry' if len(value) == 1 else 'entries'} >"
        elif kind == "number":
            text = str(value)
        else:
            text = f'"{value}"'
        return clean(text) + (
            "" if setting in self.values or setting in self.pending else "  default"
        )

    def tab_bar(self, width):
        """The tab names, the active one filled, and the rule under them."""
        chosen = self.current()
        active = tab_of(chosen) if self.searching() and chosen else self.tab
        first = 0
        while True:
            names, used, end = "", 0, 0
            for index, (name, _) in enumerate(TABS[first:], first):
                label = f" {name} "
                used += 1 + len(label)
                if index == active:
                    end = used
                    label = f"{ACTIVE_TAB}{label}{RESET}"
                names += f" {label}"
            if end <= width or first == active:
                return [names, "─" * width]
            first += 1

    def editing_row(self, label, width):
        """label and the open field; a narrow terminal cuts the label, not the field."""
        if width - len(label) < FIELD_ROOM:
            label = label[: max(2, width - FIELD_ROOM) - 1] + " "
        return label + self.field.shown(width - len(label))

    def editor_body(self, width):
        editor, field = self.editor, self.field
        items = list(editor.rows())
        if field and field.entry == len(items):
            items.append("")
        picked = field.entry if field else editor.index
        lines, focus = [editor.setting.name], 0
        for index, item in enumerate(items):
            tick = ""
            if editor.checks:
                tick = "[x] " if item in editor.items else "[ ] "
            mark = ">" if index == picked else " "
            if index == picked:
                focus = len(lines)
            if field and index == picked:
                lines.append(f" {mark} {field.shown(width - 3)}")
            else:
                lines.append(f" {mark} {tick}{clean(item)}")
        if not items:
            lines.append("   (no entries)")
        return lines, focus, {}

    def body(self, width):
        """The scrolling lines, the line to keep visible and {line: row index}."""
        self._block_rows = {}
        if self.editor:
            return self.editor_body(width)
        if self.outdated and (
            self.doctor_open() or (self.update_open() and not self.updates.ran)
        ):
            return [], 0, {}
        if self.sidebar_open():
            return self.sidebar.body()
        if self.doctor_open():
            lines, focus = [], None
            for text in self.doctor.lines():
                if self.doctor.mode == "models" and text.startswith("> "):
                    focus = len(lines)
                lines.extend(wrap(clean(text), width))
            return lines, focus, {}
        if self.update_open():
            shown = [BROKEN_FILE] if self.clone_unknown() else self.updates.lines
            text = [row for x in shown for row in wrap(clean(x), width)]
            return text, 0, {}
        lines, rows, focus = [], {}, 0
        if self.tab == ADVANCED_TAB and not self.searching():
            lines = wrap(f"Settings file: {clean(self.path)}", width)
        group = section = None
        for index, setting in enumerate(self.rows):
            if (
                setting.key == STATUSLINE_KEY
                and self.tab == ADVANCED_TAB
                and not self.searching()
            ):
                continue
            if self.searching() and tab_of(setting) != group:
                group = tab_of(setting)
                lines.append(f"\033[1m{TABS[group][0]}{RESET}")
            if setting.table != section:
                lines.extend(section_headings(section, setting.table, self.searching()))
                section = setting.table
            picked = index == self.selected
            if picked:
                focus = len(lines)
            rows[len(lines)] = index
            label = f"{'>' if picked else ' '} {setting.name} "
            label = f"{label:<{VALUE_COLUMN - 1}}"
            if picked and self.field:
                text = self.editing_row(label, width)
            else:
                text = label + self.shown(setting)
            lines.append(f"\033[7m{text}{RESET}" if picked else text)
        if self.tab == ADVANCED_TAB and not self.searching():
            self.sync_statusline()
            values = self.statusline_preview_values
            if values is None:
                values = self.statusline_preview_values = self.statusline_probe()
            sl_setting = self.statusline_setting()
            heading = f"\033[1m{SECTION_HEADINGS[sl_setting.table]}{RESET}"
            if sl_setting.env in self.environ:
                heading += f"  \033[2menv {sl_setting.env} wins{RESET}"
            lines.extend(["", heading])
            active = self.in_statusline()
            for idx, (block_id, enabled) in enumerate(self.statusline_items):
                _, name, sample, _, _, note = STATUSLINE_BY_ID[block_id]
                picked = active and idx == self.statusline_index
                if picked:
                    focus = len(lines)
                self._block_rows[len(lines)] = idx
                raw = values.get(block_id, "")
                if block_id == "style" and (not raw or raw == "default"):
                    shown = sample
                else:
                    shown = raw or sample
                suffix = f" ({note})" if note else ""
                mark = ">" if picked else " "
                tick = "[x]" if enabled else "[ ]"
                text = f"{mark} {tick} {name:<14} {clean(shown)}{suffix}"
                if picked:
                    lines.append(f"\033[7m{text}{RESET}")
                elif not enabled:
                    lines.append(f"\033[2m{text}{RESET}")
                else:
                    lines.append(text)
            lines.extend(["", self.statusline_preview_line()])
        if not self.rows:
            lines.append("no setting matches")
        return lines, focus, rows

    def footer(self, width, limit):
        """At most limit rows; help rows go first, then the hint."""
        lines = ["─" * width]
        if self.confirm_close:
            hint = CLOSE_HINT if self.pending else RETRY_CLOSE_HINT
            lines += wrap(hint, width)
            if self.pending and self.unsent:
                lines += wrap(
                    "Skip discards new edits and drops the notification. Saved settings stay.",
                    width,
                )
            return lines[:limit]
        error = (self.field and self.field.error) or (self.editor and self.editor.error)
        if error:
            lines += wrap(clean(error), width)[:3]
        help_rows = []
        setting = self.editor.setting if self.editor else self.current()
        if setting:
            help_rows += wrap(HELP[setting.key], width)
            effect = (
                ENV_NOTE
                if setting.env in self.environ
                else EFFECT[APPLIES[setting.key]]
            )
            help_rows += wrap(effect, width)
        if self.field:
            hint = FIELD_HINT if self.field.entry is None else ENTRY_HINT
        elif self.editor:
            hint = CHECK_HINT if self.editor.checks else LIST_HINT
        elif self.doctor_open() and not self.outdated:
            hint = self.doctor.hint()
        elif self.update_open() or self.doctor_open():
            hint = OFFER_HINT if self.offered() else UPDATE_HINT
        elif self.sidebar_open():
            hint = (
                sidebar_tab.DISPLAY_HINT if self.sidebar.display else sidebar_tab.HINT
            )
        elif self.in_statusline():
            hint = STATUSLINE_HINT
        else:
            hint = MAIN_HINT
            if setting in self.pending:
                hint = "r Revert · " + hint
        hints = [f"\033[2m{row}{RESET}" for row in wrap(hint, width)[:2]]
        unapplied = self.unsent.keys() | {setting.key for setting in self.pending}
        if unapplied:
            count = len(unapplied)
            noun = "change" if count == 1 else "changes"
            hints = [f"{count} {noun} not applied", *hints]
        spare = max(0, limit - len(lines) - len(hints))
        return (lines + help_rows[:spare] + hints)[:limit]

    def render(self):
        looking = self.doctor_open() and not self.outdated
        if looking and not self.on_doctor:
            self.doctor.open()
        self.on_doctor = looking
        self.watch_update()
        self.updates.poll()
        if self.error == update_check.INSTALLING and not self.updates.busy():
            self.load()
        self.shown_update = self.update_state()
        size = self.size()
        width, height = size.columns or 80, size.lines or 24
        head = wrap(clean(self.error), width)[:4] if self.error else []
        head += self.tab_bar(width)
        if self.searching():
            head.append(
                f"/ filter: {clean(self.filter)}{'▏' if self.filtering else ''}"
            )
        body, focus, rows = self.body(width)
        room = max(1, height - 1 - len(head))
        footer_limit = max(0, room - (1 if self.confirm_close else 3))
        footer = self.footer(width, footer_limit)
        room = max(1, room - len(footer))
        if focus is None:
            self.doctor.scroll = max(0, min(self.doctor.scroll, len(body) - room))
            self.top = self.doctor.scroll
        else:
            above = 1 if room > 1 else 0
            if self.tab == ADVANCED_TAB and focus < room:
                self.top = 0
            if focus < self.top + above:
                self.top = max(0, focus - above)
            elif focus >= self.top + room:
                self.top = focus - room + 1
            if (
                self.in_statusline()
                and (
                    room >= len(self.statusline_items) + 3
                    or self.statusline_index == len(self.statusline_items) - 1
                )
                and room >= 4
                and len(body) - 1 >= self.top + room
            ):
                self.top = len(body) - room
            self.top = max(0, min(self.top, len(body) - room))
        window = body[self.top : self.top + room]
        self.hits = {
            len(head) + line - self.top + 1: index
            for line, index in rows.items()
            if 0 <= line - self.top < len(window)
        }
        self.statusline_hits = {
            len(head) + line - self.top + 1: idx
            for line, idx in self._block_rows.items()
            if 0 <= line - self.top < len(window)
        }
        lines = [fit(line, width) for line in head + window + footer]
        status = (
            f"\033[{height};1H\033[2m{fit(clean(self.status), width)}{RESET}"
            if self.status
            else ""
        )
        self.out.write("\033[H\033[2J" + "\r\n".join(lines) + status)
        self.out.flush()


def stop(*_):
    sys.exit(143)


def main():
    todo_popup.configure(
        __file__,
        "combinaut.settings",
        "ORCH_SETTINGS_POPUP_TOKEN",
        "settings-popup",
        "settings popup",
    )
    if "--open-popup" in sys.argv[1:]:
        return todo_popup.open_popup(keep_existing=True)
    popup = "--popup" in sys.argv[1:]
    updates = update_check.Updater()
    doctor = doctor_tab.DoctorTab(os.environ)
    try:
        popup_terminal.serve(
            lambda out: App(
                os.environ, out, os.get_terminal_size, updates=updates, doctor=doctor
            ),
            popup,
            stop,
        )
    finally:
        doctor.close()
        updates.close()


if __name__ == "__main__":
    sys.exit(main())
