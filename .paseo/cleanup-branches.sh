#!/usr/bin/env bash
# Paseo worktree teardown and merged local branch cleanup helper.
#
# Modes:
#   --teardown            Safe worktree archive hook (always exits 0 on non-fatal issues).
#   --prune [--dry-run]   Manual cleanup of merged local branches not checked out in any worktree.

set -u
unset CDPATH GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES

# List only disposable, non-overlapping directories relative to the worktree.
# Including __pycache__ also enables discovery to depth four.
CACHE_PATHS=(build build-clangd node_modules frontend/node_modules frontend/dist __pycache__)
# Keep network sync off in MCP-only repositories. Local fixtures can still fetch.
ALLOW_NETWORK_FETCH=0

MODE=""
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage:
  cleanup-branches.sh --teardown
  cleanup-branches.sh --prune [--dry-run]
EOF
}

log() {
  printf '[paseo-cleanup] %s\n' "$*"
}

warn() {
  printf '[paseo-cleanup] WARN: %s\n' "$*" >&2
}

is_protected_branch() {
  local branch="$1"
  local default_branch="$2"
  case "$branch" in
    "$default_branch"|main|master)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

detect_default_branch() {
  local origin_head_ref=""
  if origin_head_ref=$(git symbolic-ref --quiet refs/remotes/origin/HEAD 2>/dev/null); then
    case "$origin_head_ref" in
      refs/remotes/origin/?*)
        printf '%s\n' "${origin_head_ref#refs/remotes/origin/}"
        return 0
        ;;
    esac
  fi

  if git show-ref --verify --quiet refs/remotes/origin/main 2>/dev/null || git show-ref --verify --quiet refs/heads/main 2>/dev/null; then
    printf 'main\n'
    return 0
  fi

  if git show-ref --verify --quiet refs/remotes/origin/master 2>/dev/null || git show-ref --verify --quiet refs/heads/master 2>/dev/null; then
    printf 'master\n'
    return 0
  fi

  printf 'main\n'
}

resolve_head_branch_into() {
  local __out_var="$1"
  local __repo_dir="${2:-}"
  printf -v "$__out_var" '%s' ""

  local __head_ref=""
  if [ -n "$__repo_dir" ]; then
    __head_ref=$(git -C "$__repo_dir" symbolic-ref --quiet HEAD 2>/dev/null || true)
  else
    __head_ref=$(git symbolic-ref --quiet HEAD 2>/dev/null || true)
  fi

  case "$__head_ref" in
    refs/heads/?*)
      printf -v "$__out_var" '%s' "${__head_ref#refs/heads/}"
      return 0
      ;;
  esac

  return 1
}

capture_trimmed_line() {
  local __out_var="$1"
  shift
  local __raw=""
  if ! __raw=$("$@" 2>/dev/null && printf x); then
    printf -v "$__out_var" '%s' ""
    return 1
  fi
  __raw="${__raw%x}"
  __raw="${__raw%$'\n'}"
  printf -v "$__out_var" '%s' "$__raw"
  return 0
}

canonical_dir_into() {
  local __out_var="$1"
  local __target="${2:-}"
  printf -v "$__out_var" '%s' ""
  if [ -z "$__target" ]; then
    return 1
  fi
  local __raw=""
  if ! __raw=$(cd -P -- "$__target" >/dev/null 2>&1 && pwd -P && printf x); then
    return 1
  fi
  __raw="${__raw%x}"
  __raw="${__raw%$'\n'}"
  if [ -z "$__raw" ]; then
    return 1
  fi
  printf -v "$__out_var" '%s' "$__raw"
  return 0
}

canonical_dir_from_into() {
  local __out_var="$1"
  local __base_dir="${2:-}"
  local __target="${3:-}"
  printf -v "$__out_var" '%s' ""
  if [ -z "$__base_dir" ] || [ -z "$__target" ]; then
    return 1
  fi
  local __raw=""
  if ! __raw=$(cd -P -- "$__base_dir" >/dev/null 2>&1 && cd -P -- "$__target" >/dev/null 2>&1 && pwd -P && printf x); then
    return 1
  fi
  __raw="${__raw%x}"
  __raw="${__raw%$'\n'}"
  if [ -z "$__raw" ]; then
    return 1
  fi
  printf -v "$__out_var" '%s' "$__raw"
  return 0
}

