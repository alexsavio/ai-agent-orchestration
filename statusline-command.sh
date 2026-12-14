#!/bin/bash
# Claude Code status line: model, cwd, git branch, output style, context remaining, AI usage summary.
input=$(cat)

model=$(echo "$input" | jq -r '.model.display_name // empty')
dir=$(echo "$input" | jq -r '.workspace.current_dir // empty')
style=$(echo "$input" | jq -r '.output_style.name // empty')
remaining=$(echo "$input" | jq -r '.context_window.remaining_percentage // empty')
session_id=$(echo "$input" | jq -r '.session_id // empty')
tokens=$(echo "$input" | jq -r '.context_window.current_usage // empty | try (((.input_tokens // 0) + (.cache_creation_input_tokens // 0) + (.cache_read_input_tokens // 0)) | if type == "number" and . == floor then . else empty end) catch empty')

# Context sensors for the Coordinator: token count and remaining percentage per session.
if [ -n "$session_id" ] && [ -n "$remaining" ]; then
  { mkdir -p "$HOME/.claude/context-usage" && printf '%s\n' "$remaining" > "$HOME/.claude/context-usage/$session_id"; } 2>/dev/null \
    || echo "statusline: cannot write $HOME/.claude/context-usage/$session_id" >&2
fi

if [ -n "$session_id" ] && [ -n "$tokens" ]; then
  { mkdir -p "$HOME/.claude/context-usage" && printf '%s\n' "$tokens" > "$HOME/.claude/context-usage/$session_id.tokens"; } 2>/dev/null \
    || echo "statusline: cannot write $HOME/.claude/context-usage/$session_id.tokens" >&2
fi

# The usage sensor stores reported limits and cumulative session cost.
if [ -n "$session_id" ]; then
  usage=$(echo "$input" | jq -c '{
    model: .model.id,
    cost_usd: .cost.total_cost_usd,
    seven_day_pct: .rate_limits.seven_day.used_percentage,
    seven_day_resets_at: .rate_limits.seven_day.resets_at,
    five_hour_pct: .rate_limits.five_hour.used_percentage,
    five_hour_resets_at: .rate_limits.five_hour.resets_at,
    spend_limit_pct: .rate_limits.spend_limit.used_percentage,
    spend_limit_resets_at: .rate_limits.spend_limit.resets_at
  } | with_entries(select(.value != null))' 2>/dev/null)
  if [ -n "$usage" ] && [ "$usage" != "{}" ]; then
    tmp=
    { mkdir -p "$HOME/.claude/context-usage" && tmp=$(mktemp "$HOME/.claude/context-usage/.$session_id.usage.XXXXXX") \
      && printf '%s\n' "$usage" > "$tmp" && mv "$tmp" "$HOME/.claude/context-usage/$session_id.usage"; } 2>/dev/null \
      || { [ -z "$tmp" ] || rm -f "$tmp"; echo "statusline: cannot write $HOME/.claude/context-usage/$session_id.usage" >&2; }
  fi
fi

# Model metadata for worker hard-limit clamping.
if [ -n "$session_id" ]; then
  for field in window model; do
    case $field in
      window) value=$(echo "$input" | jq -r '.context_window.context_window_size // empty') ;;
      model) value=$(echo "$input" | jq -r '.model.id // empty') ;;
    esac
    sensor="$HOME/.claude/context-usage/$session_id.$field"
    if [ -n "$value" ]; then
      # Publish in the same directory so a watcher sees a complete old or new value.
      sensor_tmp=
      if mkdir -p "$(dirname "$sensor")" && sensor_tmp=$(mktemp "$sensor.tmp.XXXXXX"); then
        { printf '%s\n' "$value" >"$sensor_tmp" && mv -f "$sensor_tmp" "$sensor"; } 2>/dev/null || rm -f "$sensor_tmp"
      fi
    else
      rm -f "$sensor"
    fi
  done
fi

# Per-pane current session id for the context watcher.
if [ -n "$session_id" ] && [ -n "${HERDR_PANE_ID:-}" ]; then
  case "$HERDR_PANE_ID" in
    . | .. | */* | *\\* | *[[:space:]]*) ;;
    *)
      case "$session_id" in
        . | .. | */* | *\\* | *[[:space:]]*) ;;
        *)
          pane_dir="$HOME/.claude/context-usage/panes"
          pane_tmp=
          { mkdir -p "$pane_dir" && pane_tmp=$(mktemp "$pane_dir/.$HERDR_PANE_ID.XXXXXX") \
            && printf '%s\n' "$session_id" > "$pane_tmp" && mv -f -- "$pane_tmp" "$pane_dir/$HERDR_PANE_ID"; } 2>/dev/null \
            || { [ -z "$pane_tmp" ] || rm -f -- "$pane_tmp"; echo "statusline: cannot write $pane_dir/$HERDR_PANE_ID" >&2; }
          ;;
      esac
      ;;
  esac
