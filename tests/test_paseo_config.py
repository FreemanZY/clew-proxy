#!/usr/bin/env python3
"""Offline validation tests for repository Paseo configuration and branch cleanup."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[1]
PASEO_CONFIG_PATH = REPO_ROOT / "paseo.json"
AGENTS_DOC_PATH = REPO_ROOT / "AGENTS.md"
CLEANUP_SCRIPT_PATH = REPO_ROOT / ".paseo" / "cleanup-branches.sh"

ALLOWED_TOP_LEVEL_KEYS = {"worktree", "scripts", "metadataGeneration"}
ALLOWED_WORKTREE_KEYS = {
    "setup",
    "teardown",
    "teardownTimeoutMs",
    "terminals",
    "servicePorts",
}
ALLOWED_SCRIPT_KEYS = {"command", "type", "port"}
ALLOWED_METADATA_KEYS = {"title", "branchName", "commitMessage", "pullRequest"}
EXPECTED_SCRIPTS = {
    "cleanup-branches",
    "lint",
    "test",
}

FORBIDDEN_TEXT_PATTERNS = (
    re.compile(r"/home/[A-Za-z0-9._-]+/"),
    re.compile(r"/Users/[A-Za-z0-9._-]+/"),
)


def _normalize_lifecycle_commands(value: object) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return [item for item in value if item.strip()]
    raise AssertionError(
        f"Lifecycle command must be a string or list of strings, got: {type(value).__name__}"
    )


def _assert_bash_syntax(command: str, label: str) -> None:
    proc = subprocess.run(
        ["bash", "-n"],
        input=command,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"{label} failed bash -n:\n{proc.stderr}")


_INHERITED_GIT_LOCATION_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
    "GIT_NAMESPACE",
    "GIT_SHALLOW_FILE",
    "GIT_GRAFT_FILE",
    "GIT_CONFIG",
)


def _git_env() -> dict[str, str]:
    """Return an environment that cannot see the caller repository or Git config."""
    env = os.environ.copy()
    for name in list(env):
        if name in _INHERITED_GIT_LOCATION_VARS or name.startswith("GIT_CONFIG_"):
            env.pop(name, None)
    env.pop("PASEO_SOURCE_CHECKOUT_PATH", None)
    env.pop("GIT_TEMPLATE_DIR", None)
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_SYSTEM"] = "/dev/null"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_AUTHOR_NAME"] = "CI Test"
    env["GIT_AUTHOR_EMAIL"] = "ci-test@example.invalid"
    env["GIT_COMMITTER_NAME"] = "CI Test"
    env["GIT_COMMITTER_EMAIL"] = "ci-test@example.invalid"
    return env


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_git_env(),
        text=True,
        capture_output=True,
        check=True,
    )


def _branch_names(repo: Path) -> set[str]:
    out = _git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").stdout
    return {line.strip() for line in out.splitlines() if line.strip()}


class PaseoConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.raw_text = PASEO_CONFIG_PATH.read_text(encoding="utf-8")
        self.config = json.loads(self.raw_text)

    def test_top_level_structure(self) -> None:
        self.assertIsInstance(self.config, dict)
        unknown_keys = set(self.config) - ALLOWED_TOP_LEVEL_KEYS
        self.assertEqual(unknown_keys, set(), f"Unexpected top-level keys: {sorted(unknown_keys)}")
        self.assertIn("worktree", self.config)
        self.assertIn("scripts", self.config)
        self.assertIn("metadataGeneration", self.config)

    def test_worktree_lifecycle_hooks(self) -> None:
        worktree = self.config["worktree"]
        self.assertIsInstance(worktree, dict)
        unknown_keys = set(worktree) - ALLOWED_WORKTREE_KEYS
        self.assertEqual(unknown_keys, set(), f"Unexpected worktree keys: {sorted(unknown_keys)}")
        self.assertEqual(worktree.get("teardownTimeoutMs"), 30000)

        setup_commands = _normalize_lifecycle_commands(worktree.get("setup"))
        teardown_commands = _normalize_lifecycle_commands(worktree.get("teardown"))
        self.assertTrue(setup_commands, "worktree.setup must define at least one command")
        self.assertTrue(teardown_commands, "worktree.teardown must define at least one command")

        self.assertTrue(CLEANUP_SCRIPT_PATH.is_file(), "Expected .paseo/cleanup-branches.sh to exist")
        _assert_bash_syntax(CLEANUP_SCRIPT_PATH.read_text(encoding="utf-8"), ".paseo/cleanup-branches.sh")

        for idx, cmd in enumerate(setup_commands):
            _assert_bash_syntax(cmd, f"worktree.setup[{idx}]")
            proc = subprocess.run(
                ["bash", "-c", cmd],
                cwd=REPO_ROOT,
                env=_git_env(),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"worktree.setup[{idx}] failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
            )

        for idx, cmd in enumerate(teardown_commands):
            _assert_bash_syntax(cmd, f"worktree.teardown[{idx}]")
            # Non-git scratch dir: not a linked worktree, so caches stay and git is untouched.
            with tempfile.TemporaryDirectory() as tmpdir:
                outer = Path(tmpdir)
                _git(outer, "init", "--initial-branch=main")
                (outer / "README.md").write_text("outer\n", encoding="utf-8")
                _git(outer, "add", "README.md")
                _git(outer, "commit", "-m", "outer")
                tmp_root = outer / "scratch"
                tmp_root.mkdir()
                (tmp_root / ".paseo").mkdir(parents=True, exist_ok=True)
                (tmp_root / ".paseo" / "cleanup-branches.sh").write_text(
                    CLEANUP_SCRIPT_PATH.read_text(encoding="utf-8"),
                    encoding="utf-8",
                )
                for rel in ("__pycache__", "ops/__pycache__", "tests/__pycache__", ".pytest_cache"):
                    cache_dir = tmp_root / rel
                    cache_dir.mkdir(parents=True, exist_ok=True)
                    (cache_dir / "marker.pyc").write_bytes(b"test")
                env = _git_env()
                env["GIT_CEILING_DIRECTORIES"] = str(tmp_root.resolve().parent)
                proc = subprocess.run(
                    ["bash", "-c", cmd],
                    cwd=tmp_root,
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"worktree.teardown[{idx}] failed in scratch dir:\n{proc.stderr}",
                )
                self.assertIn(
                    "Not a linked Git worktree root; skipped cache and branch cleanup.",
                    proc.stdout,
                )
                probe = subprocess.run(
                    ["git", "rev-parse", "--show-toplevel"],
                    cwd=tmp_root,
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertNotEqual(probe.returncode, 0, probe.stdout)
                for rel in ("__pycache__", "ops/__pycache__", "tests/__pycache__", ".pytest_cache"):
                    self.assertTrue((tmp_root / rel).exists(), f"{rel} should be left untouched outside a linked worktree")

    def test_scripts_schema_and_syntax(self) -> None:
        scripts = self.config["scripts"]
        self.assertIsInstance(scripts, dict)
        self.assertTrue(EXPECTED_SCRIPTS.issubset(scripts.keys()))

        for name, entry in scripts.items():
            self.assertIsInstance(name, str)
            self.assertTrue(name.strip())
            self.assertIsInstance(entry, dict, f"scripts.{name} must be an object")
            unknown_keys = set(entry) - ALLOWED_SCRIPT_KEYS
            self.assertEqual(unknown_keys, set(), f"Unexpected keys in scripts.{name}: {sorted(unknown_keys)}")

            command = entry.get("command")
            self.assertIsInstance(command, str, f"scripts.{name}.command must be a string")
            assert isinstance(command, str)
            self.assertTrue(command.strip(), f"scripts.{name}.command must be non-empty")
            _assert_bash_syntax(command, f"scripts.{name}.command")

            if "type" in entry:
                self.assertEqual(entry["type"], "service")
            if "port" in entry:
                self.assertEqual(entry.get("type"), "service")
                self.assertIsInstance(entry["port"], int)
                self.assertNotIsInstance(entry["port"], bool)
                self.assertGreaterEqual(entry["port"], 1)
                self.assertLessEqual(entry["port"], 65535)

    def test_metadata_generation(self) -> None:
        metadata = self.config["metadataGeneration"]
        self.assertIsInstance(metadata, dict)
        unknown_keys = set(metadata) - ALLOWED_METADATA_KEYS
        self.assertEqual(unknown_keys, set(), f"Unexpected metadataGeneration keys: {sorted(unknown_keys)}")
        for key in ("title", "branchName", "commitMessage", "pullRequest"):
            entry = metadata.get(key)
            self.assertIsInstance(entry, dict, f"metadataGeneration.{key} must be an object")
            assert isinstance(entry, dict)
            instructions = entry.get("instructions")
            self.assertIsInstance(instructions, str, f"metadataGeneration.{key}.instructions must be a string")
            assert isinstance(instructions, str)
            self.assertTrue(instructions.strip(), f"metadataGeneration.{key}.instructions must be non-empty")

    def test_no_host_specific_paths(self) -> None:
        for path in (PASEO_CONFIG_PATH, AGENTS_DOC_PATH, CLEANUP_SCRIPT_PATH):
            self.assertTrue(path.is_file(), f"Expected file to exist: {path.name}")
            content = path.read_text(encoding="utf-8")
            for pattern in FORBIDDEN_TEXT_PATTERNS:
                self.assertIsNone(
                    pattern.search(content),
                    f"{path.name} must not contain host-specific path matching {pattern.pattern}",
                )


class CleanupBranchesBehaviorTest(unittest.TestCase):
    def _init_repo_fixture(self, tmp_root: Path) -> tuple[Path, Path]:
        origin = tmp_root / "origin.git"
        repo = tmp_root / "repo"
        origin.mkdir()
        repo.mkdir()
        _git(origin, "init", "--bare", "--initial-branch=main")
        _git(repo, "init", "--initial-branch=main")
        _git(repo, "remote", "add", "origin", str(origin))
        (repo / "README.md").write_text("base\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-m", "chore: initial commit")
        _git(repo, "push", "-u", "origin", "main")
        return origin, repo

    def _run_cleanup(
        self,
        cwd: Path,
        source_root: Path,
        *args: str,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = _git_env()
        env["PASEO_SOURCE_CHECKOUT_PATH"] = str(source_root)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", str(CLEANUP_SCRIPT_PATH), *args],
            cwd=cwd,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_teardown_deletes_merged_worktree_branch_and_fast_forwards_clean_main(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            origin, repo = self._init_repo_fixture(tmp_root)

            # Simulate feature branch in a linked Paseo worktree.
            wt = tmp_root / "wt-merged"
            _git(repo, "worktree", "add", "-b", "feat/merged-feature", str(wt), "origin/main")
            (wt / "feature.txt").write_text("done\n", encoding="utf-8")
            _git(wt, "add", "feature.txt")
            _git(wt, "commit", "-m", "feat: add feature")
            _git(wt, "push", "-u", "origin", "feat/merged-feature")

            # Simulate remote merge on Forgejo (via a separate clone) + remote branch deletion.
            merger = tmp_root / "remote-merger"
            _git(tmp_root, "clone", str(origin), str(merger))
            _git(merger, "merge", "--no-ff", "origin/feat/merged-feature", "-m", "Merge PR #1")
            _git(merger, "push", "origin", "main")
            _git(merger, "push", "origin", "--delete", "feat/merged-feature")

            # Also create a cache dir inside the worktree to confirm cache cleanup.
            cache_dir = wt / "tests" / "__pycache__"
            cache_dir.mkdir(parents=True)
            (cache_dir / "x.pyc").write_bytes(b"0")

            # Before teardown, primary main is still behind origin/main.
            main_before = _git(repo, "rev-parse", "refs/heads/main").stdout.strip()

            proc = self._run_cleanup(wt, repo, "--teardown")
            self.assertEqual(proc.returncode, 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
            self.assertFalse(cache_dir.exists())
            self.assertNotIn("feat/merged-feature", _branch_names(repo))
            self.assertIn("main", _branch_names(repo))

            # Clean primary main should be fast-forwarded to origin/main.
            main_after = _git(repo, "rev-parse", "refs/heads/main").stdout.strip()
            origin_main = _git(repo, "rev-parse", "refs/remotes/origin/main").stdout.strip()
            self.assertNotEqual(main_before, main_after)
            self.assertEqual(main_after, origin_main)

            # Subsequent Paseo `git worktree remove` must succeed cleanly without --force.
            _git(repo, "worktree", "remove", str(wt))

    def test_teardown_keeps_unmerged_and_dirty_branches(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            _origin, repo = self._init_repo_fixture(tmp_root)

            # 1) Unmerged branch must never be deleted.
            wt_unmerged = tmp_root / "wt-unmerged"
            _git(repo, "worktree", "add", "-b", "fix/unmerged", str(wt_unmerged), "origin/main")
            (wt_unmerged / "wip.txt").write_text("wip\n", encoding="utf-8")
            _git(wt_unmerged, "add", "wip.txt")
            _git(wt_unmerged, "commit", "-m", "fix: wip")

            proc = self._run_cleanup(wt_unmerged, repo, "--teardown")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("fix/unmerged", _branch_names(repo))

            # 2) Merged branch with uncommitted tracked edits must be kept.
            wt_dirty = tmp_root / "wt-dirty"
            _git(repo, "worktree", "add", "-b", "fix/dirty-merged", str(wt_dirty), "origin/main")
            (wt_dirty / "README.md").write_text("uncommitted edit\n", encoding="utf-8")

            proc_dirty = self._run_cleanup(wt_dirty, repo, "--teardown")
            self.assertEqual(proc_dirty.returncode, 0, proc_dirty.stderr)
            self.assertIn("fix/dirty-merged", _branch_names(repo))

    def test_teardown_sweeps_gone_merged_only_and_keeps_draft_and_active_branches(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            origin, repo = self._init_repo_fixture(tmp_root)

            # Stale merged branch whose remote upstream was deleted ([gone]).
            wt_stale = tmp_root / "wt-stale"
            _git(repo, "worktree", "add", "-b", "fix/stale-gone", str(wt_stale), "origin/main")
            (wt_stale / "stale.txt").write_text("stale\n", encoding="utf-8")
            _git(wt_stale, "add", "stale.txt")
            _git(wt_stale, "commit", "-m", "fix: stale")
            _git(wt_stale, "push", "-u", "origin", "fix/stale-gone")
            _git(repo, "worktree", "remove", str(wt_stale))

            merger = tmp_root / "remote-merger"
            _git(tmp_root, "clone", str(origin), str(merger))
            _git(merger, "merge", "--no-ff", "origin/fix/stale-gone", "-m", "Merge stale PR")
            _git(merger, "push", "origin", "main")
            _git(merger, "push", "origin", "--delete", "fix/stale-gone")

            # Local draft branch without upstream (at base main): must NOT be swept by teardown.
            _git(repo, "branch", "feat/local-draft", "main")

            # Active sibling worktree branch: must NOT be deleted.
            wt_active = tmp_root / "wt-active"
            _git(repo, "worktree", "add", "-b", "feat/active-sibling", str(wt_active), "main")

            # Teardown on another worktree triggers sweep of stale [gone] branch.
            wt_trigger = tmp_root / "wt-trigger"
            _git(repo, "worktree", "add", "-b", "chore/trigger", str(wt_trigger), "main")

            # Dirty the primary checkout to ensure fast_forward_clean_main leaves it untouched.
            (repo / "untracked-local.txt").write_text("keep\n", encoding="utf-8")
            main_before = _git(repo, "rev-parse", "refs/heads/main").stdout.strip()

            proc = self._run_cleanup(wt_trigger, repo, "--teardown")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            branches = _branch_names(repo)
            self.assertNotIn("chore/trigger", branches)
            self.assertNotIn("fix/stale-gone", branches)
            self.assertIn("feat/local-draft", branches)
            self.assertIn("feat/active-sibling", branches)
            self.assertIn("main", branches)
            self.assertEqual(_git(repo, "rev-parse", "refs/heads/main").stdout.strip(), main_before)

            # Explicit --prune should clean feat/local-draft as well, while keeping active sibling.
            proc_prune = self._run_cleanup(repo, repo, "--prune")
            self.assertEqual(proc_prune.returncode, 0, proc_prune.stderr)
            branches_after_prune = _branch_names(repo)
            self.assertNotIn("feat/local-draft", branches_after_prune)
            self.assertIn("feat/active-sibling", branches_after_prune)
            self.assertIn("main", branches_after_prune)



    def _run_cleanup_recording_fetch(
        self,
        cwd: Path,
        source_root: Path,
        log_path: Path,
        *args: str,
    ) -> subprocess.CompletedProcess[str]:
        bin_dir = log_path.parent / "git-bin"
        bin_dir.mkdir(exist_ok=True)
        real_git = subprocess.check_output(["sh", "-c", "command -v git"], text=True).strip()
        shim = bin_dir / "git"
        shim.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" = fetch ]; then printf 'fetch\\n' >> \"$GIT_FETCH_LOG\"; fi\n"
            f"exec {real_git} \"$@\"\n",
            encoding="utf-8",
        )
        shim.chmod(0o755)
        env = _git_env()
        env["PASEO_SOURCE_CHECKOUT_PATH"] = str(source_root)
        env["GIT_FETCH_LOG"] = str(log_path)
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        return subprocess.run(
            ["bash", str(CLEANUP_SCRIPT_PATH), *args],
            cwd=cwd,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_teardown_preserves_caches_outside_a_linked_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            plain = tmp_root / "plain"
            cache = plain / ".pytest_cache"
            cache.mkdir(parents=True)
            marker = cache / "state"
            marker.write_text("keep\n", encoding="utf-8")
            proc = self._run_cleanup(
                plain,
                plain,
                "--teardown",
                extra_env={"GIT_CEILING_DIRECTORIES": str(tmp_root.resolve())},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(
                "Not a linked Git worktree root; skipped cache and branch cleanup.",
                proc.stdout,
            )
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep\n")

            fake = tmp_root / "fake-git"
            fake.mkdir()
            (fake / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
            fake_cache = fake / "tests" / "__pycache__"
            fake_cache.mkdir(parents=True)
            fake_marker = fake_cache / "x.pyc"
            fake_marker.write_bytes(b"keep")
            proc = self._run_cleanup(
                fake,
                fake,
                "--teardown",
                extra_env={"GIT_CEILING_DIRECTORIES": str(tmp_root.resolve())},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(
                "Not a linked Git worktree root; skipped cache and branch cleanup.",
                proc.stdout,
            )
            self.assertEqual(fake_marker.read_bytes(), b"keep")

    def test_teardown_does_not_fetch_unreachable_https_origin(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            origin, repo = self._init_repo_fixture(tmp_root)
            wt = tmp_root / "wt-https"
            _git(repo, "worktree", "add", "-b", "feat/https-sync", str(wt), "origin/main")
            (wt / "feature.txt").write_text("done\n", encoding="utf-8")
            _git(wt, "add", "feature.txt")
            _git(wt, "commit", "-m", "feat: https sync")
            _git(wt, "push", "-u", "origin", "feat/https-sync")

            merger = tmp_root / "remote-merger"
            _git(tmp_root, "clone", str(origin), str(merger))
            _git(merger, "merge", "--no-ff", "origin/feat/https-sync", "-m", "Merge https fixture")
            _git(merger, "push", "origin", "main")
            _git(merger, "push", "origin", "--delete", "feat/https-sync")
            merged = _git(origin, "rev-parse", "refs/heads/main").stdout.strip()

            # Simulate Forgejo MCP repo_sync: the objects and remote-tracking ref
            # are already local before archive. Teardown must not open the network.
            _git(repo, "fetch", "origin")
            _git(repo, "remote", "set-url", "origin", "https://127.0.0.1:9/blocked.git")
            decoy = _git(repo, "rev-parse", "refs/heads/main").stdout.strip()
            _git(repo, "update-ref", "refs/remotes/origin/decoy", decoy)
            fetch_log = tmp_root / "fetch.log"
            proc = self._run_cleanup_recording_fetch(wt, repo, fetch_log, "--teardown")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(fetch_log.exists(), "teardown fetched an https origin")
            self.assertEqual(_git(repo, "rev-parse", "refs/heads/main").stdout.strip(), merged)
            self.assertEqual(_git(repo, "rev-parse", "refs/remotes/origin/decoy").stdout.strip(), decoy)
            self.assertNotIn("feat/https-sync", _branch_names(repo))

    def test_prune_dry_run_does_not_fetch_or_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            origin, repo = self._init_repo_fixture(tmp_root)
            _git(repo, "switch", "-c", "feat/dry-run")
            (repo / "dry.txt").write_text("dry\n", encoding="utf-8")
            _git(repo, "add", "dry.txt")
            _git(repo, "commit", "-m", "feat: dry-run branch")
            _git(repo, "switch", "main")
            _git(repo, "merge", "--no-ff", "feat/dry-run", "-m", "Merge dry-run branch")
            before_remote = _git(repo, "rev-parse", "refs/remotes/origin/main").stdout.strip()

            publisher = tmp_root / "publisher"
            _git(tmp_root, "clone", str(origin), str(publisher))
            (publisher / "remote-only.txt").write_text("remote\n", encoding="utf-8")
            _git(publisher, "add", "remote-only.txt")
            _git(publisher, "commit", "-m", "chore: unseen origin commit")
            _git(publisher, "push", "origin", "main")

            fetch_log = tmp_root / "fetch.log"
            proc = self._run_cleanup_recording_fetch(repo, repo, fetch_log, "--prune", "--dry-run")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(fetch_log.exists(), "--dry-run fetched origin")
            self.assertIn("feat/dry-run", _branch_names(repo))
            self.assertEqual(
                _git(repo, "rev-parse", "refs/remotes/origin/main").stdout.strip(),
                before_remote,
            )

    def test_foreign_primary_checkout_is_not_fast_forwarded(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            (tmp_root / "a").mkdir()
            (tmp_root / "b").mkdir()
            origin_a, repo_a = self._init_repo_fixture(tmp_root / "a")
            _origin_b, repo_b = self._init_repo_fixture(tmp_root / "b")
            b_before = _git(repo_b, "rev-parse", "refs/heads/main").stdout.strip()

            wt = tmp_root / "wt-a"
            _git(repo_a, "worktree", "add", "-b", "feat/owned", str(wt), "origin/main")
            (wt / "owned.txt").write_text("owned\n", encoding="utf-8")
            _git(wt, "add", "owned.txt")
            _git(wt, "commit", "-m", "feat: owned")
            _git(wt, "push", "-u", "origin", "feat/owned")
            merger = tmp_root / "merger-a"
            _git(tmp_root, "clone", str(origin_a), str(merger))
            _git(merger, "merge", "--no-ff", "origin/feat/owned", "-m", "Merge owned")
            _git(merger, "push", "origin", "main")
            merged = _git(origin_a, "rev-parse", "refs/heads/main").stdout.strip()

            env = _git_env()
            env["PASEO_SOURCE_CHECKOUT_PATH"] = str(repo_b)
            proc = subprocess.run(
                ["bash", str(CLEANUP_SCRIPT_PATH), "--teardown"],
                cwd=wt,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(_git(repo_b, "rev-parse", "refs/heads/main").stdout.strip(), b_before)
            self.assertEqual(_git(repo_a, "rev-parse", "refs/heads/main").stdout.strip(), merged)

    def test_cache_cleanup_protects_identity_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            _origin, repo = self._init_repo_fixture(tmp_root)
            wt = tmp_root / "wt-cache"
            _git(repo, "worktree", "add", "-b", "feat/cache-boundaries", str(wt), "origin/main")
            (wt / "feature.txt").write_text("feature\n", encoding="utf-8")

            regular = wt / ".pytest_cache"
            regular.write_text("not-a-directory\n", encoding="utf-8")
            (wt / "__pycache__").symlink_to("feature.txt")

            nested = wt / "pkg" / "__pycache__" / "nested-repo"
            nested.mkdir(parents=True)
            _git(nested, "init", "--initial-branch=main")
            (nested / "keep.txt").write_text("nested\n", encoding="utf-8")
            _git(nested, "add", "keep.txt")
            _git(nested, "commit", "-m", "nested")
            (wt / "pkg" / "__pycache__" / "drop.pyc").write_bytes(b"drop")

            tracked_cache = wt / "tests" / "__pycache__"
            tracked_cache.mkdir(parents=True)
            (tracked_cache / "keep.txt").write_text("tracked\n", encoding="utf-8")
            _git(wt, "add", "feature.txt", "tests/__pycache__/keep.txt")
            _git(wt, "commit", "-m", "feat: cache boundaries")
            (tracked_cache / "drop.pyc").write_bytes(b"drop")

            copy = tmp_root / "copied-worktree"
            subprocess.run(["cp", "-a", str(wt), str(copy)], check=True)
            (copy / ".pytest_cache").write_text("copy-cache\n", encoding="utf-8")
            # The copied checkout is not the registered linked worktree.
            (copy / "tests" / "__pycache__" / "copy.pyc").write_bytes(b"copy")

            proc_copy = self._run_cleanup(copy, repo, "--teardown")
            self.assertEqual(proc_copy.returncode, 0, proc_copy.stderr)
            self.assertEqual((copy / "tests" / "__pycache__" / "copy.pyc").read_bytes(), b"copy")

            proc = self._run_cleanup(wt, repo, "--teardown")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(regular.read_text(encoding="utf-8"), "not-a-directory\n")
            self.assertTrue((wt / "__pycache__").is_symlink())
            self.assertEqual((nested / "keep.txt").read_text(encoding="utf-8"), "nested\n")
            self.assertFalse((wt / "pkg" / "__pycache__" / "drop.pyc").exists())
            self.assertEqual((tracked_cache / "keep.txt").read_text(encoding="utf-8"), "tracked\n")
            self.assertFalse((tracked_cache / "drop.pyc").exists())

    def test_fast_forward_preserves_ignored_local_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            origin, repo = self._init_repo_fixture(tmp_root)
            (repo / ".gitignore").write_text("local.conf\n", encoding="utf-8")
            _git(repo, "add", ".gitignore")
            _git(repo, "commit", "-m", "chore: ignore local.conf")
            _git(repo, "push", "origin", "main")
            (repo / "local.conf").write_text("mine\n", encoding="utf-8")
            protected = _git(repo, "rev-parse", "refs/heads/main").stdout.strip()

            publisher = tmp_root / "publisher"
            _git(tmp_root, "clone", str(origin), str(publisher))
            (publisher / "local.conf").write_text("theirs\n", encoding="utf-8")
            _git(publisher, "add", "-f", "local.conf")
            _git(publisher, "commit", "-m", "chore: track local.conf")
            _git(publisher, "push", "origin", "main")

            wt = tmp_root / "wt-ignore"
            _git(repo, "worktree", "add", "-b", "feat/ignore-guard", str(wt), "HEAD")
            proc = self._run_cleanup(wt, repo, "--teardown")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(_git(repo, "rev-parse", "refs/heads/main").stdout.strip(), protected)
            self.assertEqual((repo / "local.conf").read_text(encoding="utf-8"), "mine\n")

    def test_same_named_tag_does_not_redirect_branch_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            origin, repo = self._init_repo_fixture(tmp_root)
            base = _git(repo, "rev-parse", "refs/heads/main").stdout.strip()
            _git(repo, "tag", "main", base)
            _git(repo, "switch", "-c", "feat/not-merged")
            (repo / "unique.txt").write_text("unique\n", encoding="utf-8")
            _git(repo, "add", "unique.txt")
            _git(repo, "commit", "-m", "feat: not merged")
            _git(repo, "tag", "feat/not-merged", base)
            _git(repo, "switch", "main")

            publisher = tmp_root / "publisher"
            _git(tmp_root, "clone", str(origin), str(publisher))
            (publisher / "advance.txt").write_text("advance\n", encoding="utf-8")
            _git(publisher, "add", "advance.txt")
            _git(publisher, "commit", "-m", "chore: advance main")
            _git(publisher, "push", "origin", "main")
            advanced = _git(origin, "rev-parse", "refs/heads/main").stdout.strip()

            wt = tmp_root / "wt-tags"
            _git(repo, "worktree", "add", "-b", "feat/tag-driver", str(wt), "HEAD")
            proc = self._run_cleanup(wt, repo, "--teardown")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(_git(repo, "rev-parse", "refs/heads/main").stdout.strip(), advanced)
            self.assertEqual(_git(repo, "rev-parse", "refs/tags/main").stdout.strip(), base)
            self.assertEqual(
                _git(repo, "rev-parse", "--verify", "refs/heads/feat/not-merged").returncode,
                0,
            )


    def test_fixture_does_not_rewrite_inherited_git_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            external = tmp_root / "external"
            external.mkdir()
            _git(external, "init", "--initial-branch=main")
            (external / "README.md").write_text("external\n", encoding="utf-8")
            _git(external, "add", "README.md")
            index_path = external / ".git" / "index"
            before = index_path.read_bytes()
            staged = _git(external, "rev-parse", ":README.md").stdout.strip()

            previous = os.environ.get("GIT_INDEX_FILE")
            os.environ["GIT_INDEX_FILE"] = str(index_path)
            try:
                fixture = tmp_root / "fixture"
                fixture.mkdir()
                self._init_repo_fixture(fixture)
            finally:
                if previous is None:
                    os.environ.pop("GIT_INDEX_FILE", None)
                else:
                    os.environ["GIT_INDEX_FILE"] = previous

            self.assertEqual(index_path.read_bytes(), before)
            self.assertEqual(_git(external, "rev-parse", ":README.md").stdout.strip(), staged)
            self.assertEqual(_git(external, "cat-file", "blob", ":README.md").stdout, "external\n")

    def test_teardown_keeps_draft_tracking_deleted_local_upstream(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            _origin, repo = self._init_repo_fixture(tmp_root)
            _git(repo, "branch", "topic/base", "main")
            _git(repo, "branch", "--track", "feat/local-gone-upstream", "topic/base")
            _git(repo, "branch", "-D", "topic/base")
            wt = tmp_root / "wt-local-upstream"
            _git(repo, "worktree", "add", "-b", "chore/local-upstream", str(wt), "main")
            proc = self._run_cleanup(wt, repo, "--teardown")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(
                _git(repo, "rev-parse", "--verify", "refs/heads/feat/local-gone-upstream").returncode,
                0,
            )


    def test_fixture_does_not_run_inherited_global_git_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            hooks = tmp_root / "hooks"
            hooks.mkdir()
            marker = tmp_root / "hook-ran"
            hook = hooks / "pre-commit"
            hook.write_text("#!/bin/sh\nprintf ran > " + json.dumps(str(marker)) + "\nexit 1\n", encoding="utf-8")
            hook.chmod(0o755)
            config = tmp_root / "global.gitconfig"
            config.write_text("[core]\n\thooksPath = " + str(hooks) + "\n", encoding="utf-8")

            previous = os.environ.get("GIT_CONFIG_GLOBAL")
            os.environ["GIT_CONFIG_GLOBAL"] = str(config)
            try:
                fixture = tmp_root / "fixture"
                fixture.mkdir()
                _origin, repo = self._init_repo_fixture(fixture)
                wt = tmp_root / "wt-hooks"
                _git(repo, "worktree", "add", "-b", "feat/hook-check", str(wt), "main")
                post_checkout = hooks / "post-checkout"
                post_checkout.write_text(hook.read_text(encoding="utf-8"), encoding="utf-8")
                post_checkout.chmod(0o755)
                proc = self._run_cleanup(wt, repo, "--teardown")
                self.assertEqual(proc.returncode, 0, proc.stderr)
            finally:
                if previous is None:
                    os.environ.pop("GIT_CONFIG_GLOBAL", None)
                else:
                    os.environ["GIT_CONFIG_GLOBAL"] = previous

            self.assertFalse(marker.exists())



    def test_fixture_ignores_inherited_git_path_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            shallow = root / "shallow"
            shallow.write_text("not-a-valid-shallow-line\n", encoding="utf-8")
            graft = root / "grafts"
            graft.write_text("not-a-graft\n", encoding="utf-8")
            config = root / "outside-config"
            config.write_text("[core]\n\tworktree = /outside/worktree\n", encoding="utf-8")
            names = ("GIT_SHALLOW_FILE", "GIT_GRAFT_FILE", "GIT_CONFIG", "GIT_DEFAULT_HASH")
            saved = {name: os.environ.get(name) for name in names}
            os.environ["GIT_SHALLOW_FILE"] = str(shallow)
            os.environ["GIT_GRAFT_FILE"] = str(graft)
            os.environ["GIT_CONFIG"] = str(config)
            os.environ["GIT_DEFAULT_HASH"] = "sha256"
            try:
                env = _git_env()
                for name in ("GIT_SHALLOW_FILE", "GIT_GRAFT_FILE", "GIT_CONFIG"):
                    self.assertNotIn(name, env)
                repo = root / "repo"
                repo.mkdir()
                for args in (
                    ["init", "-b", "main"],
                    ["add", "README.md"],
                    ["commit", "-m", "initial"],
                ):
                    if args[0] == "add":
                        (repo / "README.md").write_text("ok\n", encoding="utf-8")
                    subprocess.run(
                        ["git", *args],
                        cwd=repo,
                        env=env,
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                seen = subprocess.run(
                    ["git", "config", "--get", "core.worktree"],
                    cwd=repo,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(seen.returncode, 0)
                self.assertNotIn("/outside/worktree", seen.stdout)
            finally:
                for name, value in saved.items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value

    def test_fixture_does_not_copy_inherited_template_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            template = tmp_root / "template"
            hooks = template / "hooks"
            hooks.mkdir(parents=True)
            marker = tmp_root / "template-hook-ran"
            hook = hooks / "pre-commit"
            hook.write_text(
                "#!/bin/sh\nprintf ran > " + json.dumps(str(marker)) + "\nexit 1\n",
                encoding="utf-8",
            )
            hook.chmod(0o755)
            previous = os.environ.get("GIT_TEMPLATE_DIR")
            os.environ["GIT_TEMPLATE_DIR"] = str(template)
            try:
                repo = tmp_root / "repo"
                repo.mkdir()
                _git(repo, "init", "--initial-branch=main")
                (repo / "README.md").write_text("hello\n", encoding="utf-8")
                _git(repo, "add", "README.md")
                _git(repo, "commit", "-m", "init")
            finally:
                if previous is None:
                    os.environ.pop("GIT_TEMPLATE_DIR", None)
                else:
                    os.environ["GIT_TEMPLATE_DIR"] = previous
            self.assertFalse(marker.exists())
            self.assertFalse((repo / ".git" / "hooks" / "pre-commit").exists())

    def test_teardown_does_not_follow_symlinked_cache_parents(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            _origin, repo = self._init_repo_fixture(tmp_root)
            marker = tmp_root / "outside" / "__pycache__" / "keep.txt"
            marker.parent.mkdir(parents=True)
            marker.write_text("keep\n", encoding="utf-8")
            wt = tmp_root / "wt-cache"
            _git(repo, "worktree", "add", "-b", "feat/cache-link", str(wt), "main")
            (wt / "tests").symlink_to(marker.parent.parent, target_is_directory=True)
            proc = self._run_cleanup(wt, repo, "--teardown")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep\n")




    def test_shell_syntax_checks_fail_when_an_earlier_script_is_broken(self) -> None:
        config = json.loads(PASEO_CONFIG_PATH.read_text(encoding="utf-8"))
        scripts = config["scripts"]
        host_loop = "for f in $(git ls-files '*.sh'); do bash -n \"$f\" || exit 1; done"
        container_loop = (
            'while IFS= read -r f; do [ -n "$f" ] || continue; bash -n "$f" || exit 1; done'
        )
        self.assertIn(host_loop, scripts["test"]["command"])
        self.assertIn(host_loop, scripts["lint"]["command"])
        if "test-ci" in scripts:
            self.assertIn(container_loop, scripts["test-ci"]["command"])

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir) / "repo"
            repo.mkdir()
            _git(repo, "init", "--initial-branch=main")
            (repo / "a.sh").write_text("if then\n", encoding="utf-8")
            (repo / "z.sh").write_text("true\n", encoding="utf-8")
            _git(repo, "add", "a.sh", "z.sh")
            _git(repo, "commit", "-m", "add scripts")

            host = subprocess.run(
                ["bash", "-c", host_loop],
                cwd=repo,
                env=_git_env(),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(host.returncode, 0, host.stdout)
            self.assertIn("syntax error", host.stderr.lower())

            piped = subprocess.run(
                ["bash", "-c", "git ls-files '*.sh' | " + container_loop],
                cwd=repo,
                env=_git_env(),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(piped.returncode, 0, piped.stdout)
            self.assertIn("syntax error", piped.stderr.lower())

            (repo / "a.sh").write_text("true\n", encoding="utf-8")
            _git(repo, "add", "a.sh")
            _git(repo, "commit", "-m", "repair script")
            repaired = subprocess.run(
                ["bash", "-c", host_loop],
                cwd=repo,
                env=_git_env(),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(repaired.returncode, 0, repaired.stderr)



if __name__ == "__main__":
    unittest.main()