registered_primary_worktree_dir_into() {
  local __out_var="$1"
  local __common_dir="${2:-}"
  printf -v "$__out_var" '%s' ""
  if [ -z "$__common_dir" ] || [ ! -d "$__common_dir" ]; then
    return 1
  fi

  local rec=""
  local main_wt_raw=""
  local is_bare=0
  while IFS= read -r -d '' rec; do
    if [ -z "$rec" ]; then
      break
    fi
    case "$rec" in
      "worktree "*)
        if [ -z "$main_wt_raw" ]; then
          main_wt_raw="${rec#worktree }"
        fi
        ;;
      bare)
        is_bare=1
        ;;
    esac
  done < <(git --git-dir="$__common_dir" worktree list --porcelain -z 2>/dev/null || true)

  if [ "$is_bare" -eq 1 ] || [ -z "$main_wt_raw" ]; then
    return 1
  fi

  canonical_dir_into "$__out_var" "$main_wt_raw"
}

is_registered_linked_worktree_dir() {
  local target_wt_dir="${1:-}"
  local common_dir="${2:-}"
  if [ -z "$target_wt_dir" ] || [ -z "$common_dir" ] || [ ! -d "$common_dir" ]; then
    return 1
  fi

  local rec=""
  local stanza_idx=0
  local wt_raw=""
  local wt_canon=""
  while IFS= read -r -d '' rec; do
    if [ -z "$rec" ]; then
      if [ "$stanza_idx" -ge 1 ] && [ -n "$wt_raw" ]; then
        canonical_dir_into wt_canon "$wt_raw" || true
        if [ -n "$wt_canon" ] && [ "$wt_canon" = "$target_wt_dir" ] && [[ "$wt_canon" -ef "$target_wt_dir" ]]; then
          return 0
        fi
      fi
      wt_raw=""
      stanza_idx=$((stanza_idx + 1))
      continue
    fi
    case "$rec" in
      "worktree "*)
        wt_raw="${rec#worktree }"
        ;;
    esac
  done < <(git --git-dir="$common_dir" worktree list --porcelain -z 2>/dev/null || true)

  if [ "$stanza_idx" -ge 1 ] && [ -n "$wt_raw" ]; then
    canonical_dir_into wt_canon "$wt_raw" || true
    if [ -n "$wt_canon" ] && [ "$wt_canon" = "$target_wt_dir" ] && [[ "$wt_canon" -ef "$target_wt_dir" ]]; then
      return 0
    fi
  fi

  return 1
}

is_linked_worktree_root() {
  if [ ! -f .git ] || [ -L .git ]; then
    return 1
  fi

  if [ "$(git rev-parse --is-inside-work-tree 2>/dev/null || true)" != "true" ]; then
    return 1
  fi

  local cdup=""
  if ! capture_trimmed_line cdup git rev-parse --show-cdup; then
    return 1
  fi
  if [ -n "$cdup" ]; then
    return 1
  fi

  local cur_dir=""
  local top_raw=""
  local top_dir=""
  canonical_dir_into cur_dir "." || return 1
  capture_trimmed_line top_raw git rev-parse --show-toplevel || return 1
  canonical_dir_into top_dir "$top_raw" || return 1
  if [ -z "$cur_dir" ] || [ "$cur_dir" != "$top_dir" ] || [[ ! . -ef "$top_dir" ]]; then
    return 1
  fi

  local git_raw=""
  local common_raw=""
  local git_dir=""
  local common_dir=""
  capture_trimmed_line git_raw git rev-parse --git-dir || return 1
  capture_trimmed_line common_raw git rev-parse --git-common-dir || return 1
  canonical_dir_into git_dir "$git_raw" || return 1
  canonical_dir_into common_dir "$common_raw" || return 1
  if [ -z "$git_dir" ] || [ -z "$common_dir" ] || [ "$git_dir" = "$common_dir" ] || [[ "$git_dir" -ef "$common_dir" ]]; then
    return 1
  fi

  if [ ! -f "$git_dir/gitdir" ] || [ -L "$git_dir/gitdir" ] || [ ! -f "$git_dir/commondir" ] || [ -L "$git_dir/commondir" ]; then
    return 1
  fi

  local wt_parent=""
  local expected_wt_parent=""
  canonical_dir_from_into wt_parent "$git_dir" ".." || return 1
  canonical_dir_into expected_wt_parent "$common_dir/worktrees" || return 1
  if [ -z "$wt_parent" ] || [ -z "$expected_wt_parent" ] || [ "$wt_parent" != "$expected_wt_parent" ] || [[ ! "$wt_parent" -ef "$expected_wt_parent" ]]; then
    return 1
  fi

  local recorded_gitfile=""
  IFS= read -r -d '' recorded_gitfile < "$git_dir/gitdir" || true
  recorded_gitfile="${recorded_gitfile%$'\n'}"
  recorded_gitfile="${recorded_gitfile%$'\r'}"
  local recorded_wt_raw=""
  case "$recorded_gitfile" in
    .git)
      recorded_wt_raw="."
      ;;
    */.git)
      recorded_wt_raw="${recorded_gitfile%/.git}"
      if [ -z "$recorded_wt_raw" ]; then
        recorded_wt_raw="/"
      fi
      ;;
    *)
      return 1
      ;;
  esac

  local recorded_wt_dir=""
  canonical_dir_from_into recorded_wt_dir "$git_dir" "$recorded_wt_raw" || return 1
  if [ -z "$recorded_wt_dir" ] || [ "$recorded_wt_dir" != "$cur_dir" ] || [[ ! . -ef "$recorded_wt_dir" ]] || [[ ! ./.git -ef "$recorded_wt_dir/.git" ]]; then
    return 1
  fi

  if ! is_registered_linked_worktree_dir "$cur_dir" "$common_dir"; then
    return 1
  fi

  return 0
}

