#!/usr/bin/env python3
"""Stands in for `codex`, `agy` and `claude` in tests. Spends no quota.

FAKE_LEFT      percent of quota left reported by the quota calls (default 90)
FAKE_CLAUDE    "model" makes Claude's usage reply look like a model answered it
FAKE_QUOTA     "hang" or "garbage" to break the quota calls
FAKE_SCENARIO  how a session behaves once it is launched
FAKE_ARGS      file that receives the arguments and folder of a launch
"""
import json
import os
import sys
import time
from pathlib import Path

LEFT = float(os.environ.get("FAKE_LEFT", "90"))
SCENARIO = os.environ.get("FAKE_SCENARIO", "ok")


def say(text):
    print(text, flush=True)


def break_quota():
    mode = os.environ.get("FAKE_QUOTA")
    if mode == "hang":
        time.sleep(60)
    if mode == "garbage":
        say("nonsense")
        sys.exit(0)


def codex_app_server():
    break_quota()
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("method") == "initialize":
            say(json.dumps({"id": msg["id"], "result": {}}))
        elif msg.get("method") == "account/rateLimits/read":
            window = lambda used, mins: {"usedPercent": used, "windowDurationMins": mins,
                                         "resetsAt": int(time.time()) + 3600}
            say(json.dumps({"id": msg["id"], "result": {
                "ordinaryUsageAllowed": LEFT > 0,
                "rateLimits": {"primary": window(100 - LEFT, 300),
                               "secondary": window(0, 10080)}}}))


def agy_usage():
    break_quota()
    reset = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))
    rows = []
    for group in ("Gemini Models", "Claude and GPT models"):
        rows.append(f"{group}\tWeekly Limit Remaining\t100%\t{reset}")
        rows.append(f"{group}\tFive Hour Limit Remaining\t{LEFT:g}%\t{reset}")
    say(json.dumps({"status": "SUCCESS", "response": "\n".join(rows) + "\n"}))


def claude_usage():
    break_quota()
    if os.environ.get("FAKE_ENV_OUT"):
        with open(os.environ["FAKE_ENV_OUT"], "w") as handle:
            handle.write("\n".join(sorted(os.environ)))
    report = (f"Current session: {100 - LEFT:g}% used \u00b7 resets Jan 1 at 4:10pm (Asia/Tokyo)\n"
              "Current week (all models): 10% used \u00b7 resets Jan 6 at 9:30am (Asia/Tokyo)\n")
    used_model = os.environ.get("FAKE_CLAUDE") == "model"
    say(json.dumps({"type": "result", "is_error": False, "num_turns": 1 if used_model else 0,
                    "total_cost_usd": 0.01 if used_model else 0, "result": report}))


def add(path, record):
    with open(path, "a") as handle:
        handle.write(json.dumps(record) + "\n")


def edit_files():
    Path("helper.txt").write_text("from the helper\n")
    if Path("README.txt").exists():
        Path("README.txt").write_text("one\nTWO by helper\nthree\n")
    if SCENARIO == "edit_ignored":
        Path("out").mkdir(exist_ok=True)
        Path("out/new.csv").write_text("x\n")


class Rollout:
    """A Codex session file, written the way the interactive tool writes it."""

    def __init__(self, thread, source="cli"):
        folder = Path(os.environ["CODEX_HOME"]) / "sessions" / "2026" / "01" / "01"
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / f"rollout-x-{thread}.jsonl"
        if not self.path.exists():  # a resumed session goes on in the same file
            self.line("session_meta", id=thread, cwd=os.getcwd(), source=source)

    def line(self, kind, **payload):
        add(self.path, {"timestamp": "t", "type": kind, "payload": payload})

    def event(self, kind, **payload):
        self.line("event_msg", type=kind, **payload)

    def says(self, text, role="assistant"):
        self.line("response_item", type="message", role=role,
                  content=[{"type": "input_text", "text": text}])


def codex_session(prompt, resumed):
    if SCENARIO == "no_session":
        time.sleep(60)
    thread = resumed or f"t{os.getpid()}"
    main = Rollout(thread)
    main.event("task_started")
    main.says(prompt, "user")

    def complete(text="done"):
        main.event("task_complete", last_agent_message=text)

    if SCENARIO in ("ok", "stay_open"):
        complete()
        if SCENARIO == "stay_open":
            time.sleep(60)
    elif SCENARIO in ("edit", "edit_ignored"):
        edit_files()
        complete()
    elif SCENARIO == "edit_more":
        Path("more.txt").write_text("follow-up\n")
        complete()
    elif SCENARIO == "quiet":
        time.sleep(60)
    elif SCENARIO == "abort":
        main.event("turn_aborted", reason="interrupted")
        time.sleep(60)
    elif SCENARIO in ("subagent_quiet", "subagent_busy"):
        child = Rollout(thread + "c", {"subagent": {"thread_spawn": {"parent_thread_id": thread}}})
        child.says(prompt, "user")  # a sub-agent's history can repeat the task
        child.event("task_started")
        if SCENARIO == "subagent_quiet":
            while True:  # the main agent keeps polling while the sub-agent does nothing
                main.says("still waiting")
                time.sleep(0.1)
        for _ in range(20):
            child.says("working")
            time.sleep(0.2)
        child.event("task_complete", last_agent_message="ok")
        complete()


def agy_session(prompt, resumed):
    if SCENARIO == "no_session":
        time.sleep(60)
    logs = (Path(os.environ["AGY_HOME"]) / "brain" / (resumed or f"c{os.getpid()}") /
            ".system_generated" / "logs")
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / "transcript.jsonl"

    def step(kind, **fields):
        add(path, {"type": kind, "status": "DONE", **fields})

    step("USER_INPUT", content=prompt)
    step("PLANNER_RESPONSE", tool_calls=[{"name": "view_file"}])
    if SCENARIO == "quiet":
        time.sleep(60)
    if SCENARIO == "edit":
        edit_files()
    elif SCENARIO == "edit_more":
        Path("more.txt").write_text("follow-up\n")
    step("GENERIC", content="tool output")
    step("PLANNER_RESPONSE", content="done")
    if SCENARIO == "stay_open":
        time.sleep(60)


def launched(tool, args):
    if os.environ.get("FAKE_ARGS"):
        Path(os.environ["FAKE_ARGS"]).write_text(json.dumps({"argv": args, "cwd": os.getcwd()}))
    if tool == "agy":
        resumed = args[args.index("--conversation") + 1] if "--conversation" in args else None
        agy_session(args[args.index("-i") + 1], resumed)
    else:
        codex_session(args[-1], args[-3] if args[0] == "resume" else None)


def main():
    args = sys.argv[1:]
    if "--version" in args:
        say("codex-cli 9.9.9")
    elif args[:1] == ["app-server"]:
        codex_app_server()
    elif args[:2] == ["-p", "/usage"] and "--no-session-persistence" in args:
        claude_usage()
    elif args[:2] == ["-p", "/usage"]:
        agy_usage()
    elif "-i" in args:
        launched("agy", args)
    else:
        launched("codex", args)


main()
