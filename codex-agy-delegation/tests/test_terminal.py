import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support import SCRIPT, Case

BRIEF = "Goal: do the small task.\n"


class TerminalCase(Case):
    def setUp(self):
        super().setUp()
        self.repo = self.make_repo()
        self.brief = self.tmp / "brief.md"
        self.brief.write_text(BRIEF)

    def cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, timeout=90)

    def prepare(self, tool="codex", mode="edit", folder=None, extra=()):
        done = self.cli("prepare", tool, "--mode", mode, "--dir", folder or self.repo,
                        "--brief", self.brief, *extra)
        first = done.stdout.split("\n", 1)[0]
        return done, first[4:] if first.startswith("run ") else None

    def ready(self, **kwargs):
        done, run_id = self.prepare(**kwargs)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return run_id

    def run_dir(self, run_id):
        return self.tmp / "home" / "runs" / run_id

    def record(self, run_id):
        return json.loads((self.run_dir(run_id) / "result.json").read_text())

    def work(self, run_id):
        return Path(self.record(run_id)["work"])

    def followup(self, run_id, text="Goal: a follow-up change.\n"):
        self.brief.write_text(text)
        return self.cli("followup", run_id, "--brief", self.brief)

    def worktrees(self, repo=None):
        return self.git(repo or self.repo, "worktree", "list", "--porcelain").count("worktree ")

    def records(self):
        return list((self.tmp / "home" / "runs").glob("*/result.json"))

    def launch(self, run_id, scenario="ok"):
        """Start the helper the way a terminal tab would; it runs until the scenario ends."""
        tool = subprocess.Popen([sys.executable, str(SCRIPT), "launch", run_id],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env={**os.environ, "FAKE_SCENARIO": scenario})

        def end():
            tool.kill()
            tool.wait()

        self.addCleanup(end)
        deadline = time.time() + 20
        while time.time() < deadline and self.record(run_id)["tool_pid"] is None:
            time.sleep(0.05)
        return tool

    def watch(self, run_id, quiet=0.03, startup=0.1):
        return self.cli("watch", run_id, "--quiet-minutes", quiet, "--startup-minutes", startup)

    def finished(self, scenario="ok", **kwargs):
        run_id = self.ready(**kwargs)
        tool = self.launch(run_id, scenario)
        done = self.watch(run_id)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        tool.wait(timeout=20)
        return run_id, done