is_same_repo_primary_checkout() {
  local candidate="${1:-}"
  local expected_common_dir="${2:-}"
  if [ -z "$candidate" ] || [ -z "$expected_common_dir" ]; then
    return 1
  fi

  local cand_dir=""
  canonical_dir_into cand_dir "$candidate" || return 1
  if [ -z "$cand_dir" ] || [[ ! "$candidate" -ef "$cand_dir" ]]; then
    return 1
  fi

  if [ ! -d "$cand_dir/.git" ] || [ -L "$cand_dir/.git" ]; then
    return 1
  fi

  local cand_dotgit=""
  canonical_dir_into cand_dotgit "$cand_dir/.git" || return 1
  if [ -z "$cand_dotgit" ] || [ "$cand_dotgit" != "$expected_common_dir" ] || [[ ! "$cand_dir/.git" -ef "$expected_common_dir" ]]; then
    return 1
  fi

  if [ "$(git --git-dir="$expected_common_dir" rev-parse --is-bare-repository 2>/dev/null || true)" != "false" ]; then
    return 1
  fi

  local core_wt=""
  local cfg_rc=0
  capture_trimmed_line core_wt git --git-dir="$expected_common_dir" config --get core.worktree || cfg_rc=$?
  if [ "$cfg_rc" -eq 0 ]; then
    local core_wt_canon=""
    canonical_dir_from_into core_wt_canon "$expected_common_dir" "$core_wt" || return 1
    if [ -z "$core_wt_canon" ] || [ "$core_wt_canon" != "$cand_dir" ] || [[ ! "$core_wt_canon" -ef "$cand_dir" ]]; then
      return 1
    fi
  elif [ "$cfg_rc" -ne 1 ]; then
    return 1
  fi

  if [ "$(git -C "$cand_dir" rev-parse --is-inside-work-tree 2>/dev/null || true)" != "true" ]; then
    return 1
  fi

  local cand_top_raw=""
  local cand_top=""
  capture_trimmed_line cand_top_raw git -C "$cand_dir" rev-parse --show-toplevel || return 1
  canonical_dir_from_into cand_top "$cand_dir" "$cand_top_raw" || return 1
  if [ -z "$cand_top" ] || [ "$cand_dir" != "$cand_top" ] || [[ ! "$cand_dir" -ef "$cand_top" ]]; then
    return 1
  fi

  local cand_git_raw=""
  local cand_git=""
  local cand_common_raw=""
  local cand_common=""
  capture_trimmed_line cand_git_raw git -C "$cand_dir" rev-parse --git-dir || return 1
  canonical_dir_from_into cand_git "$cand_dir" "$cand_git_raw" || return 1
  capture_trimmed_line cand_common_raw git -C "$cand_dir" rev-parse --git-common-dir || return 1
  canonical_dir_from_into cand_common "$cand_dir" "$cand_common_raw" || return 1
  if [ -z "$cand_git" ] || [ -z "$cand_common" ]; then
    return 1
  fi

  if [ "$cand_common" != "$expected_common_dir" ] || [ "$cand_git" != "$cand_common" ] || [[ ! "$cand_git" -ef "$expected_common_dir" ]]; then
    return 1
  fi

  local registered_primary=""
  registered_primary_worktree_dir_into registered_primary "$expected_common_dir" || return 1
  if [ -z "$registered_primary" ] || [ "$registered_primary" != "$cand_dir" ] || [[ ! "$registered_primary" -ef "$cand_dir" ]]; then
    return 1
  fi

  return 0
}

