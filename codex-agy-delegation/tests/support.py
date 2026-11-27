import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPT = TESTS.parent / "scripts" / "delegate.py"
FAKE = TESTS / "fakes" / "fake_agent.py"
sys.path.insert(0, str(SCRIPT.parent))


class Case(unittest.TestCase):
    """Temp folder, fake tools and a private DELEGATE_HOME for every test."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        for key in [k for k in os.environ if k.startswith("FAKE_")]:
            del os.environ[key]
        os.environ.update(DELEGATE_HOME=str(self.tmp / "home"),
                          CODEX_BIN=str(FAKE), AGY_BIN=str(FAKE), CLAUDE_BIN=str(FAKE),
                          CODEX_HOME=str(self.tmp / "codex"), AGY_HOME=str(self.tmp / "agy"),
                          DELEGATE_AGY_SETTLE="0.3", DELEGATE_POLL="0.2",
                          PYTHONDONTWRITEBYTECODE="1")

    def git(self, repo, *args):
        return subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
            check=True, capture_output=True, text=True).stdout

    def make_repo(self, name="project", files=None):
        repo = self.tmp / name
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        for path, text in (files or {"README.txt": "one\ntwo\nthree\n"}).items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text)
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-qm", "init")
        return repo
