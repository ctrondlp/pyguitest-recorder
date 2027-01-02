"""The pre-push hook checks each commit being pushed, not only the last one."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_HOOK = Path(__file__).parents[1] / "scripts" / "hooks" / "pre-push"
_NONE = "0" * 40

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not (shutil.which("git") and shutil.which("bash")),
    reason="the hook needs git and bash",
)


@pytest.fixture
def repo(tmp_path):
    """A repository whose gate fails on a commit that holds a file `broken`."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    env |= {"CHECKED": str(tmp_path / "checked"), "TMPDIR": str(tmp_path)}
    root = tmp_path / "repo"
    root.mkdir()

    class Repo:
        checked = tmp_path / "checked"

        def git(self, *args):
            who = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
            return subprocess.run(
                ["git", *who, *args],
                cwd=root,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        def commit(self, broken=False):
            (root / "broken").unlink(missing_ok=True)
            if broken:
                (root / "broken").touch()
            self.git("add", "-A")
            self.git("commit", "-q", "--allow-empty", "-m", "x")
            return self.git("rev-parse", "HEAD")

        def push(self, *refs):
            self.checked.write_text("")
            lines = "".join(
                f"refs/heads/b {new} refs/heads/b {old}\n" for new, old in refs
            )
            ran = subprocess.run(
                ["bash", str(_HOOK), "origin", "url"],
                cwd=root,
                env=env,
                input=lines,
                capture_output=True,
                text=True,
            )
            return ran.returncode, self.checked.read_text().split()

    made = Repo()
    made.git("init", "-q")
    gate = root / "scripts" / "pre-commit-test.sh"
    gate.parent.mkdir()
    gate.write_text(
        '#!/usr/bin/env bash\ngit rev-parse HEAD >>"$CHECKED"\n[[ ! -e broken ]]\n'
    )
    gate.chmod(0o755)
    return made


def test_a_failing_commit_behind_a_passing_tip_refuses_the_push(repo):
    base, bad, tip = repo.commit(), repo.commit(broken=True), repo.commit()
    assert repo.push((tip, base)) == (1, [bad])


def test_every_incoming_commit_is_checked_once_oldest_first(repo):
    base, one, two = repo.commit(), repo.commit(), repo.commit()
    assert repo.push((two, base), (one, base)) == (0, [one, two])


def test_a_new_ref_is_checked_back_to_what_the_remote_has(repo):
    base, one, two = repo.commit(), repo.commit(), repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", base)
    assert repo.push((two, _NONE)) == (0, [one, two])


def test_a_ref_moved_to_a_commit_already_there_checks_that_commit(repo):
    base, tip = repo.commit(), repo.commit()
    assert repo.push((base, tip)) == (0, [base])
    assert repo.push((_NONE, tip)) == (0, [])


def test_an_old_value_this_clone_does_not_have_is_no_obstacle(repo):
    base, tip = repo.commit(), repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", base)
    assert repo.push((tip, "1" * 40)) == (0, [tip])