is_verified_current_worktree() {
  if [ "$(git rev-parse --is-inside-work-tree 2>/dev/null || true)" != "true" ]; then
    return 1
  fi

  local cdup=""
  capture_trimmed_line cdup git rev-parse --show-cdup || return 1
  local rel_root="."
  if [ -n "$cdup" ]; then
    rel_root="$cdup"
  fi

  local top_raw=""
  local top_from_show=""
  local top_dir=""
  capture_trimmed_line top_raw git rev-parse --show-toplevel || return 1
  canonical_dir_into top_from_show "$top_raw" || return 1
  canonical_dir_into top_dir "$rel_root" || return 1
  if [ -z "$top_dir" ] || [ "$top_dir" != "$top_from_show" ] || [[ ! "$rel_root" -ef "$top_from_show" ]]; then
    return 1
  fi

  local common_raw=""
  local common_dir=""
  capture_trimmed_line common_raw git rev-parse --git-common-dir || return 1
  canonical_dir_into common_dir "$common_raw" || return 1
  if [ -z "$common_dir" ]; then
    return 1
  fi

  if is_same_repo_primary_checkout "$top_dir" "$common_dir" && [[ "$rel_root" -ef "$top_dir" ]]; then
    return 0
  fi

  if (cd -P -- "$rel_root" >/dev/null 2>&1 && is_linked_worktree_root); then
    return 0
  fi

  return 1
}

resolve_primary_checkout_into() {
  local __out_var="$1"
  printf -v "$__out_var" '%s' ""

  local expected_common_raw=""
  local expected_common_dir=""
  capture_trimmed_line expected_common_raw git rev-parse --git-common-dir || return 1
  canonical_dir_into expected_common_dir "$expected_common_raw" || return 1
  if [ -z "$expected_common_dir" ]; then
    return 1
  fi

  local candidate="${PASEO_SOURCE_CHECKOUT_PATH:-}"
  if [ -n "$candidate" ]; then
    if is_same_repo_primary_checkout "$candidate" "$expected_common_dir"; then
      canonical_dir_into "$__out_var" "$candidate"
      return $?
    fi
    warn "Ignoring PASEO_SOURCE_CHECKOUT_PATH ($candidate): not the primary checkout for this repository."
  fi

  if [ "${expected_common_dir##*/}" = ".git" ]; then
    candidate="${expected_common_dir%/.git}"
    if [ -z "$candidate" ]; then
      candidate="/"
    fi
    if is_same_repo_primary_checkout "$candidate" "$expected_common_dir"; then
      canonical_dir_into "$__out_var" "$candidate"
      return $?
    fi
  fi

  local rec=""
  local wt_path=""
  while IFS= read -r -d '' rec; do
    case "$rec" in
      "worktree "*)
        wt_path="${rec#worktree }"
        if is_same_repo_primary_checkout "$wt_path" "$expected_common_dir"; then
          canonical_dir_into "$__out_var" "$wt_path"
          return $?
        fi
        ;;
    esac
  done < <(git worktree list --porcelain -z 2>/dev/null || true)

  return 1
}