class PrepareTests(TerminalCase):
    def test_prepare_makes_a_worktree_and_starts_nothing(self):
        done, run_id = self.prepare()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"{SCRIPT} launch {run_id}", done.stdout)
        self.assertIn(f"watch {run_id}", done.stdout)
        record = self.record(run_id)
        self.assertEqual((record["status"], record["tool_pid"]), ("prepared", None))
        self.assertEqual(Path(record["work"]), self.repo / ".worktrees" / run_id)
        self.assertEqual(self.worktrees(), 2)
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(self.git(self.repo, "log", "--oneline").count("\n"), 1)
        self.assertEqual(self.git(self.repo, "branch", "--list").count("\n"), 1)

    def test_uncommitted_work_goes_into_the_worktree_but_ignored_files_do_not(self):
        (self.repo / ".gitignore").write_text(".env\n")
        (self.repo / ".env").write_text("SECRET=1\n")
        (self.repo / "README.txt").write_text("edited, not committed\n")
        (self.repo / "new.txt").write_text("untracked\n")
        work = self.work(self.ready())
        self.assertEqual((work / "README.txt").read_text(), "edited, not committed\n")
        self.assertEqual((work / "new.txt").read_text(), "untracked\n")
        self.assertFalse((work / ".env").exists())

    def test_parallel_runs_get_separate_worktrees(self):
        first, second = self.ready(), self.ready()
        self.assertNotEqual(self.work(first), self.work(second))
        self.assertEqual(self.worktrees(), 3)
        self.assertFalse((self.work(second) / ".worktrees").exists())

    def test_folder_without_git_gets_a_private_copy(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        (plain / "a.txt").write_text("a\n")
        run_id = self.ready(folder=plain)
        self.assertTrue(self.work(run_id).is_relative_to(self.run_dir(run_id)))
        self.assertTrue((self.work(run_id) / "a.txt").exists())
        self.assertFalse((plain / ".git").exists())

    def test_repository_without_a_commit_gets_a_private_copy(self):
        empty = self.tmp / "empty"
        subprocess.run(["git", "init", "-q", str(empty)], check=True)
        (empty / "a.txt").write_text("a\n")
        run_id = self.ready(folder=empty)
        self.assertTrue(self.work(run_id).is_relative_to(self.run_dir(run_id)))
        self.assertTrue((self.work(run_id) / "a.txt").exists())

    def test_low_quota_needs_approval_before_anything_is_prepared(self):
        os.environ["FAKE_LEFT"] = "5"
        done, _ = self.prepare()
        self.assertEqual(done.returncode, 3, done.stderr)
        self.assertIn("--approved", done.stdout)
        self.assertEqual(self.records(), [])
        self.assertEqual(self.worktrees(), 1)
        run_id = self.ready(extra=["--approved"])
        self.assertTrue(self.record(run_id)["approved"])

    def test_third_run_in_a_low_window_is_refused(self):
        os.environ["FAKE_LEFT"] = "20"
        codes = []
        for _ in range(3):
            done, run_id = self.prepare(mode="read")
            codes.append(done.returncode)
            if run_id:
                self.launch(run_id).wait(timeout=20)
        self.assertEqual(codes, [0, 0, 3])

    def test_low_quota_allows_one_run_at_a_time(self):
        os.environ["FAKE_LEFT"] = "20"
        self.ready()
        self.assertEqual(self.prepare()[0].returncode, 3)

    def test_preparing_never_writes_through_a_link_into_the_project(self):
        # A committed link to a folder of the project, replaced by a real folder and not
        # committed; and a committed file replaced by a folder.
        (self.repo / "real").mkdir()
        (self.repo / "real" / "f.txt").write_text("real\n")
        (self.repo / "link").symlink_to(self.repo / "real")
        (self.repo / "plain").write_text("a file\n")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-qm", "link")
        (self.repo / "link").unlink()
        (self.repo / "link").mkdir()
        (self.repo / "link" / "f.txt").write_text("uncommitted\n")
        (self.repo / "plain").unlink()
        (self.repo / "plain").mkdir()
        (self.repo / "plain" / "g.txt").write_text("now a folder\n")
        work = self.work(self.ready())
        self.assertEqual((self.repo / "real" / "f.txt").read_text(), "real\n")
        self.assertFalse((work / "link").is_symlink())
        self.assertEqual((work / "link" / "f.txt").read_text(), "uncommitted\n")
        self.assertEqual((work / "real" / "f.txt").read_text(), "real\n")
        self.assertEqual((work / "plain" / "g.txt").read_text(), "now a folder\n")

    def test_a_failed_prepare_leaves_no_worktree_behind(self):
        secret = self.repo / "unreadable.txt"
        secret.write_text("x\n")
        secret.chmod(0)
        self.addCleanup(secret.chmod, 0o644)
        done, _ = self.prepare()
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertEqual(self.worktrees(), 1)
        self.assertEqual(list((self.repo / ".worktrees").iterdir()), [])
        self.assertEqual(self.records(), [])

    def test_a_delegation_worktree_is_not_taken_for_the_project(self):
        work = self.work(self.ready())
        (work / "sub").mkdir()
        for folder in (work, work / "sub", self.repo / ".worktrees"):
            done, _ = self.prepare(folder=folder)
            self.assertEqual(done.returncode, 2, f"{folder}\n{done.stdout}{done.stderr}")
            self.assertIn("worktree", done.stderr)
        self.assertEqual(self.worktrees(), 2)
        self.assertEqual(len(self.records()), 1)

    def test_bad_input_is_a_usage_error(self):
        self.assertEqual(self.prepare(folder=self.tmp / "missing")[0].returncode, 2)
        self.assertEqual(self.prepare(folder=Path.home())[0].returncode, 2)
        self.brief.write_text("  \n")
        self.assertEqual(self.prepare()[0].returncode, 2)
        self.assertEqual(self.records(), [])


class LaunchTests(TerminalCase):
    def arguments(self, tool, mode, extra=(), folder=None):
        seen = self.tmp / f"{tool}-{mode}.json"
        os.environ["FAKE_ARGS"] = str(seen)
        run_id = self.ready(tool=tool, mode=mode, extra=extra, folder=folder)
        self.launch(run_id).wait(timeout=20)
        data = json.loads(seen.read_text())
        self.assertFalse([a for a in data["argv"] if a.startswith("--dangerously")])
        return run_id, data["argv"], Path(data["cwd"])

    def test_codex_edits_only_its_worktree_and_asks_for_approval(self):
        run_id, argv, cwd = self.arguments("codex", "edit", ["--model", "some-model"])
        self.assertEqual(cwd, self.work(run_id))
        self.assertEqual(argv[argv.index("-s") + 1], "workspace-write")
        self.assertEqual(argv[argv.index("-a") + 1], "on-request")
        self.assertEqual(argv[argv.index("-C") + 1], str(cwd))
        self.assertEqual(argv[argv.index("-m") + 1], "some-model")
        self.assertIn("sandbox_workspace_write.writable_roots=[]", argv)
        self.assertEqual(argv[-2], "--")
        self.assertTrue(argv[-1].startswith(BRIEF))
        self.assertIn(f"(delegation run {run_id})", argv[-1])
        self.assertNotIn("exec", argv)
        self.assertNotIn("--add-dir", argv)

    def test_a_subfolder_starts_in_the_same_subfolder_of_the_worktree(self):
        (self.repo / "sub").mkdir()
        run_id, argv, cwd = self.arguments("codex", "edit", folder=self.repo / "sub")
        self.assertEqual(cwd, self.work(run_id) / "sub")
        self.assertEqual(argv[argv.index("--add-dir") + 1], str(self.work(run_id)))

    def test_a_project_in_a_temp_folder_cannot_be_written_through_temp_access(self):
        flags = ["sandbox_workspace_write.exclude_slash_tmp=true",
                 "sandbox_workspace_write.exclude_tmpdir_env_var=true"]
        _, argv, _ = self.arguments("codex", "edit")  # self.repo is under the temp folder
        self.assertTrue(set(flags) <= set(argv), argv)
        with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
            (Path(folder) / "a.txt").write_text("a")
            os.environ["FAKE_ARGS"] = str(self.tmp / "home-folder.json")
            run_id = self.ready(folder=Path(folder))
            self.launch(run_id).wait(timeout=20)
        argv = json.loads((self.tmp / "home-folder.json").read_text())["argv"]
        self.assertFalse(set(flags) & set(argv), argv)

    def test_codex_review_is_read_only_and_never_asks_to_write(self):
        _, argv, _ = self.arguments("codex", "read")
        self.assertEqual(argv[argv.index("-s") + 1], "read-only")
        self.assertEqual(argv[argv.index("-a") + 1], "never")

    def test_antigravity_starts_interactively_with_its_own_prompts(self):
        for mode, agy_mode in (("edit", "accept-edits"), ("read", "plan")):
            run_id, argv, cwd = self.arguments("agy", mode)
            self.assertEqual(cwd, self.work(run_id))
            self.assertEqual(argv[argv.index("--mode") + 1], agy_mode)
            self.assertIn(f"(delegation run {run_id})", argv[argv.index("-i") + 1])
            self.assertNotIn("-p", argv)

    def test_antigravity_is_given_the_worktree_as_its_workspace(self):
        # Started in the worktree alone, it once ran with no workspace and searched the
        # home folder for the files.
        run_id, argv, _ = self.arguments("agy", "edit")
        work = str(self.work(run_id))
        self.assertEqual(argv[argv.index("--add-dir") + 1], work)
        self.assertIn(work, argv[argv.index("-i") + 1])

    def test_a_run_is_launched_by_one_terminal_only(self):
        import fcntl
        run_id = self.ready()
        with open(self.tmp / "home" / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # another launch is checking this run
            tool = subprocess.Popen([sys.executable, str(SCRIPT), "launch", run_id],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(lambda: (tool.kill(), tool.wait()))
            time.sleep(1.5)
            self.assertEqual(self.record(run_id)["status"], "prepared")
        tool.wait(timeout=20)
        self.assertEqual(self.record(run_id)["status"], "running")

    def test_a_run_is_launched_only_once(self):
        run_id = self.ready()
        self.launch(run_id).wait(timeout=20)
        self.assertEqual(self.cli("launch", run_id).returncode, 4)
        self.assertEqual(self.cli("launch", "nope").returncode, 2)

    def test_a_tool_that_cannot_start_is_reported(self):
        run_id = self.ready()
        os.environ["CODEX_BIN"] = str(self.tmp / "missing")
        done = self.cli("launch", run_id)
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.record(run_id)["status"], "failed")


class FollowupTests(TerminalCase):
    def test_follow_up_resumes_the_same_session_in_the_same_worktree(self):
        for tool in ("codex", "agy"):
            run_id, _ = self.finished("edit", tool=tool)
            first = self.record(run_id)
            done = self.followup(run_id)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn(f"launch {run_id}", done.stdout)
            seen = self.tmp / f"again-{tool}.json"
            os.environ["FAKE_ARGS"] = str(seen)
            self.launch(run_id, "edit_more").wait(timeout=20)
            self.assertEqual(self.watch(run_id).returncode, 0)
            data = json.loads(seen.read_text())
            argv = data["argv"]
            self.assertEqual(data["cwd"], first["work"])
            if tool == "codex":
                self.assertEqual((argv[0], argv[-3], argv[-2]), ("resume", first["session"], "--"))
                self.assertEqual(argv[argv.index("-s") + 1], "workspace-write")
            else:
                self.assertEqual(argv[argv.index("--conversation") + 1], first["session"])
            self.assertTrue((self.work(run_id) / "helper.txt").exists())
            self.assertIn("more.txt", self.record(run_id)["changed_files"])
            del os.environ["FAKE_ARGS"]

    def test_follow_up_waits_for_the_tool_to_be_closed(self):
        run_id = self.ready()
        self.launch(run_id, "stay_open")
        self.watch(run_id)
        done = self.followup(run_id)
        self.assertEqual(done.returncode, 4)
        self.assertIn("still open", done.stdout)

    def test_follow_up_needs_a_session_to_resume(self):
        self.assertEqual(self.followup(self.ready()).returncode, 4)

    def test_follow_up_checks_quota_again(self):
        run_id, _ = self.finished()
        os.environ["FAKE_LEFT"] = "5"
        self.assertEqual(self.followup(run_id).returncode, 3)


class WatchTests(TerminalCase):
    def watched(self, scenario, status, tool="codex", **limits):  # one run per call
        run_id = self.ready(tool=tool)
        process = self.launch(run_id, scenario)
        done = self.watch(run_id, **limits)
        self.assertEqual(self.record(run_id)["status"], status, done.stdout + done.stderr)
        self.assertEqual(done.returncode, 0 if status == "finished" else 1)
        return run_id, process, done

    def test_finished_turn_gives_the_answer(self):
        for tool in ("codex", "agy"):
            run_id, _, done = self.watched("ok", "finished", tool=tool)
            self.assertEqual(Path(self.record(run_id)["final"]).read_text(), "done", tool)
            self.assertIn("changed files: none", done.stdout)
            self.assertIn(f"{tool}: ok", done.stdout)

    def test_an_edit_task_that_changed_nothing_is_pointed_out(self):
        # A helper that could not find the files still ends its turn with an answer.
        _, _, done = self.watched("ok", "finished", tool="agy")
        self.assertIn("changed no files", done.stdout)
        run_id, _ = self.finished("edit")
        self.assertNotIn("changed no files", self.cli("watch", run_id).stdout)

    def test_finished_while_the_tool_stays_open(self):
        for tool in ("codex", "agy"):
            _, process, _ = self.watched("stay_open", "finished", tool=tool)
            self.assertIsNone(process.poll(), tool)

    def test_quiet_run_is_reported_and_left_running(self):
        for tool in ("codex", "agy"):
            _, process, done = self.watched("quiet", "quiet", tool=tool)
            self.assertIsNone(process.poll(), tool)
            self.assertIn("approval", done.stdout)

    def test_tool_closed_before_finishing(self):
        run_id = self.ready()
        self.launch(run_id, "no_turn_end").wait(timeout=20)
        self.assertEqual(self.watch(run_id).returncode, 1)
        self.assertEqual(self.record(run_id)["status"], "closed")

    def test_interrupted_turn(self):
        self.watched("abort", "aborted")

    def test_never_launched(self):
        run_id = self.ready()
        self.assertEqual(self.watch(run_id, startup=0.02).returncode, 1)
        self.assertEqual(self.record(run_id)["status"], "not_started")

    def test_another_session_is_not_mistaken_for_this_run(self):
        other = Path(os.environ["CODEX_HOME"]) / "sessions" / "2026" / "01" / "01"
        other.mkdir(parents=True)
        lines = [{"type": "session_meta", "payload": {"id": "o", "source": "cli"}},
                 {"type": "event_msg", "payload": {"type": "task_complete"}}]
        run_id = self.ready()
        self.launch(run_id, "no_session")
        (other / "rollout-x-o.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines))
        self.assertEqual(self.watch(run_id, startup=0.02).returncode, 1)
        self.assertEqual(self.record(run_id)["status"], "not_started")

    def test_silent_subagent_is_noticed_while_the_main_agent_waits(self):
        _, _, done = self.watched("subagent_quiet", "quiet")
        self.assertIn("sub-agent", done.stdout)

    def test_working_subagent_is_not_quiet_while_the_main_agent_is(self):
        self.watched("subagent_busy", "finished")

class SessionLogTests(TerminalCase):
    def test_a_growing_session_file_is_parsed_once_line_by_line(self):
        import delegate
        path = self.tmp / "rollout.jsonl"
        lines = [json.dumps({"type": "session_meta", "payload": {"id": "s"}}),
                 json.dumps({"type": "event_msg", "payload": {"type": "task_started"}}),
                 json.dumps({"type": "response_item", "payload": {"text": "(delegation run r)"}}),
                 json.dumps({"type": "event_msg",
                             "payload": {"type": "task_complete", "last_agent_message": "ok"}})]
        log = delegate.SessionLog(path, "(delegation run r)")
        with mock.patch.object(delegate.json, "loads", wraps=json.loads) as parsed:
            path.write_text(lines[0] + "\n" + lines[1] + "\n" + lines[2][:10])
            self.assertFalse(log.update().seen)
            with open(path, "a") as handle:
                handle.write(lines[2][10:] + "\n")
            self.assertEqual(delegate.turn_state("codex", log.update()), ("running", None))
            with open(path, "a") as handle:
                handle.write(lines[3] + "\n")
            for _ in range(3):
                state = delegate.turn_state("codex", log.update())
        self.assertEqual(state, ("finished", "ok"))
        self.assertEqual(parsed.call_count, len(lines))
        self.assertEqual(log.first["payload"]["id"], "s")


class ChangeTests(TerminalCase):
    def setUp(self):
        super().setUp()
        (self.repo / ".gitignore").write_text("out/\n.env\nbuilt.txt\n")
        (self.repo / "built.txt").write_text("tracked although ignored\n")
        self.git(self.repo, "add", "-f", ".gitignore", "built.txt")
        self.git(self.repo, "commit", "-qm", "ignore")
        (self.repo / ".env").write_text("SECRET=1\n")
        (self.repo / "mine.txt").write_text("my uncommitted work\n")

    def test_the_real_folder_is_untouched_until_apply(self):
        run_id, done = self.finished("edit_ignored")
        self.assertEqual((self.repo / "README.txt").read_text(), "one\ntwo\nthree\n")
        self.assertFalse((self.repo / "helper.txt").exists())
        record = self.record(run_id)
        self.assertEqual(record["changed_files"], ["README.txt", "helper.txt"])
        self.assertEqual(record["left_out"], ["out/"])
        patch = Path(record["patch"]).read_text()
        self.assertNotIn("SECRET", patch)
        self.assertNotIn("my uncommitted work", patch)
        self.assertIn("out/", done.stdout)

    def test_changes_command_refreshes_the_patch(self):
        run_id, _ = self.finished("edit")
        (self.work(run_id) / "built.txt").write_text("changed later\n")
        done = self.cli("changes", run_id)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("built.txt", self.record(run_id)["changed_files"])

    def test_review_that_changed_files_is_flagged_and_never_applied(self):
        run_id, done = self.finished("edit", mode="read")
        self.assertIn("WARNING", done.stdout)
        self.assertEqual(self.cli("apply", run_id).returncode, 4)

    def test_apply_brings_the_changes_over_and_commits_nothing(self):
        run_id, _ = self.finished("edit")
        (self.repo / "mine.txt").write_text("more of my work\n")
        done = self.cli("apply", run_id)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("TWO by helper", (self.repo / "README.txt").read_text())
        self.assertEqual((self.repo / "mine.txt").read_text(), "more of my work\n")
        self.assertEqual(self.git(self.repo, "diff", "--cached", "--name-only"), "")
        self.assertEqual(self.git(self.repo, "log", "--oneline").count("\n"), 2)
        self.assertIn("nothing", self.cli("apply", run_id).stdout)

    def test_apply_refuses_when_the_same_lines_changed_meanwhile(self):
        run_id, _ = self.finished("edit")
        (self.repo / "README.txt").write_text("rewritten\n")
        done = self.cli("apply", run_id)
        self.assertEqual(done.returncode, 4, done.stdout)
        self.assertFalse((self.repo / "helper.txt").exists())

    def test_apply_after_a_follow_up_brings_only_the_new_changes(self):
        run_id, _ = self.finished("edit")
        self.cli("apply", run_id)
        self.followup(run_id)
        self.launch(run_id, "edit_more").wait(timeout=20)
        self.watch(run_id)
        self.assertEqual(self.record(run_id)["changed_files"], ["more.txt"])
        done = self.cli("apply", run_id)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue((self.repo / "more.txt").exists())

    def test_apply_refuses_changes_made_after_the_last_review(self):
        run_id, _ = self.finished("edit")
        (self.work(run_id) / "late.txt").write_text("not reviewed\n")
        done = self.cli("apply", run_id)
        self.assertEqual(done.returncode, 4, done.stdout + done.stderr)
        self.assertIn("changes", done.stdout)
        self.assertFalse((self.repo / "helper.txt").exists())
        self.assertFalse((self.repo / "late.txt").exists())
        self.assertIn("late.txt", self.cli("changes", run_id).stdout)
        self.assertEqual(self.cli("apply", run_id).returncode, 0)
        self.assertTrue((self.repo / "late.txt").exists())

    def test_a_write_during_apply_is_kept_for_the_next_review(self):
        import delegate
        run_id, _ = self.finished("edit")
        work, real_git = self.work(run_id), delegate.run_git

        def run_git(*args, cwd):
            out = real_git(*args, cwd=cwd)
            if args[0] == "apply" and "--check" not in args:
                (work / "late.txt").write_text("written while applying\n")
            return out

        with mock.patch.object(delegate, "run_git", run_git), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(delegate.main(["apply", run_id]), 0)
        self.assertFalse((self.repo / "late.txt").exists())
        self.cli("changes", run_id)
        self.assertEqual(self.record(run_id)["changed_files"], ["late.txt"])

    def test_apply_waits_while_a_turn_is_running(self):
        run_id = self.ready()
        self.launch(run_id, "quiet")
        self.watch(run_id)
        self.assertEqual(self.cli("apply", run_id).returncode, 4)

    def test_apply_is_allowed_once_the_turn_finished_even_if_the_tool_is_open(self):
        run_id = self.ready()
        self.launch(run_id, "stay_open")
        self.watch(run_id)
        self.assertEqual(self.cli("apply", run_id).returncode, 0)


class FinishTests(TerminalCase):
    def test_finish_removes_the_worktree_and_keeps_the_record(self):
        run_id, _ = self.finished("edit")
        self.cli("apply", run_id)
        work = self.work(run_id)
        done = self.cli("finish", run_id)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(work.exists())
        self.assertEqual(self.worktrees(), 1)
        self.assertEqual(self.record(run_id)["status"], "removed")
        self.assertTrue(Path(self.record(run_id)["patch"] or self.run_dir(run_id)).exists())
        for command in (("apply", run_id), ("changes", run_id)):
            self.assertEqual(self.cli(*command).returncode, 4, command)
        self.assertEqual(self.followup(run_id).returncode, 4)

    def test_finish_keeps_unapplied_changes_unless_told_to_discard(self):
        run_id, _ = self.finished("edit")
        done = self.cli("finish", run_id)
        self.assertEqual(done.returncode, 4)
        self.assertIn("--discard", done.stdout)
        self.assertTrue(self.work(run_id).exists())
        self.assertEqual(self.cli("finish", run_id, "--discard").returncode, 0)
        self.assertFalse((self.repo / "helper.txt").exists())

    def test_finish_mentions_ignored_files_that_would_be_lost(self):
        (self.repo / ".gitignore").write_text("out/\n")
        run_id, _ = self.finished("edit_ignored")
        self.cli("apply", run_id)
        done = self.cli("finish", run_id)
        self.assertEqual(done.returncode, 4)
        self.assertIn("out/", done.stdout)

    def test_finish_never_removes_a_worktree_inside_its_own(self):
        run_id, _ = self.finished("ok")
        inner = self.work(run_id) / "inner"
        self.git(self.repo, "worktree", "add", "-q", "--detach", inner, "HEAD")
        done = self.cli("finish", run_id, "--discard")
        self.assertEqual(done.returncode, 4, done.stdout + done.stderr)
        self.assertTrue((inner / "README.txt").exists())

    def test_finish_removes_only_the_folder_this_run_made(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        (plain / "a.txt").write_text("a\n")
        run_id, _ = self.finished("ok", folder=plain)
        other = self.make_repo("other")
        path = self.run_dir(run_id) / "result.json"
        record = json.loads(path.read_text())
        record["work"] = str(other)
        path.write_text(json.dumps(record))
        done = self.cli("finish", run_id, "--discard")
        self.assertEqual(done.returncode, 4, done.stdout + done.stderr)
        self.assertTrue((other / "README.txt").exists())

    def test_finish_waits_for_the_tool_to_be_closed(self):
        run_id = self.ready()
        self.launch(run_id, "stay_open")
        self.watch(run_id)
        self.assertEqual(self.cli("finish", run_id, "--discard").returncode, 4)


class PlainFolderTests(TerminalCase):
    def test_plain_folder_skips_secrets_and_caches(self):
        plain = self.tmp / "plain"
        (plain / "node_modules").mkdir(parents=True)
        (plain / "a.txt").write_text("a\n")
        (plain / ".env").write_text("SECRET=1\n")
        run_id = self.ready(folder=plain)
        self.assertFalse((self.work(run_id) / ".env").exists())
        self.launch(run_id, "edit").wait(timeout=20)
        self.assertEqual(self.watch(run_id).returncode, 0)
        self.assertEqual(self.record(run_id)["changed_files"], ["helper.txt"])
        self.assertEqual(self.cli("apply", run_id).returncode, 0)
        self.assertTrue((plain / "helper.txt").exists())
        self.assertEqual(self.cli("finish", run_id).returncode, 0)
        self.assertFalse((plain / ".git").exists())


class OldRecordTests(TerminalCase):
    def test_records_of_the_earlier_headless_mode_are_ignored(self):
        old = self.tmp / "home" / "runs" / "20260101-000000-codex-aaaa"
        old.mkdir(parents=True)
        (old / "result.json").write_text(json.dumps(
            {"id": old.name, "tool": "codex", "mode": "edit", "status": "ok",
             "started_at": "2026-01-01T00:00:00Z", "quota_before": {"band": "low"}}))
        os.environ["FAKE_LEFT"] = "20"
        run_id = self.ready()
        done = self.cli("status", "--json")
        self.assertEqual([r["id"] for r in json.loads(done.stdout)], [run_id], done.stderr)
        done = self.cli("watch", old.name)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)


class StatusTests(TerminalCase):
    def test_status_lists_runs_their_worktree_and_whether_the_tool_is_open(self):
        run_id = self.ready()
        self.launch(run_id, "stay_open")
        done = self.cli("status", "--json")
        rows = json.loads(done.stdout)
        self.assertEqual([(r["id"], r["tool_open"], r["work"]) for r in rows],
                         [(run_id, True, str(self.work(run_id)))])
        self.assertIn(run_id, self.cli("status").stdout)


if __name__ == "__main__":
    unittest.main()