fi

# Run a command in its own process group with a 1-second timeout; emit stdout on exit 0.
run_bounded() {
  local tmp pid watchdog rc=0
  tmp=$(mktemp -d 2>/dev/null) || return 1
  set -m
  "$@" >"$tmp/output" 2>/dev/null &
  pid=$!
  (
    sleep 1
    mkdir "$tmp/finished" || exit 0
    kill -TERM -- "-$pid"
    sleep 0.1
    kill -KILL -- "-$pid"
  ) >/dev/null 2>&1 &
  watchdog=$!
  set +m
  wait "$pid" 2>/dev/null || rc=$?
  if mkdir "$tmp/finished" 2>/dev/null; then
    kill -TERM -- "-$watchdog" 2>/dev/null
    wait "$watchdog" 2>/dev/null
    if [ "$rc" -eq 0 ]; then
      cat "$tmp/output" 2>/dev/null || true
    fi
  else
    wait "$watchdog" 2>/dev/null
    rc=124
  fi
  rm -rf "$tmp"
  return "$rc"
}

config_stamp() {
  local raw sec hms size frac
  if raw=$(stat -L -f '%Fm %z' "$1" 2>/dev/null); then
    case "$raw" in
      [0-9]*.[0-9]*' '[0-9]*)
        printf '%s' "$raw"
        return 0
        ;;
    esac
  fi
  if raw=$(stat -L -c '%Y %y %s' "$1" 2>/dev/null) && [ -n "$raw" ]; then
    read -r sec _ hms _ size <<<"$raw"
    case "$hms" in
      *.*) frac=${hms#*.} ;;
      *) frac="000000000" ;;
    esac
    case "$sec.$frac $size" in
      [0-9]*.[0-9]*' '[0-9]*)
        printf '%s.%s %s' "$sec" "$frac" "$size"
        return 0
        ;;
    esac
  fi
  return 1
}