sync_origin_best_effort() {
  if [ "$DRY_RUN" -eq 1 ]; then
    return 0
  fi

  local url=""
  url=$(git remote get-url origin 2>/dev/null) || return 0
  command -v timeout >/dev/null 2>&1 || return 0
  if [ "$ALLOW_NETWORK_FETCH" = 0 ]; then
    case "$url" in
      /*|./*|../*) ;;
      *) return 0 ;;
    esac
    GIT_ALLOW_PROTOCOL=file GIT_TERMINAL_PROMPT=0 timeout 10 git fetch --prune --quiet origin >/dev/null 2>&1 || true
  else
    GIT_TERMINAL_PROMPT=0 timeout 10 git fetch --prune --quiet origin >/dev/null 2>&1 || true
  fi
}

fast_forward_primary_checkout() {
  local default_branch="$1"
  local primary_dir=""
  resolve_primary_checkout_into primary_dir || true
  if [ -z "$primary_dir" ] || [ ! -d "$primary_dir" ]; then
    return 0
  fi

  local origin_ref="refs/remotes/origin/$default_branch"
  local remote_sha=""
  remote_sha=$(git -C "$primary_dir" show-ref --verify -s "$origin_ref" 2>/dev/null || true)
  if [ -z "$remote_sha" ]; then
    return 0
  fi

  local primary_branch=""
  if ! resolve_head_branch_into primary_branch "$primary_dir" || [ "$primary_branch" != "$default_branch" ]; then
    return 0
  fi

  local primary_status=""
  if ! primary_status=$(
    git --no-optional-locks -C "$primary_dir" status --porcelain --untracked-files=normal --ignore-submodules=none 2>/dev/null
  ); then
    return 0
  fi
  if [ -n "$primary_status" ]; then
    log "Primary checkout is dirty; skipping fast-forward of $default_branch."
    return 0
  fi

  local local_sha=""
  local_sha=$(git -C "$primary_dir" show-ref --verify -s "refs/heads/$default_branch" 2>/dev/null || true)
  if [ -z "$local_sha" ] || [ "$local_sha" = "$remote_sha" ]; then
    return 0
  fi

  if ! git -C "$primary_dir" merge-base --is-ancestor "$local_sha" "$remote_sha" 2>/dev/null; then
    log "Primary checkout $default_branch diverged from origin/$default_branch; skipping fast-forward."
    return 0
  fi

  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would fast-forward primary checkout $default_branch to origin/$default_branch (${remote_sha:0:7})."
    return 0
  fi

  if git -C "$primary_dir" merge --ff-only --no-overwrite-ignore --quiet "$remote_sha" >/dev/null 2>&1; then
    log "Fast-forwarded primary checkout $default_branch to origin/$default_branch (${remote_sha:0:7})."
  else
    log "Skipped fast-forward of primary checkout $default_branch (would overwrite local files or merge refused)."
  fi
}

is_branch_checked_out() {
  local target_branch="$1"
  local rec=""
  while IFS= read -r -d '' rec; do
    if [ "$rec" = "branch refs/heads/$target_branch" ]; then
      return 0
    fi
  done < <(git worktree list --porcelain -z 2>/dev/null || true)
  return 1
}

is_merged_into_default() {
  local commit_sha="$1"
  local default_branch="$2"

  if [ -z "$commit_sha" ]; then
    return 1
  fi

  local target_sha=""
  target_sha=$(git show-ref --verify -s "refs/remotes/origin/$default_branch" 2>/dev/null || true)
  if [ -n "$target_sha" ] && git merge-base --is-ancestor "$commit_sha" "$target_sha" 2>/dev/null; then
    return 0
  fi

  target_sha=$(git show-ref --verify -s "refs/heads/$default_branch" 2>/dev/null || true)
  if [ -n "$target_sha" ] && git merge-base --is-ancestor "$commit_sha" "$target_sha" 2>/dev/null; then
    return 0
  fi

  return 1
}

safe_delete_branch() {
  local branch="$1"
  local expected_sha="$2"
  local default_branch="$3"

  if [ -z "$branch" ] || is_protected_branch "$branch" "$default_branch"; then
    return 1
  fi

  if is_branch_checked_out "$branch"; then
    return 1
  fi

  local current_sha=""
  current_sha=$(git show-ref --verify -s "refs/heads/$branch" 2>/dev/null || true)
  if [ -z "$current_sha" ] || [ "$current_sha" != "$expected_sha" ]; then
    return 1
  fi

  if ! is_merged_into_default "$current_sha" "$default_branch"; then
    return 1
  fi

  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would delete merged branch $branch (${current_sha:0:7})."
    return 0
  fi

  if git branch -d --quiet -- "$branch" >/dev/null 2>&1; then
    log "Deleted merged branch $branch (${current_sha:0:7})."
    return 0
  fi

  # Fallback when HEAD is not yet on origin/<default> (e.g. dirty primary checkout):
  # re-verify SHA and worktree safety immediately before deleting.
  if is_branch_checked_out "$branch"; then
    return 1
  fi
  current_sha=$(git show-ref --verify -s "refs/heads/$branch" 2>/dev/null || true)
  if [ -z "$current_sha" ] || [ "$current_sha" != "$expected_sha" ]; then
    return 1
  fi
  if ! is_merged_into_default "$current_sha" "$default_branch"; then
    return 1
  fi

  if git branch -D --quiet -- "$branch" >/dev/null 2>&1; then
    log "Deleted merged branch $branch (${current_sha:0:7})."
    return 0
  fi

  return 1
}

is_bare_git_dir() {
  local dir="$1"
  if [ -L "$dir" ] || [ ! -d "$dir" ]; then
    return 1
  fi
  if { [ -f "$dir/HEAD" ] || [ -L "$dir/HEAD" ]; } && [ -d "$dir/objects" ] && [ -d "$dir/refs" ]; then
    return 0
  fi
  return 1
}

is_exact_gitlink() {
  local rel_path="$1"
  while [ "${rel_path#./}" != "$rel_path" ]; do
    rel_path="${rel_path#./}"
  done
  while [ "${rel_path%/}" != "$rel_path" ]; do
    rel_path="${rel_path%/}"
  done
  if [ -z "$rel_path" ]; then
    return 1
  fi

  local rec=""
  while IFS= read -r -d '' rec; do
    case "$rec" in
      "160000 "*$'\t'"$rel_path")
        return 0
        ;;
    esac
  done < <(git --literal-pathspecs ls-files --stage -z -- "$rel_path" 2>/dev/null || true)

  if git rev-parse --verify --quiet HEAD >/dev/null 2>&1; then
    while IFS= read -r -d '' rec; do
      case "$rec" in
        "160000 commit "*$'\t'"$rel_path")
          return 0
          ;;
      esac
    done < <(git --literal-pathspecs ls-tree -z HEAD -- "$rel_path" 2>/dev/null || true)
  fi

  return 1
}

has_nested_repo_or_gitlink_ancestor() {
  local rel_path="$1"
  while [ "${rel_path#./}" != "$rel_path" ]; do
    rel_path="${rel_path#./}"
  done
  while [ "${rel_path%/}" != "$rel_path" ]; do
    rel_path="${rel_path%/}"
  done
  if [ -z "$rel_path" ]; then
    return 0
  fi

  local remaining="$rel_path"
  local part=""
  local prefix=""
  while [ -n "$remaining" ]; do
    part="${remaining%%/*}"
    if [ -z "$prefix" ]; then
      prefix="$part"
    else
      prefix="$prefix/$part"
    fi
    if [ -L "$prefix" ] || [ -e "$prefix/.git" ] || [ -L "$prefix/.git" ] || is_bare_git_dir "$prefix" || is_exact_gitlink "$prefix"; then
      return 0
    fi
    if [ "$remaining" = "$part" ]; then
      break
    fi
    remaining="${remaining#*/}"
  done

  return 1
}

