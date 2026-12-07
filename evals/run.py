#!/usr/bin/env python3
"""Benchmark runner: give the same premise brief to a skill, run it headlessly in Claude Code inside an isolated
workspace, and save its deliverables and conversation transcript.

Usage (from the repository root):
  python evals/run.py 001-open-brief eternityspring/shuohao-skills --run 1 --work /tmp/evals
  python evals/run.py 001-open-brief baseline --run 1 --work /tmp/evals        # no-skill control group
  python evals/run.py 001-open-brief <repo> --run 1 --work /tmp/evals --more   # send one more fixed reply to an existing session

The contestant roster, entry skills, and number of runs per skill are configured in
evals/runs/<premise>/contestants.toml. Every skill receives the same opening prompt and the same standardized
follow-up reply with no extra instructions. Both are configured under [prompts] in contestants.toml; if omitted,
Round 1 defaults apply: when a skill proposes multiple genres or story pitches, run k picks option k (1st on
run 1, 2nd on run 2, etc.), and all other questions defer to the skill's own recommendation.

For safety, the agent can only write inside its own working directory. Shell commands run inside Claude Code's
OS sandbox with no network access, no read access to the home directory, and no read access to anything beside
--work or other contestants' workspaces. No MCP servers are connected.
Use a dedicated directory for --work. Dependencies: authenticated claude CLI and git. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"

MODEL = "claude-opus-5-5"
EFFORT = "high"
MAX_TURNS = 12
TURN_TIMEOUT = 60 * 60

TASK = "I want to write a short drama. The requirements are in premise.md."
TASK_TOOLKIT = "I want to write a short drama using the installed skills. The requirements are in premise.md."
REPLY = ("If you are asking me to choose among several genres or story pitches, pick option {k} "
         "(or the last option if there is no option {k}); for everything else, follow your own recommendation "
         "without asking me again. Please continue until all three deliverables listed in premise.md are written to files.")

ALLOWED = ["Bash", "Skill", "TodoWrite", "Agent"]  # Bash is allowed but confined to the OS sandbox; see fence()
DENIED = ["WebFetch", "WebSearch", "Read(~/**)", "Edit(~/**)", "Write(~/**)"]
ASKING = re.compile(
    r"\?|confirm|please choose|please select|please reply|would you like|which one|which option|let me know",
    re.I,
)


def slug(repo: str) -> str:
    return repo.replace("/", "__")


def roster(premise: str) -> dict:
    return tomllib.loads((EVALS / "runs" / premise / "contestants.toml").read_text(encoding="utf-8"))


def wording(premise: str) -> dict[str, str]:
    """Opening prompt and standardized reply for this round; falls back to Round 1 defaults if omitted."""
    p = roster(premise).get("prompts", {})
    return {"task": p.get("task", TASK), "toolkit": p.get("toolkit", TASK_TOOLKIT), "reply": p.get("reply", REPLY)}


def contestant(premise: str, repo: str) -> dict:
    for c in roster(premise)["contestants"]:
        if c["repo"].lower() == repo.lower():
            return c
    sys.exit(f"{repo} is not listed in evals/runs/{premise}/contestants.toml")


def fetch(repo: str, src_root: Path) -> tuple[Path, str]:
    """Shallow-clone into src_root and return (path, commit). Reuses existing clone to pin the version across runs."""
    dest = src_root / slug(repo)
    if not dest.exists():
        subprocess.run(["git", "clone", "-q", "--depth", "1", f"https://github.com/{repo}.git", str(dest)], check=True)
    commit = subprocess.run(["git", "-C", str(dest), "rev-parse", "HEAD"], check=True, capture_output=True,
                            text=True).stdout.strip()
    return dest, commit


def skill_dirs(src: Path) -> dict[str, Path]:
    """Locate skill directories in a repo (shortest path wins on name collision), matching the skills CLI default."""
    found: dict[str, Path] = {}
    for p in sorted(src.rglob("*"), key=lambda p: len(p.parts)):
        if ".git" in p.parts or p.name.lower() != "skill.md":
            continue
        name = src.name.split("__", 1)[-1] if p.parent == src else p.parent.name
        found.setdefault(name, p.parent)
    return found


def install(src: Path, ws: Path) -> list[str]:
    target = ws / ".claude" / "skills"
    target.mkdir(parents=True)
    dirs = skill_dirs(src)
    if not dirs:  # Some repositories package skills as .skill (zip) archives
        unpacked = Path(tempfile.mkdtemp(dir=src.parent, prefix=src.name + ".unpacked."))
        for pkg in src.glob("*.skill"):
            with zipfile.ZipFile(pkg) as z:
                z.extractall(unpacked / pkg.stem)
        dirs = skill_dirs(unpacked)
    ignore = shutil.ignore_patterns(".git")
    for name, d in dirs.items():
        shutil.copytree(d, target / name, ignore=ignore)
    return sorted(dirs)


def fence(ws: Path, work: Path, others: list[Path]) -> tuple[list[str], list[str], dict]:
    """Permission fence: tool allow/deny rules plus Bash OS sandbox settings. Managed in two layers so both must be set.
    Write permissions use absolute paths because relative ./ shifts if the agent runs cd."""
    allow = ALLOWED + [f"Edit(/{ws}/**)", f"Write(/{ws}/**)"]
    blocked = [p for p in work.parent.iterdir() if p.is_dir() and p != work]
    blocked += [work / "src", work / "logs", *others]
    deny = DENIED + [f"Read(/{p}/**)" for p in blocked]
    settings = {"sandbox": {"enabled": True, "failIfUnavailable": True, "autoAllowBashIfSandboxed": True,
                            "allowUnsandboxedCommands": False,
                            "network": {"allowedDomains": [], "allowLocalBinding": False},
                            "filesystem": {"denyRead": ["~/", str(work.parent)], "allowRead": [str(ws)]}}}
    return allow, deny, settings


def claude(ws: Path, prompt: str, session: str, resume: bool, log: Path, allow: list[str], deny: list[str],
           settings: dict) -> dict:
    cmd = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose",
           "--model", MODEL, "--effort", EFFORT, "--setting-sources", "project", "--settings", json.dumps(settings),
           "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
           "--permission-mode", "dontAsk", "--allowedTools", *allow, "--disallowedTools", *deny]
    cmd += ["--resume", session] if resume else ["--session-id", session]
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    tools: dict[str, int] = {}
    result: dict = {}
    with log.open("a", encoding="utf-8", buffering=1) as f, subprocess.Popen(cmd, cwd=ws, env=env, stdout=subprocess.PIPE,
                                                                 stderr=subprocess.STDOUT, text=True) as proc:
        try:
            for line in proc.stdout:
                f.write(line)
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "assistant":
                    for block in ev.get("message", {}).get("content", []):
                        if block.get("type") == "tool_use":
                            name = block["name"]
                            if name == "Skill":
                                name = f"Skill({block.get('input', {}).get('skill', '?')})"
                            tools[name] = tools.get(name, 0) + 1
                elif ev.get("type") == "result":
                    result = ev
            proc.wait(timeout=TURN_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            result = {"is_error": True, "result": "(timed out; process terminated)"}
    result["tools"] = tools
    return result


def deliverables(ws: Path) -> list[Path]:
    return sorted(p for p in ws.rglob("*") if p.is_file() and ".claude" not in p.relative_to(ws).parts
                  and p.name != "premise.md")


def snapshot(ws: Path) -> dict[str, tuple[int, int]]:
    return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in deliverables(ws)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("premise", help="Filename under evals/premises/ without .md")
    ap.add_argument("repo", help="owner/repo, or baseline")
    ap.add_argument("--run", type=int, default=1, help="1-based run number; also selects option k in the fixed reply")
    ap.add_argument("--work", required=True, type=Path, help="Dedicated directory outside the repo for clones, workspaces, and logs")
    ap.add_argument("--more", action="store_true", help="Send one additional fixed reply to an existing session")
    args = ap.parse_args()

    work = args.work.resolve()
    c = contestant(args.premise, args.repo)
    runs = roster(args.premise).get("runs", 1)
    if not 1 <= args.run <= runs:
        sys.exit(f"--run must be between 1 and {runs}")
    tag = f"run-{args.run}"
    ws_root = work / "ws" / args.premise
    ws = ws_root / slug(c["repo"]) / tag
    others = [ws_root / slug(o["repo"]) / f"run-{n}" for o in roster(args.premise)["contestants"]
              for n in range(1, runs + 1)]
    others = [p for p in others if p != ws]
    out = EVALS / "runs" / args.premise / slug(c["repo"]) / tag
    logs = work / "logs" / args.premise
    logs.mkdir(parents=True, exist_ok=True)
    state_path = logs / f"{slug(c['repo'])}.{tag}.state.json"
    log = logs / f"{slug(c['repo'])}.{tag}.jsonl"
    said = wording(args.premise)
    reply = said["reply"].format(k=args.run)

    if args.more:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        prompts = [reply]
    else:
        if ws.exists():
            sys.exit(f"{ws} already exists; remove it first to re-run")
        ws.mkdir(parents=True)
        shutil.copy(EVALS / "premises" / f"{args.premise}.md", ws / "premise.md")
        state = {"repo": c["repo"], "premise": args.premise, "run": args.run, "session": str(uuid.uuid4()),
                 "turns": [], "model": MODEL, "effort": EFFORT,
                 "started": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                 "claude_code": subprocess.run(["claude", "--version"], capture_output=True, text=True).stdout.strip()}
        if c["repo"] == "baseline":
            state.update(commit=None, installed=[])
            first = said["task"]
        else:
            src, state["commit"] = fetch(c["repo"], work / "src")
            state["installed"] = install(src, ws)
            first = f"/{c['entry']} {said['task']}" if c.get("entry") else said["toolkit"]
        prompts = [first] + [reply] * (MAX_TURNS - 1)

    allow, deny, settings = fence(ws, work, others)
    idle = 0
    for prompt in prompts:
        resume = bool(state["turns"])
        before = snapshot(ws)
        r = claude(ws, prompt, state["session"], resume, log, allow, deny, settings)
        changed = snapshot(ws) != before
        state["turns"].append({"user": prompt, "agent": r.get("result", ""), "tools": r["tools"], "changed": changed,
                               "denied": [d.get("tool_name") for d in r.get("permission_denials", [])],
                               "cost_usd": r.get("total_cost_usd"), "duration_s": round(r.get("duration_ms", 0) / 1000),
                               "error": r.get("is_error", False)})
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[{c['repo']} {tag}] Turn {len(state['turns'])}: {len(deliverables(ws))} files, "
              f"{'changed' if changed else 'unchanged'}, {state['turns'][-1]['duration_s']}s", flush=True)
        if r.get("is_error"):
            break
        # Stop if the agent stopped asking questions and made no file changes while deliverables exist; also stop after 3 idle turns.
        if not changed and not ASKING.search(r.get("result", "")[-400:]) and deliverables(ws):
            break
        idle = 0 if changed else idle + 1
        if idle >= 3:
            break

    state["finished"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    save(ws, out, state)


def save(ws: Path, out: Path, state: dict) -> None:
    if out.exists():
        shutil.rmtree(out)
    (out / "output").mkdir(parents=True)
    for p in deliverables(ws):
        dest = out / "output" / p.relative_to(ws)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(p, dest)
    lines = [f"# {state['repo']} · Run {state.get('run', 1)}", ""]
    if state["repo"] != "baseline":
        lines += [f"- Repository: https://github.com/{state['repo']}/tree/{state['commit']}",
                  f"- Installed skills: {', '.join(state['installed']) or '(none)'}"]
    else:
        lines += ["- Control group: no skills installed"]
    total = sum(t["cost_usd"] or 0 for t in state["turns"])
    lines += [f"- Environment: {state['claude_code']}, model {state['model']}, effort {state['effort']}",
              f"- Started: {state['started']}, finished: {state.get('finished', '—')}",
              f"- Turns: {len(state['turns'])}, total duration {sum(t['duration_s'] for t in state['turns']) // 60} min, "
              f"estimated API cost ${total:.2f}", ""]
    for i, t in enumerate(state["turns"], 1):
        tools = ", ".join(f"{k}x{v}" for k, v in sorted(t["tools"].items())) or "none"
        lines += [f"## Turn {i}", "", "**User:**", "", t["user"], "", f"**Tool calls:** {tools}", ""]
        if t["denied"]:
            lines += [f"**Denied tools:** {', '.join(t['denied'])}", ""]
        lines += ["**Agent final reply:**", "", t["agent"].strip() or "(empty)", ""]
    (out / "transcript.md").write_text("\n".join(lines), encoding="utf-8")
    meta = {k: v for k, v in state.items() if k != "turns"} | {"turns": len(state["turns"])}
    (out / "run.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