# Locate orch-settings in ~/.local/bin or next to this script.
find_orch_settings() {
  if [ -x "$HOME/.local/bin/orch-settings" ]; then
    printf '%s' "$HOME/.local/bin/orch-settings"
    return 0
  fi
  local self=${BASH_SOURCE[0]} link sibling
  while [ -L "$self" ]; do
    link=$(readlink "$self")
    case "$link" in /*) self=$link ;; *) self=$(cd "$(dirname "$self")" && pwd)/$link ;; esac
  done
  sibling="$(dirname "$self")/orch-settings"
  [ -x "$sibling" ] || return 1
  printf '%s' "$sibling"
}

load_statusline_blocks() {
  local default_cfg="$HOME/.claude/orchestration.toml"
  local cfg=${ORCH_CONFIG:-$default_cfg}
  local cache="$HOME/.claude/coordinator/statusline-blocks"
  local use_cache=0 stamp="" after_stamp="" cached_stamp=""
  local reader out line raw_val="" found=0 tmp
  local -a parsed=()

  [ -f "$cfg" ] || return 0
  if [ "$cfg" = "$default_cfg" ]; then
    use_cache=1
    stamp=$(config_stamp "$cfg") || stamp=""
  fi

  if [ "$use_cache" -eq 1 ] && [ -n "$stamp" ] && [ -r "$cache" ]; then
    if {
      {
        IFS= read -r cached_stamp || cached_stamp=""
        if [ "$cached_stamp" = "# $stamp" ]; then
          while IFS= read -r line || [ -n "$line" ]; do
            [ -n "$line" ] && parsed+=("$line")
          done
        else
          false
        fi
      } <"$cache"
    } 2>/dev/null; then
      blocks=(${parsed[@]+"${parsed[@]}"})
      return 0
    fi
    parsed=()
  fi

  reader=$(find_orch_settings) || return 0
  out=$(unset ORCH_STATUSLINE_BLOCKS; run_bounded "$reader" "$cfg") || return 0
  while IFS= read -r line; do
    case "$line" in
      ORCH_STATUSLINE_BLOCKS=*)
        raw_val=${line#ORCH_STATUSLINE_BLOCKS=}
        found=1
        break
        ;;
    esac
  done <<<"$out"
  [ "$found" -eq 1 ] || return 0
  if [ -n "$raw_val" ]; then
    IFS=',' read -r -a parsed <<<"$raw_val"
  fi
  if [ "$use_cache" -eq 1 ] && [ -n "$stamp" ]; then
    after_stamp=$(config_stamp "$cfg") || after_stamp=""
    if [ "$after_stamp" = "$stamp" ] && mkdir -p "$(dirname "$cache")" 2>/dev/null && tmp=$(mktemp "$(dirname "$cache")/.statusline-blocks.XXXXXX" 2>/dev/null); then
      if { { printf '# %s\n' "$stamp" && { [ "${#parsed[@]}" -eq 0 ] || printf '%s\n' "${parsed[@]}"; }; } >"$tmp"; } 2>/dev/null && mv -f "$tmp" "$cache" 2>/dev/null; then
        :
      else
        rm -f "$tmp" 2>/dev/null
      fi
    fi
  fi
  blocks=(${parsed[@]+"${parsed[@]}"})
}

blocks=(model context repo worktree branch style usage)
if [ -n "${ORCH_STATUSLINE_BLOCKS+x}" ]; then
  blocks=()
  if [ -n "$ORCH_STATUSLINE_BLOCKS" ]; then
    IFS=',' read -r -a blocks <<<"$ORCH_STATUSLINE_BLOCKS"
  fi
else
  load_statusline_blocks
fi

need_git=0
need_ctx=0
for block in ${blocks[@]+"${blocks[@]}"}; do
  case "$block" in
    repo|worktree|branch) need_git=1 ;;
    context) need_ctx=1 ;;
  esac
done

dir_name=""
if [ "$need_git" -eq 1 ]; then
  dir_name=$(basename "$dir" 2>/dev/null)
fi

# https://host/owner/repo for an ssh, ssh:// or https remote URL, credentials dropped; fails otherwise.
web_url() {
  local u=$1 rest authority host path
  case $u in
    https://*) rest=${u#https://}; authority=${rest%%/*}; host=${authority##*@}; path=${rest#*/} ;;
    ssh://*) rest=${u#ssh://}; authority=${rest%%/*}; host=${authority##*@}; host=${host%%:*}; path=${rest#*/} ;;
    *://*) return 1 ;;
    *:*)
      # [user@]host:path. git's rule: a "/" before the first ":" makes it a local path
      [[ ${u%%:*} != */* ]] || return 1
      host=${u%%:*}; host=${host#*@}; path=${u#*:} ;;
    *) return 1 ;;
  esac
  host=$(printf '%s' "$host" | tr '[:upper:]' '[:lower:]')
  path=${path%/}; path=${path%.git}
  [[ $host == *.* && $path == */* && $path != /* && $path != \~/* && $path != *[@:]* ]] || return 1
  [[ $host != ssh.dev.azure.com ]] || return 1
  rest="https://$host/$path"
  [[ $rest =~ ^[A-Za-z0-9._~/:%+-]+$ ]] || return 1
  printf '%s' "$rest"
}

# Percent-encode everything except unreserved characters and "/".
url_encode() {
  local s=$1 out="" c i
  local LC_ALL=C
  for ((i = 0; i < ${#s}; i++)); do
    c=${s:i:1}
    case $c in
      [A-Za-z0-9._~/-]) out+=$c ;;
      *) out+=$(printf '%%%02X' "$(($(printf '%d' "'$c") & 255))") ;;
    esac
  done
  printf '%s' "$out"
}

# OSC 8 hyperlink: link TEXT to URL; plain TEXT when URL is empty.
link() {
  if [ -n "$1" ]; then printf '\033]8;;%s\a%s\033]8;;\a' "$1" "$2"; else printf '%s' "$2"; fi
}

branch=""
worktree=""
repo_url=""
branch_url=""
if [ "$need_git" -eq 1 ] && [ -n "$dir" ] && git -C "$dir" --no-optional-locks rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  branch=$(git -C "$dir" --no-optional-locks branch --show-current 2>/dev/null)
  toplevel=$(git -C "$dir" --no-optional-locks rev-parse --show-toplevel 2>/dev/null)
  remote=""
  remote_branch=""
  if [ -n "$branch" ]; then
    # git's own upstream rule: empty when there is no usable upstream
    IFS='|' read -r remote merge < <(git -C "$dir" --no-optional-locks for-each-ref --format='%(upstream:remotename)|%(upstream:remoteref)' "refs/heads/$branch" 2>/dev/null)
    remote_branch=${merge#refs/heads/}
    if [ "$remote" = "." ]; then remote=""; remote_branch=""; fi
  fi
  [ -n "$remote" ] || remote=origin
  remote_url=$(git -C "$dir" --no-optional-locks remote get-url "$remote" 2>/dev/null)
  if [ -n "$remote_url" ] && repo_url=$(web_url "$remote_url"); then
    if [ -n "$remote_branch" ]; then
      repo_host=${repo_url#https://}
      repo_host=${repo_host%%/*}
      repo_host=${repo_host%%:*}
      case $repo_host in
        *gitlab*) branch_url="$repo_url/-/tree/$(url_encode "$remote_branch")" ;;
        bitbucket.org) branch_url="$repo_url/src/$(url_encode "$remote_branch")" ;;
        *github*) branch_url="$repo_url/tree/$(url_encode "$remote_branch")" ;;
        *) branch_url="" ;;
      esac
    fi
  else
    repo_url=""
  fi
  if [ -n "$toplevel" ]; then
    dir_name=$(basename "$toplevel")
    # Linked worktree: git-dir differs from git-common-dir; show repo/worktree
    git_dir=$(git -C "$dir" --no-optional-locks rev-parse --absolute-git-dir 2>/dev/null)
    common_dir=$(git -C "$dir" --no-optional-locks rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
    if [ -n "$git_dir" ] && [ -n "$common_dir" ] && [ "$git_dir" != "$common_dir" ]; then
      worktree=$dir_name
      dir_name=$(basename "$(dirname "$common_dir")")
    fi
  fi
fi

ctx=""
if [ "$need_ctx" -eq 1 ] && [ -n "$remaining" ]; then
  pct=$(printf '%.0f' "$remaining" 2>/dev/null || echo "$remaining")
  if [ "$pct" -le 15 ] 2>/dev/null; then
    ctx_color='1;31'
  elif [ "$pct" -le 35 ] 2>/dev/null; then
    ctx_color='1;33'
  else
    ctx_color='0;37'
  fi
  ctx=$(printf '\033[%sm%s%%\033[0m' "$ctx_color" "$pct")
  if [ -n "$tokens" ]; then
    ctx="$ctx $(printf '\033[%sm%sk\033[0m' "$ctx_color" "$(( (tokens + 500) / 1000 ))")"
  fi
fi

segments=()
seen_blocks=" "
for block in ${blocks[@]+"${blocks[@]}"}; do
  case "$block" in
    model|context|repo|worktree|branch|style|usage) ;;
    *) continue ;;
  esac
  case "$seen_blocks" in *" $block "*) continue ;; esac
  seen_blocks="$seen_blocks$block "
  case "$block" in
    model)
      [ -n "$model" ] && segments+=("$(printf '\033[32m%s\033[0m' "$model")")
      ;;
    context)
      [ -n "$ctx" ] && segments+=("$ctx")
      ;;
    repo)
      [ -n "$dir_name" ] && segments+=("$(printf '\033[33m%s\033[0m' "$(link "$repo_url" "$dir_name")")")
      ;;
    worktree)
      # \xef\x90\x82 = U+F402 Nerd Font oct-repo-forked (worktree)
      [ -n "$worktree" ] && segments+=("$(printf '\033[34m\xef\x90\x82 %s\033[0m' "$(link "$branch_url" "$worktree")")")
      ;;
    branch)
      # \xee\x9c\xa5 = U+E725 Nerd Font git-branch (devicons)
      if [ -n "$branch" ] && [ -z "$worktree" ]; then
        segments+=("$(printf '\033[36m\xee\x9c\xa5 %s\033[0m' "$(link "$branch_url" "$branch")")")
      fi
      ;;
    style)
      if [ -n "$style" ] && [ "$style" != "default" ]; then
        segments+=("$(printf '\033[35m%s\033[0m' "$style")")
      fi
      ;;
    usage)
      usage_bin="$HOME/.local/bin/orch-usage"
      if [ -x "$usage_bin" ]; then
        usage_line=$(run_bounded "$usage_bin" --line --color)
        usage_line=${usage_line%%$'\n'*}
        [ -n "$usage_line" ] && segments+=("$usage_line")
      fi
      ;;
  esac
done

output=""
for segment in ${segments[@]+"${segments[@]}"}; do
  if [ -z "$output" ]; then
    output="$segment"
  else
    output="$output $(printf '\033[2m|\033[0m') $segment"
  fi
done

printf '%s\n' "$output"