# Return codes:
#   0: nested repository boundary exists beneath $1
#   1: confirmed no nested repository boundary beneath $1
#   2: inspection failed (fail closed: preserve directory)
check_nested_repo_descendants() {
  local rel_path="$1"
  while [ "${rel_path#./}" != "$rel_path" ]; do
    rel_path="${rel_path#./}"
  done
  while [ "${rel_path%/}" != "$rel_path" ]; do
    rel_path="${rel_path%/}"
  done
  if [ -z "$rel_path" ]; then
    return 2
  fi
  if [ -L "$rel_path" ] || [ ! -d "$rel_path" ]; then
    return 1
  fi
  if [ ! -r "$rel_path" ] || [ ! -x "$rel_path" ]; then
    return 2
  fi

  local find_root="$rel_path"
  case "$find_root" in
    -*)
      find_root="./$find_root"
      ;;
  esac

  local found_repo=""
  # shellcheck disable=SC2016
  if ! found_repo=$(
    find -P "$find_root" \
      \( -name '.git' -prune -print \) \
      -o \
      \( -name 'HEAD' \( -type f -o -type l \) -exec sh -c '
        for h do
          d=${h%/HEAD}
          if [ -d "$d/objects" ] && [ -d "$d/refs" ]; then
            printf "1\n"
          fi
        done
      ' sh {} + \) 2>/dev/null
  ); then
    return 2
  fi

  if [ -n "$found_repo" ]; then
    return 0
  fi

  return 1
}

path_has_tracked_content() {
  local rel_path="$1"
  while [ "${rel_path#./}" != "$rel_path" ]; do
    rel_path="${rel_path#./}"
  done
  while [ "${rel_path%/}" != "$rel_path" ]; do
    rel_path="${rel_path%/}"
  done
  if [ -z "$rel_path" ]; then
    return 0
  fi

  local ls_rc=0
  git --literal-pathspecs ls-files --error-unmatch -- "$rel_path" >/dev/null 2>&1 || ls_rc=$?
  if [ "$ls_rc" -eq 0 ] || [ "$ls_rc" -ne 1 ]; then
    return 0
  fi

  if git rev-parse --verify --quiet HEAD >/dev/null 2>&1; then
    local tree_out=""
    if ! tree_out=$(git --literal-pathspecs ls-tree HEAD -- "$rel_path" 2>/dev/null); then
      return 0
    fi
    if [ -n "$tree_out" ]; then
      return 0
    fi
  else
    if ! git symbolic-ref --quiet HEAD >/dev/null 2>&1; then
      return 0
    fi
  fi

  return 1
}

path_has_symlink_component() {
  local rel="$1"
  local cursor="."
  local part=""
  local rest="$rel"

  while [ "${rest#./}" != "$rest" ]; do
    rest="${rest#./}"
  done
  while [ -n "$rest" ]; do
    part="${rest%%/*}"
    if [ "$part" = "$rest" ]; then
      rest=""
    else
      rest="${rest#*/}"
    fi
    case "$part" in
      ""|".") continue ;;
    esac
    cursor="$cursor/$part"
    if [ -L "$cursor" ]; then
      return 0
    fi
    if [ ! -e "$cursor" ]; then
      return 1
    fi
  done
  return 1
}

clean_cache_entry() {
  local target="$1"
  while [ "${target#./}" != "$target" ]; do
    target="${target#./}"
  done
  while [ "${target%/}" != "$target" ]; do
    target="${target%/}"
  done
  if [ -z "$target" ]; then
    return 0
  fi
  if path_has_symlink_component "$target"; then
    return 0
  fi
  if [ ! -e "$target" ] && [ ! -L "$target" ]; then
    return 0
  fi
  if has_nested_repo_or_gitlink_ancestor "$target"; then
    return 0
  fi

  local has_tracked=0
  if ! path_has_tracked_content "$target"; then
    has_tracked=1
  fi

  local nested_rc=0
  check_nested_repo_descendants "$target" || nested_rc=$?
  if [ "$nested_rc" -eq 2 ]; then
    return 0
  fi

  if [ "$has_tracked" -ne 0 ] && [ "$nested_rc" -eq 1 ]; then
    rm -rf -- "$target" 2>/dev/null || true
    return 0
  fi

  if [ ! -d "$target" ] || [ -L "$target" ] || [ ! -r "$target" ] || [ ! -x "$target" ]; then
    return 0
  fi

  local find_target="$target"
  case "$find_target" in
    -*)
      find_target="./$find_target"
      ;;
  esac

  local child=""
  while IFS= read -r -d '' child; do
    clean_cache_entry "$child"
  done < <(find -P "$find_target" -mindepth 1 -maxdepth 1 -print0 2>/dev/null || true)
}

clean_worktree_caches() {
  local cache_path="" other="" discover=0
  local -a prune=(-name .git)
  # Validate the entire list before cleaning. Overlaps could retry failed scans.
  for cache_path in "${CACHE_PATHS[@]}"; do
    case "/$cache_path/" in
      *//*|*/./*|*/../*|*/.git/*) warn "Unsafe cache path; skipping cleanup."; return 0 ;;
    esac
    if [[ ! "$cache_path" =~ ^[a-zA-Z0-9_./-]+$ ]]; then
      warn "Invalid cache path; skipping cleanup."
      return 0
    fi
    for other in "${CACHE_PATHS[@]}"; do
      if [[ "$cache_path" == "$other/"* ]]; then
        warn "Overlapping cache paths; skipping cleanup."
        return 0
      fi
    done
    prune+=(-o -path "./$cache_path")
    if [ "$cache_path" = __pycache__ ]; then discover=1; fi
  done
  for cache_path in "${CACHE_PATHS[@]}"; do
    if [ -d "$cache_path" ] && [ ! -L "$cache_path" ]; then
      clean_cache_entry "$cache_path"
    fi
  done
  [ "$discover" -eq 1 ] || return 0
  while IFS= read -r -d '' cache_path; do
    clean_cache_entry "$cache_path"
  done < <(
    find -P . -maxdepth 4 \( "${prune[@]}" \) -prune -o \
      -type d -name '__pycache__' -prune -print0 2>/dev/null || true
  )
}

run_teardown() {
  if ! is_linked_worktree_root; then
    log "Not a linked Git worktree root; skipped cache and branch cleanup."
    return 0
  fi

  clean_worktree_caches

  sync_origin_best_effort

  local default_branch=""
  default_branch=$(detect_default_branch)

  fast_forward_primary_checkout "$default_branch"

  local current_branch=""
  resolve_head_branch_into current_branch || true

  if [ -n "$current_branch" ]; then
    if is_protected_branch "$current_branch" "$default_branch"; then
      log "Current branch $current_branch is protected; preserving."
    else
      local head_sha=""
      head_sha=$(git show-ref --verify -s "refs/heads/$current_branch" 2>/dev/null || true)

      if ! git diff --ignore-submodules=none --quiet 2>/dev/null || ! git diff --cached --ignore-submodules=none --quiet 2>/dev/null; then
        log "Uncommitted tracked changes detected on $current_branch; preserving branch."
      elif [ -n "$head_sha" ] && is_merged_into_default "$head_sha" "$default_branch"; then
        if git checkout --detach --quiet HEAD 2>/dev/null; then
          safe_delete_branch "$current_branch" "$head_sha" "$default_branch" || \
            log "Detached HEAD but could not delete $current_branch; preserving."
        else
          log "Could not detach HEAD from $current_branch; preserving branch."
        fi
      else
        log "Branch $current_branch is not confirmed merged into $default_branch; preserving."
      fi
    fi
  fi

  # Sweep other historical branches that are merged, unused by any active worktree, and [gone] on origin.
  local branch=""
  local sha=""
  local upstream_ref=""
  local remote_name=""
  local track=""
  while IFS=$'\x1f' read -r branch sha upstream_ref remote_name track; do
    [ -z "$branch" ] && continue
    if [ -z "$upstream_ref" ] || [ "$remote_name" != "origin" ] || [ "$track" != "gone" ]; then
      continue
    fi
    if is_protected_branch "$branch" "$default_branch"; then
      continue
    fi
    if is_branch_checked_out "$branch"; then
      continue
    fi
    if is_merged_into_default "$sha" "$default_branch"; then
      safe_delete_branch "$branch" "$sha" "$default_branch" || true
    fi
  done < <(
    LC_ALL=C git for-each-ref \
      --format=$'%(refname:lstrip=2)\x1f%(objectname)\x1f%(upstream)\x1f%(upstream:remotename)\x1f%(upstream:track,nobracket)' \
      refs/heads 2>/dev/null || true
  )

  return 0
}

run_prune() {
  if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    warn "Current directory is not inside a Git working tree."
    return 1
  fi

  if ! is_verified_current_worktree; then
    warn "Current working tree is not a registered checkout of this repository."
    return 1
  fi

  if [ "$DRY_RUN" -eq 0 ]; then
    sync_origin_best_effort
  fi

  local default_branch=""
  default_branch=$(detect_default_branch)

  fast_forward_primary_checkout "$default_branch"

  local cleaned=0
  local branch=""
  local sha=""
  while IFS=$'\x1f' read -r branch sha; do
    [ -z "$branch" ] && continue
    if is_protected_branch "$branch" "$default_branch"; then
      continue
    fi
    if is_branch_checked_out "$branch"; then
      continue
    fi
    if is_merged_into_default "$sha" "$default_branch"; then
      if safe_delete_branch "$branch" "$sha" "$default_branch"; then
        cleaned=$((cleaned + 1))
      fi
    fi
  done < <(git for-each-ref --format=$'%(refname:lstrip=2)\x1f%(objectname)' refs/heads 2>/dev/null || true)

  if [ "$cleaned" -eq 0 ]; then
    if [ "$DRY_RUN" -eq 1 ]; then
      log "[dry-run] No merged, unchecked-out local branches to delete."
    else
      log "No merged, unchecked-out local branches to delete."
    fi
  fi

  return 0
}

parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --teardown)
        if [ -n "$MODE" ] && [ "$MODE" != "teardown" ]; then
          warn "Cannot combine --teardown with --$MODE."
          return 2
        fi
        MODE="teardown"
        ;;
      --prune)
        if [ -n "$MODE" ] && [ "$MODE" != "prune" ]; then
          warn "Cannot combine --prune with --$MODE."
          return 2
        fi
        MODE="prune"
        ;;
      --dry-run)
        DRY_RUN=1
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        warn "Unknown option: $1"
        usage >&2
        return 2
        ;;
    esac
    shift
  done

  if [ -z "$MODE" ]; then
    warn "Specify either --teardown or --prune."
    usage >&2
    return 2
  fi

  if [ "$MODE" = "teardown" ] && [ "$DRY_RUN" -eq 1 ]; then
    warn "--dry-run is only supported with --prune."
    return 2
  fi

  return 0
}

main() {
  if ! parse_args "$@"; then
    if [ "$MODE" = "teardown" ]; then
      exit 0
    fi
    exit 2
  fi

  case "$MODE" in
    teardown)
      run_teardown || true
      exit 0
      ;;
    prune)
      run_prune
      ;;
  esac
}

main "$@"
