"""Evaluation record pages: overview, individual runs, blind comparisons, story cards,
judge health checks, and process timeline under /evals/<round>/.

Called by build_site.py. All figures on these pages are computed at site build time
from evals/runs/<round>/ (see evals/stats.py); logs, blinded drafts, and judge prompts
are read directly from repository files rather than copied by hand. Standard library only.
"""
from __future__ import annotations

import datetime as dt
import functools
import hashlib
import html
import json
import re
import sys
import tomllib
from pathlib import Path

from lib import ROOT

sys.path.insert(0, str(ROOT / "evals"))
import judge  # noqa: E402
import run as runner  # noqa: E402
from stats import Round, pct, wilson  # noqa: E402

e = functools.partial(html.escape, quote=True)
UTC = dt.timezone.utc
TRACK = {"script": "Scripts", "outline": "Characters & outline"}
TRACK_PARTS = {"script": "episodes 1–3 scripts", "outline": "character bios and episode outline"}
JUDGE_NAME = {"opus": "Opus (primary)", "gpt": "GPT (second opinion)"}
JUDGE_SHORT = {"opus": "Opus", "gpt": "GPT"}
JUDGE_MODEL = {
    "opus": f"{judge.MODEL}, reasoning effort {judge.EFFORT}, via headless Claude Code with no tools",
    "gpt": f"{judge.GPT_MODEL}, reasoning effort {judge.GPT_EFFORT}, via Codex CLI in a read-only sandbox and empty directory",
}
WTL = {"W": "Win", "T": "Tie", "L": "Loss"}
BLOCKED = re.compile(
    r"Permission to use \w+ has been denied|denied by your permission settings|Operation not permitted"
    r"|deny network-outbound"
)
LOG_NAMES = {"pilot": "Pilot", "check": "Sandbox check"}


def utc(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(UTC)


def hm(ts: str) -> str:
    return utc(ts).strftime("%H:%M")


def ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def doc(text: str, cls: str = "doc") -> str:
    return f'<pre class="{cls}">{e(text)}</pre>'


def money(x: float) -> str:
    return f"${x:,.2f}"


def ci(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{pct(k, n)} (95% CI {lo:.0%}–{hi:.0%})"


def wtl(rec: list[int] | None) -> str:
    return "-".join(map(str, rec or [0, 0, 0]))


def block_text(content) -> str:
    """Body returned by a tool call: either a plain string or a list of text/image blocks."""
    if isinstance(content, str):
        return content
    out = []
    for b in content or []:
        if b.get("type") == "text":
            out.append(b["text"])
        elif b.get("type") == "image":
            out.append("(image)")
        else:
            out.append(json.dumps(b, ensure_ascii=False))
    return "\n".join(out)


class Record:
    def __init__(self, site, premise: str, slug: str, title: str, repo_url: str, repo_path, display_name) -> None:
        self.site = site
        self.r = Round(premise)
        self.sp = self.r.sp
        self.tracks = TRACK
        self.premise = premise
        self.base = f"/evals/{slug}/"
        self.title = title
        self.repo_url = repo_url
        self.raw = f"{repo_url}/blob/main/evals/runs/{premise}/"
        self.tree = f"{repo_url}/tree/main/evals/runs/{premise}/"
        self.repo_path, self.display_name = repo_path, display_name
        self.deliv = tomllib.loads((self.r.dir / "deliverables.toml").read_text(encoding="utf-8"))
        self.timeline = tomllib.loads((self.r.dir / "timeline.toml").read_text(encoding="utf-8"))["event"]
        self.repos = [c["repo"] for c in self.r.roster["contestants"]]
        self.entry = {c["repo"]: c.get("entry") for c in self.r.roster["contestants"]}
        self.meta = {}
        for repo in self.repos:
            s = repo.replace("/", "__")
            for n in range(1, self.r.runs_per + 1):
                d = self.r.dir / s / f"run-{n}"
                self.meta[f"{s}.run-{n}"] = json.loads((d / "run.json").read_text(encoding="utf-8"))
        # Raw judge responses and prompt hashes; round one only stored GPT's, round two onward stored both judges
        self.raw_calls = {
            j: {
                p.stem: json.loads(p.read_text(encoding="utf-8"))
                for p in sorted((self.r.dir / "judge-raw" / j).glob("*.json"))
            }
            for j in JUDGE_NAME
        }

    # -- Names and links --

    def name(self, slug: str) -> str:
        if slug == "baseline":
            return "Control (no skill)"
        s = self.site.d.by_repo.get(slug.replace("__", "/").lower())
        return self.display_name(s) if s else slug.replace("__", "/")

    def run_url(self, run: str) -> str:
        slug, n = run.rsplit(".", 1)
        return f"{self.base}runs/{slug.lower()}/{n}/"

    def run_link(self, run: str, text: str | None = None) -> str:
        slug, n = run.rsplit(".", 1)
        return f'<a href="{self.run_url(run)}">{e(text or self.name(slug) + " · Run " + n.split("-")[1])}</a>'

    def duel_url(self, track: str, run: str) -> str:
        return f"{self.base}duels/{track}-{self.r.code_of[run]}-{self.r.code_of['baseline.' + run.rsplit('.', 1)[1]]}/"

    def page(
        self,
        path: str,
        title: str,
        description: str,
        body: str,
        crumbs: list[tuple[str, str]] = (),
        wide: bool = False,
    ) -> None:
        trail = [("Tests", "/evals/"), (f"{self.title} record", self.base), *crumbs]
        if path == self.base:
            trail = trail[:2]
        self.site.page(path, title=title, description=description, body=body, crumbs=trail, wide=wide)

    # -- Overview --

    def overview(self) -> None:
        r = self.r
        n_runs = len(self.meta)
        cost = sum(self.run_cost(k) for k in self.meta)
        prem = (ROOT / "evals" / "premises" / f"{self.premise}.md").read_text(encoding="utf-8")
        groups = {j: len(g) for j, g in r.groups.items()}
        n_calls = {j: len(d) for j, d in r.duels.items()}
        steps = [
            ("#input", "Brief", "An open brief: specifies format and three deliverables, with no genre, characters, or plot"),
            (
                "#runs",
                f"{n_runs} runs",
                f"{len(self.repos) - 1} skills plus 1 no-skill control, {r.runs_per} runs each, "
                f"same model, same opening prompt and fixed reply; {money(cost)} total at API rates",
            ),
            (
                "#runs",
                "Locate deliverables",
                "Each run can produce many files; identify the character bios, episode outline, and scripts, then verify by hand",
            ),
            (
                f"{self.tree}blind",
                f"{len(list((r.dir / 'blind').glob('*.md')))} blinded files",
                "Split each run into bios, outline, and scripts with random 3-digit IDs, scrubbing skill, repo, and author names",
            ),
            (
                f"{self.base}stories/",
                f"{len(r.cards)} story cards & clustering",
                "Extract one factual story card per draft, then group stories that are essentially the same plot under different names: "
                + ", ".join(f"{JUDGE_SHORT[j]} found {g} groups" for j, g in groups.items()),
            ),
            (
                f"{self.base}duels/",
                f"{len(r.verdicts('opus'))} blind comparisons",
                "Compare each skill's run n against the control's run n on scripts and characters & outline, in both A/B orders: "
                + ", ".join(f"{JUDGE_NAME[j]} {c} calls" for j, c in n_calls.items()),
            ),
            (
                "#results",
                "Summary",
                "Counts as a win only when the skill wins in both A/B orders, a loss when the control wins in both, and a tie otherwise",
            ),
            (
                f"{self.base}checks/",
                "Judge health checks",
                "Order consistency, position bias, length bias, quote verification, and inter-judge agreement",
            ),
            (
                f"{self.base}timeline/",
                "Process log",
                "Pilots, sandbox checks, and mid-round adjustments in chronological order, with raw logs",
            ),
        ]
        flow = "".join(
            f'<li><a href="{h}"><b>{i}. {e(t)}</b><span>{e(s)}</span></a></li>'
            for i, (h, t, s) in enumerate(steps, 1)
        )
        body = [
            f"<h1>{e(self.title)} evaluation record: Script-writing skills · Open brief</h1>",
            '<p class="lead">This page lays out the entire first evaluation round: everything given to the agent, '
            "every step of each run, what the judges saw, and how they decided. Every step opens into its raw inputs "
            "and outputs. All figures on this page are recomputed from raw repository data when the site builds.</p>",
            '<p class="sub">See the <a href="/evals/#round-1">Tests page</a> for conclusions and per-skill notes. '
            "This page only holds the process and raw evidence.</p>",
            f'<ol class="flow">{flow}</ol>',
        ]

        body.append(
            '<h2 id="input">Everything given to the agent</h2>'
            "<p>Each run starts in a fresh empty directory containing only this brief (premise.md) and the installed skill.</p>"
            f"<h3>Original brief (premise.md)</h3>{doc(prem)}"
            "<h3>Opening prompt</h3><ul>"
            f"<li>Control: <code>{e(runner.TASK)}</code></li>"
            f"<li>With an entry skill: <code>/{e('<entry-skill>')} {e(runner.TASK)}</code> — entry skills are listed in "
            f'<a href="{self.raw}contestants.toml">contestants.toml</a></li>'
            f"<li>Toolkit-style repos without a single entry skill: <code>{e(runner.TASK_TOOLKIT)}</code></li></ul>"
            "<h3>Fixed reply for every subsequent turn</h3>"
            f'{doc(runner.REPLY.replace("{k}", "n"))}'
            "<p>Here n is the run number: run 1 picks option 1, run 2 picks option 2, and run 3 picks option 3. "
            "If the skill does not offer options, it decides on its own.</p>"
            "<h3>Stopping rule</h3>"
            "<p>After a turn finishes, if the agent is not asking a question, made no file edits during that turn, "
            "and the workspace already contains deliverables, the run stops; three consecutive turns with no file edits "
            f"also stop the run; maximum {runner.MAX_TURNS} turns. See "
            f'<a href="{self.repo_url}/blob/main/evals/run.py">evals/run.py</a>.</p>'
        )

        body.append(self.env_html())
        body.append(self.runs_html())

        body.append(
            '<h2 id="results">Summary: vs. control</h2>'
            "<p>Each cell shows Wins-Ties-Losses across three runs. A run counts as a win only when both A/B orders "
            "favor the skill, a loss when both favor the control, and a tie otherwise. Primary results follow Opus, "
            "with GPT as a second opinion; pairs where the two judges disagree are marked \"Disputed\" in the "
            f'<a href="{self.base}duels/">blind comparisons list</a>.</p>'
        )
        body.append(self.results_table())
        body.append(self.pooled())

        body.append(self.verify_html())
        self.page(
            self.base,
            f"{self.title} evaluation record: all runs, blind comparisons, and judging for 10 short-drama script skills",
            f"Full record of {self.title.lower()} of our AI short-drama skill tests: everything given to the agent, "
            f"every step of all {n_runs} runs, blinded drafts, every comparison prompt and verdict, judge health checks, "
            "and the process log, computed directly from raw data.",
            "".join(body),
        )

    def env_html(self) -> str:
        """Environment and permissions section on the overview page."""
        body: list[str] = []
        allow = runner.ALLOWED + ["Edit(/<workspace>/**)", "Write(/<workspace>/**)"]
        deny = runner.DENIED + [
            "Read(/<other-contestants-workspace>/**)",
            "Read(/<cloned-repos>/**)",
            "Read(/<logs-dir>/**)",
        ]
        settings = {
            "sandbox": {
                "enabled": True,
                "failIfUnavailable": True,
                "autoAllowBashIfSandboxed": True,
                "allowUnsandboxedCommands": False,
                "network": {"allowedDomains": [], "allowLocalBinding": False},
                "filesystem": {
                    "denyRead": ["~/", "<parent-of-all-workspaces>"],
                    "allowRead": ["<workspace>"],
                },
            }
        }
        m0 = next(iter(self.meta.values()))
        body.append(
            '<h2 id="env">Environment &amp; permissions</h2><dl class="facts">'
            f'<dt>Agent</dt><dd>Claude Code {e(m0["claude_code"].split()[0])}, headless mode (claude -p), '
            f'model {e(m0["model"])}, reasoning effort {e(m0["effort"])}</dd>'
            "<dt>Setting sources</dt><dd>Project settings inside the workspace only (--setting-sources project), "
            "no MCP servers connected, no host personal instructions or memory loaded</dd>"
            "<dt>Permission mode</dt><dd>dontAsk: any tool outside the allowlist is denied immediately without prompting</dd>"
            f'<dt>Allowed</dt><dd>{", ".join(f"<code>{e(a)}</code>" for a in allow)}</dd>'
            f'<dt>Denied</dt><dd>{", ".join(f"<code>{e(d)}</code>" for d in deny)}</dd>'
            "<dt>CLI tools</dt><dd>python3 3.14 and node 26 available, without third-party packages like matplotlib; "
            "no network access inside the sandbox, so packages cannot be installed</dd>"
            "</dl><p>Bash is allowed, but every command runs inside the OS sandbox (macOS Seatbelt): no network access, "
            "no reading the host home directory or other entrants' workspaces, and writes restricted to the run's own "
            "workspace. Sandbox configuration (angle brackets denote per-run paths):</p>"
            f'{doc(json.dumps(settings, ensure_ascii=False, indent=2), "code")}'
            f'<p>See the <a href="{self.base}timeline/">process log</a> for how this setup was chosen and what failed during testing.</p>'
        )
        return "".join(body)

    def runs_html(self) -> str:
        """Run matrix on the overview page: one cell per entrant per run."""
        body: list[str] = []
        r, n_runs = self.r, len(self.meta)
        body.append(
            f'<h2 id="runs">{n_runs} runs</h2><p>Open any cell to inspect every turn, every tool call and its output, '
            'and every file written.</p><table class="tbl"><thead><tr><th>Entrant</th>'
            + "".join(f"<th>Run {n}</th>" for n in range(1, r.runs_per + 1))
            + "</tr></thead><tbody>"
        )
        for repo in self.repos:
            s = repo.replace("/", "__")
            cells = []
            for n in range(1, r.runs_per + 1):
                k = f"{s}.run-{n}"
                m = self.meta[k]
                cells.append(
                    f'<td><a href="{self.run_url(k)}">{e(self.story_title(k))}</a><br>'
                    f'<small>{m["turns"]} turns · {self.minutes(m)} min · {money(self.run_cost(k))}</small></td>'
                )
            body.append(f"<tr><th>{self.name_cell(s)}</th>{''.join(cells)}</tr>")
        body.append("</tbody></table>")
        return "".join(body)

    def verify_html(self) -> str:
        """Verification section on the overview page."""
        body: list[str] = []
        body.append(
            '<h2 id="verify">How to verify</h2><ul>'
            f'<li>All raw data lives on <a href="{self.tree}">GitHub</a>: every run\'s outputs and transcript, '
            f"raw logs (logs/), blinded drafts seen by judges (blind/), the ID-to-source mapping (blind_key.json), "
            f"and {self.raw_files}.</li>"
            f'<li>Before publication, raw logs were scrubbed with <a href="{self.repo_url}/blob/main/evals/clean_logs.py">clean_logs.py</a>: '
            "local paths, usernames, quota details, and Claude Code internal records were removed while keeping everything else intact. "
            "The exact scrubbing rules are documented at the top of the script.</li>"
            f'<li><a href="{self.raw}MANIFEST.sha256">MANIFEST.sha256</a> records the SHA-256 hash of every file in this round. '
            f"Running <code>python3 evals/verify.py {e(self.premise)}</code> checks every hash, rebuilds every judge prompt, "
            f"{self.fingerprints}, and recomputes the numbers on this page.</li>"
            "<li>If a skill author believes their skill was installed incorrectly, run unfairly, or recorded inaccurately, "
            f'please <a href="{self.repo_url}/issues/new">open an issue on GitHub</a>; we will check against the raw logs and reply publicly.</li></ul>'
        )
        return "".join(body)

    def name_cell(self, slug: str) -> str:
        if slug == "baseline":
            return "Control<br><small>no skill</small>"
        s = self.site.d.by_repo.get(slug.replace("__", "/").lower())
        return f'<a href="{self.repo_path(s)}">{e(self.name(slug))}</a>' if s else e(self.name(slug))

    def story_title(self, run: str) -> str:
        code = self.r.code_of[run]
        card = next(c for c in self.r.cards if c["code"] == code)
        return f'"{card["title"]}"'

    def minutes(self, m: dict) -> int:
        return round((dt.datetime.fromisoformat(m["finished"]) - dt.datetime.fromisoformat(m["started"])).seconds / 60)

    @functools.cache
    def events(self, run: str) -> list[dict]:
        return [json.loads(l) for l in (self.r.dir / "logs" / "runs" / f"{run}.jsonl").open(encoding="utf-8")]

    def run_cost(self, run: str) -> float:
        return sum(ev.get("total_cost_usd") or 0 for ev in self.events(run) if ev["type"] == "result")

    def results_table(self) -> str:
        r = self.r
        rec = {j: r.record(j) for j in r.duels}
        disputed = r.disputed()
        head = "".join(f"<th>{TRACK[t]}<br><small>{JUDGE_NAME[j]}</small></th>" for t in TRACK for j in rec)
        rows = []
        for repo in self.repos[1:]:
            s = repo.replace("/", "__")
            cells = "".join(f"<td>{wtl(rec[j].get((s, t)))}</td>" for t in TRACK for j in rec)
            n_disp = sum(1 for t, run in disputed if run.startswith(s + "."))
            rows.append(f"<tr><th>{self.name_cell(s)}</th>{cells}<td>{n_disp or ''}</td></tr>")
        return (
            f'<table class="tbl"><thead><tr><th>Entrant</th>{head}<th>Disputed</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>'
            '<p class="sub">Listed in roster order, not ranked.</p>'
        )

    def pooled(self) -> str:
        r = self.r
        lines = []
        for j in r.duels:
            outs = r.outcomes(j)
            for t in TRACK:
                vs = [o for (tt, _), o in outs.items() if tt == t]
                w, n = vs.count("W"), len(vs)
                lines.append(
                    f"<li>{JUDGE_NAME[j]}, {TRACK[t]}: skills won {w} of {n} pairs, "
                    f"win rate {ci(w, n)}, {vs.count('T')} ties, {vs.count('L')} losses</li>"
                )
        lo, hi = wilson(3, 3)
        return (
            "<h3>How wide is the uncertainty?</h3>"
            f"<p>Each skill only ran {r.runs_per} times. Even a 3-0 sweep has a 95% confidence interval of {lo:.0%}–{hi:.0%}: "
            "enough to see direction, not enough to rank skills against each other, so we do not rank them here. "
            "Pooling all 10 skills together:</p>"
            f"<ul>{''.join(lines)}</ul>"
        )

    # -- Individual runs --

    def run_pages(self) -> None:
        for run in self.meta:
            self.run_page(run)

    def prompts(self, run: str) -> list[str]:
        slug, n = run.rsplit(".", 1)
        md = (self.r.dir / slug / n / "transcript.md").read_text(encoding="utf-8")
        return [m.group(1) for m in re.finditer(r"## Turn \d+\n\n\*\*User:?\*\*:?\n\n(.*?)\n\n\*\*", md, re.S)]

    def run_page(self, run: str) -> None:
        slug, n = run.rsplit(".", 1)
        m = self.meta[run]
        r = self.r
        code = r.code_of[run]
        d = r.dir / slug / n
        events = self.events(run)
        tools = sum(
            1
            for ev in events
            if ev["type"] == "assistant"
            for b in ev["message"]["content"]
            if b.get("type") == "tool_use"
        )
        repo = m["repo"]
        src = (
            f'<a href="https://github.com/{e(repo)}/tree/{e(m["commit"])}">{e(repo)}@{e(m["commit"][:8])}</a>'
            if m.get("commit")
            else "No skill installed"
        )
        installed = ", ".join(f"<code>{e(x)}</code>" for x in m.get("installed", [])) or "None"
        card = next((c for c in r.cards if c["code"] == code), None)  # Round three does not extract story cards
        duels = self.run_duels(run)
        run_num = n.split("-")[1]
        body = [
            f"<h1>{e(self.name(slug))} · Run {run_num}</h1>",
            f'<p class="lead">{self.run_lead(run, card)}</p>',
            '<dl class="facts">'
            f"<dt>Skill</dt><dd>{src}</dd><dt>Installed skills in workspace</dt><dd>{installed}</dd>"
            f"<dt>Time</dt><dd>{utc(m['started']).strftime('%Y-%m-%d %H:%M')}–{utc(m['finished']).strftime('%H:%M')} (UTC), "
            f"{self.minutes(m)} min</dd>"
            f"<dt>Turns</dt><dd>{m['turns']} turns, {tools} tool calls, {money(self.run_cost(run))} at API rates</dd>"
            f"<dt>Blinded ID</dt><dd>{code} (the only identifier shown to judges)"
            + (f' · <a href="{self.base}stories/#card-{code}">Story card</a>' if card else "")
            + "</dd>"
            f"{duels}"
            f'<dt>Raw files</dt><dd><a href="{self.tree}{e(slug)}/{n}">Outputs &amp; transcript</a> · '
            f'<a href="{self.raw}logs/runs/{e(run)}.jsonl">Raw log</a></dd></dl>',
        ]
        body.append(self.outputs(run, d))
        body.append(
            '<h2>Execution log</h2><p class="sub">In chronological order. Expand any tool call to inspect its full '
            "input and output; Claude Code does not expose raw thinking text, so the log only records how long it thought.</p>"
        )
        body.append(self.render(events, self.prompts(run)))
        self.page(
            self.run_url(run),
            f"{self.name(slug)} Run {run_num} · {self.title} evaluation record",
            f"Complete execution trace for {self.name(slug)} run {run_num} in {self.title.lower()}: "
            "every turn's input, every tool call and return value, and every file written.",
            "".join(body),
            [("Runs", self.base + "#runs")],
        )

    def run_lead(self, run: str, card: dict) -> str:
        return f"Wrote {e(self.story_title(run))}. {e(card['logline'])}"

    def run_duels(self, run: str) -> str:
        """Row on a run page listing the blind comparisons this run entered."""
        slug, n = run.rsplit(".", 1)
        return (
            ""
            if slug == "baseline"
            else (
                "<dt>Blind comparisons</dt><dd>"
                + " · ".join(
                    f'<a href="{self.duel_url(t, run)}">{TRACK[t]}: vs. control run {n.split("-")[1]}</a>'
                    for t in TRACK
                )
                + "</dd>"
            )
        )

    deliv_label = "the three deliverables"
    fingerprints = "compares them against the prompt hashes recorded during GPT calls"
    raw_files = "story cards, clusters, and every comparison verdict"
    show_quotes = True
    length_rule = 'The judge prompt explicitly states "longer is not better".'

    def outputs(self, run: str, d: Path) -> str:
        role = {}
        for part, files in self.deliv.get(run, {}).items():
            for f in files:
                role.setdefault(f, []).append(self.sp.parts[part])
        rows = []
        for p in sorted((d / "output").rglob("*")):
            if not p.is_file():
                continue
            rel = str(p.relative_to(d / "output"))
            tag = "".join(f'<span class="badge feat">{e(x)}</span>' for x in role.get(rel, []))
            if p.suffix.lower() in judge.TEXT:
                text = p.read_text(encoding="utf-8", errors="replace")
                rows.append(
                    f'<details class="ev"><summary><code>{e(rel)}</code> {tag} <small>{len(text):,} chars</small>'
                    f"</summary><div>{doc(text)}</div></details>"
                )
            else:
                rows.append(
                    f'<p class="ev"><code>{e(rel)}</code> {tag} <small>non-text file, '
                    f'<a href="{self.raw}{e(run.rsplit(".", 1)[0])}/{run.rsplit(".", 1)[1]}/output/{e(rel)}">'
                    "view on GitHub</a></small></p>"
                )
        return (
            f'<h2>Files written</h2><p class="sub">Tagged files were identified as {self.deliv_label} '
            f'and packed into the blinded evaluation packets (<a href="{self.raw}deliverables.toml">deliverables.toml</a>).</p>'
            f"{''.join(rows)}"
        )

    def render(self, events: list[dict], prompts: list[str] = ()) -> str:
        """Render a JSONL event log as a timeline. stream-json logs omit user prompts,
        so we backfill them per turn from prompts; interactive session logs already include user messages."""
        results = {}
        for ev in events:
            if ev["type"] == "user" and isinstance(ev["message"]["content"], list):
                for b in ev["message"]["content"]:
                    if b.get("type") == "tool_result":
                        results[b["tool_use_id"]] = b
        out, turn = [], 0

        def start_turn(text: str) -> None:
            nonlocal turn
            turn += 1
            out.append(f'<h3 id="turn-{turn}">Turn {turn}</h3><div class="prompt"><b>Input:</b>{doc(text)}</div>')

        for ev in events:
            kind = ev["type"]
            sub = " sub" if ev.get("parent_tool_use_id") else ""
            who = '<span class="badge">Subagent</span> ' if sub else ""
            if kind == "system" and ev.get("subtype") == "init":
                start_turn(prompts[turn] if turn < len(prompts) else "(input not recorded)")
            elif kind == "system" and ev.get("subtype") in ("task_started", "task_notification"):
                verb = "started" if ev["subtype"] == "task_started" else "finished"
                out.append(
                    f'<p class="ev think">Background subagent "{e(ev.get("description") or ev.get("summary") or "")}" {verb}</p>'
                )
            elif kind == "attachment":
                out.append(
                    "<details class=\"ev\"><summary>Sandbox notice injected into context by Claude Code</summary>"
                    f'<div>{doc(ev["attachment"].get("content", ""))}</div></details>'
                )
            elif kind == "user":
                c = ev["message"]["content"]
                texts = [c] if isinstance(c, str) else [b["text"] for b in c if b.get("type") == "text"]
                if not texts:
                    continue
                if ev.get("isMeta") or ev.get("isSynthetic"):
                    out.append(
                        f'<details class="ev{sub}"><summary>Context injected automatically by Claude Code (usually skill instructions)'
                        f"<small> {sum(map(len, texts)):,} chars</small></summary><div>{doc(chr(10).join(texts))}</div></details>"
                    )
                else:
                    start_turn("\n".join(texts))
            elif kind == "assistant":
                for b in ev["message"]["content"]:
                    t = b.get("type")
                    if t == "thinking":
                        ms = ev.get("thinking_duration_ms")
                        out.append(
                            f'<p class="ev think{sub}">{who}Thought{f" for {ms / 1000:.0f}s" if ms and ms >= 1000 else ""}</p>'
                        )
                    elif t == "text" and b["text"].strip():
                        out.append(f'<div class="ev say{sub}">{who}<b>Agent:</b>{doc(b["text"])}</div>')
                    elif t == "tool_use":
                        out.append(self.tool(b, results.get(b["id"]), sub, who))
            elif kind == "result":
                bits = []
                if ev.get("duration_ms"):
                    bits.append(f"duration {ev['duration_ms'] / 60000:.1f} min")
                if ev.get("total_cost_usd"):
                    bits.append(f"{money(ev['total_cost_usd'])} at API rates")
                out.append(f'<p class="ev end">End of turn{": " + ", ".join(bits) if bits else ""}</p>')
        return "".join(out)

    def tool(self, b: dict, res: dict | None, sub: str, who: str) -> str:
        inp = b.get("input", {})
        name = b["name"]
        brief = {
            "Bash": inp.get("description") or inp.get("command", ""),
            "Read": inp.get("file_path", ""),
            "Write": inp.get("file_path", ""),
            "Edit": inp.get("file_path", ""),
            "Skill": inp.get("skill", ""),
            "Agent": inp.get("description", ""),
            "Glob": inp.get("pattern", ""),
            "Grep": inp.get("pattern", ""),
            "TodoWrite": f"Update to-do list ({len(inp.get('todos', []))} items)",
        }.get(name, json.dumps(inp, ensure_ascii=False))
        brief = re.sub(r"/scratch/[\w.-]+/ws/[\w.-]+/[\w.-]+/run-\d+/?", "./", str(brief)).splitlines()[0] if brief else ""
        text = block_text(res.get("content")) if res else "(no return value recorded)"
        bad = bool(res) and bool(BLOCKED.search(text))
        flag = (
            '<span class="badge bad">Blocked</span> '
            if bad
            else '<span class="badge">Error</span> '
            if res and res.get("is_error")
            else ""
        )
        if name == "Bash":
            shown = inp.get("command", "")
        elif name in ("Write",):
            shown = f"{inp.get('file_path')}\n\n{inp.get('content', '')}"
        elif name == "Edit":
            shown = (
                f"{inp.get('file_path')}\n\n--- Original ---\n{inp.get('old_string', '')}"
                f"\n\n--- Replacement ---\n{inp.get('new_string', '')}"
            )
        elif name == "Agent":
            shown = inp.get("prompt", "")
        else:
            shown = json.dumps(inp, ensure_ascii=False, indent=1)
        return (
            f'<details class="ev tool{sub}" id="t-{e(b["id"])}"><summary>{who}{flag}<b>{e(name)}</b> '
            f'{e(brief[:140])}</summary><div><p class="sub">Input</p>{doc(shown, "code")}'
            f'<p class="sub">Output</p>{doc(text, "code")}</div></details>'
        )

    # -- Pilot and sandbox-check logs --

    def log_pages(self) -> None:
        for p in sorted((self.r.dir / "logs").glob("[pc]*/*.jsonl")):
            events = [json.loads(l) for l in p.open(encoding="utf-8")]
            title = self.log_title(p.stem)
            ts = [ev["timestamp"] for ev in events if ev.get("timestamp")]
            when = f"{utc(ts[0]).strftime('%Y-%m-%d %H:%M')}–{hm(ts[-1])} (UTC)" if ts else ""
            models = sorted({ev["message"].get("model") for ev in events if ev["type"] == "assistant"} - {None})
            body = (
                f'<h1>{e(title)}</h1><p class="lead">{when}, model {e(", ".join(models))}. '
                f'See the <a href="{self.base}timeline/">process log</a> for why this was run and what we found. '
                "Outputs from this session were not judged.</p>"
                f'<p class="sub"><a href="{self.raw}logs/{p.parent.name}/{p.name}">Raw log</a> '
                "(session log saved by Claude Code, scrubbed with the same rules as official runs)</p>"
                + self.render(events)
            )
            self.page(
                f"{self.base}logs/{p.stem.lower()}/",
                f"{title} · {self.title} evaluation record",
                f"Full log of {title} run prior to {self.title.lower()} official evaluation.",
                body,
                [("Process log", self.base + "timeline/")],
            )

    def log_title(self, stem: str) -> str:
        kind, rest = stem.split("-", 1)
        num, _, who = rest.partition(".")
        return f"{LOG_NAMES[kind]} {num}" + (f" · {self.name(who)}" if who else "")

    # -- Blind comparisons --

    def duel_pages(self) -> None:
        r = self.r
        rec = {j: r.verdicts(j) for j in r.duels}
        outs = {j: r.outcomes(j) for j in r.duels}
        disputed = r.disputed()
        rows = {t: [] for t in TRACK}
        for (t, run) in sorted(
            rec["opus"],
            key=lambda k: (self.repos.index(k[1].rsplit(".", 1)[0].replace("__", "/")), k[1]),
        ):
            self.duel_page(
                t,
                run,
                {j: rec[j].get((t, run), []) for j in rec},
                {j: outs[j].get((t, run)) for j in outs},
                (t, run) in disputed,
            )
            cells = "".join(
                f"<td>{WTL.get(outs[j].get((t, run)), '—')}"
                f"<br><small>{' / '.join(WTL[v] for _, v in rec[j].get((t, run), []))}</small></td>"
                for j in rec
            )
            flag = '<span class="badge bad">Disputed</span>' if (t, run) in disputed else ""
            rows[t].append(
                f'<tr><td><a href="{self.duel_url(t, run)}">{r.code_of[run]} vs. '
                f'{r.code_of["baseline." + run.rsplit(".", 1)[1]]}</a></td>'
                f"<td>{self.run_link(run)}</td>{cells}<td>{flag}</td></tr>"
            )
        a = r.agreement()
        body = [
            f"<h1>Blind comparisons: {len(rec['opus'])} pairs, both A/B orders each</h1>",
            '<p class="lead">Each skill\'s run n is compared against the control\'s run n; scripts and characters &amp; '
            "outline are judged separately. Every pair is judged twice with A and B swapped. Judges only see blinded drafts "
            "and 3-digit IDs.</p>"
            f'<p>Primary judge: {e(JUDGE_MODEL["opus"])}; second-opinion judge: {e(JUDGE_MODEL["gpt"])}, '
            "re-judging with the exact same prompt and output schema."
            + (
                f" The two judges agreed on {a['same']}/{a['calls']} individual calls and {a['pairs_same']}/{a['pairs']} "
                f'final pair outcomes; the {len(disputed)} disagreements are marked "Disputed", while primary results follow Opus.'
                if a
                else ""
            )
            + "</p>"
            '<p class="sub">Each cell shows the final outcome for the skill (Win, Tie, or Loss), with the two individual A/B verdicts underneath.</p>',
        ]
        for t in TRACK:
            head = "".join(f"<th>{JUDGE_NAME[j]}</th>" for j in rec)
            body.append(
                f'<h2 id="{t}">{TRACK[t]}</h2><table class="tbl"><thead><tr><th>IDs</th><th>Entrant run</th>'
                f'{head}<th></th></tr></thead><tbody>{"".join(rows[t])}</tbody></table>'
            )
        self.page(
            f"{self.base}duels/",
            f"Blind comparisons · {self.title} evaluation record",
            f"All blind comparisons from {self.title.lower()}: every skill compared against the control on scripts and "
            "characters & outline, in both A/B orders, by both judges.",
            "".join(body),
            [("Blind comparisons", self.base + "duels/")],
        )

    def duel_page(
        self,
        track: str,
        run: str,
        pairs: dict[str, list],
        final: dict[str, str | None],
        disputed: bool,
    ) -> None:
        r = self.r
        x = r.code_of[run]
        base_run = "baseline." + run.rsplit(".", 1)[1]
        y = r.code_of[base_run]
        sides = "".join(
            f'<article class="side" data-code="{c}"><h3>Draft {c} <small>{len(r.packet(c, track)):,} chars</small></h3>'
            f'{doc(r.packet(c, track), "doc scroll")}</article>'
            for c in (x, y)
        )
        body = [
            f"<h1>{TRACK[track]} blind comparison: Draft {x} vs. {y}</h1>",
            f'<p class="lead">The judges compared these two {TRACK_PARTS[track]}. Below is the exact text shown to the judges, '
            "with random IDs and sources hidden; sources are revealed at the bottom of the page.</p>",
            f'<section class="duel" data-round="{e(self.premise)}" data-track="{track}" data-a="{x}" data-b="{y}">'
            f'<div class="pair">{sides}</div></section>',
            "<h2>Verdicts</h2>",
        ]
        for a, b in ((x, y), (y, x)):
            calls = {j: next((d for d, _ in pairs[j] if d["a"] == a), None) for j in pairs}
            body.append(f"<h3>A = {a}, B = {b}</h3>")
            dims = list(judge.track_dims(track))
            head = "".join(f"<th>{JUDGE_NAME[j]}</th>" for j in calls)

            def mark(v: str | None) -> str:
                return {"A": f"A ({a})", "B": f"B ({b})", "tie": "Tie"}.get(v, "—")

            trs = "".join(
                f"<tr><th>{e(dm)}</th>"
                + "".join(f"<td>{mark(c and c['dims'].get(dm))}</td>" for c in calls.values())
                + "</tr>"
                for dm in dims
            )
            trs += (
                "<tr><th>Overall</th>"
                + "".join(f"<td><b>{mark(c and c['winner'])}</b></td>" for c in calls.values())
                + "</tr>"
            )
            body.append(f'<table class="tbl"><thead><tr><th>Dimension</th>{head}</tr></thead><tbody>{trs}</tbody></table>')
            for j, c in calls.items():
                if c:
                    body.append(f"<p><b>{JUDGE_NAME[j]} rationale:</b> {e(c['reason'])}</p>")
            body.append(self.prompt_box(track, a, b))
        verdict = " · ".join(
            f"{JUDGE_NAME[j]}: {self.name(run.rsplit('.', 1)[0])} — {WTL.get(o, '—')}"
            for j, o in final.items()
        )
        body.append(
            f'<h2>Outcome</h2><p>{e(verdict)}{" <span class=\"badge bad\">Disputed</span>" if disputed else ""}</p>'
            '<p class="sub">Counts as a win only when both A/B orders pick the skill, a loss when both pick the control, and a tie otherwise.</p>'
        )
        body.append(
            '<details class="ev reveal"><summary><b>Reveal sources</b></summary><div><ul>'
            f"<li>Draft {x}: {self.run_link(run)}</li><li>Draft {y}: {self.run_link(base_run)}</li></ul></div></details>"
        )
        self.page(
            self.duel_url(track, run),
            f"{TRACK[track]} blind comparison {x} vs. {y} · {self.title} evaluation record",
            f"A {TRACK[track].lower()} blind comparison from {self.title.lower()}: both blinded drafts, full prompts sent "
            "to the judges, both A/B orders, and verdicts from both judges.",
            "".join(body),
            [("Blind comparisons", self.base + "duels/")],
            wide=True,
        )

    def prompt_box(self, track: str, a: str, b: str) -> str:
        prompt = self.r.prompt(track, a, b)
        sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        check = ""
        for j, calls in self.raw_calls.items():
            raw = calls.get(f"duel.{track}.{a}.{b}")
            if raw:
                ok = raw["prompt_sha256"] == sha
                check += (
                    f"{JUDGE_SHORT[j]} recorded prompt hash {'matches' if ok else 'does not match'}; "
                    f'<a href="{self.raw}judge-raw/{j}/duel.{track}.{a}.{b}.json">raw {JUDGE_SHORT[j]} response</a>. '
                )
        schema = json.dumps(judge.duel_schema(track, self.sp), ensure_ascii=False, indent=1)
        return (
            f'<details class="ev"><summary>Full prompt sent to the judge <small>sha256 {sha[:12]}…</small></summary><div>'
            f'<p class="sub">System prompt: {e(self.sp.duel_system)}</p>{doc(prompt)}'
            f'<p class="sub">Required output format (JSON Schema)</p>{doc(schema, "code")}'
            f'<p class="sub">Reconstructed from the blinded drafts by duel_prompt() in judge.py (sha256 {sha}). {check}'
            + (
                "Both judges ran the exact same code."
                if self.raw_calls["opus"]
                else "Both judges ran the exact same code; Opus only saved parsed verdicts in this round, not raw responses."
            )
            + "</p></div></details>"
        )

    # -- Story cards and clustering --

    def stories(self) -> None:
        r = self.r
        cards = {c["code"]: c for c in r.cards}
        body = [
            "<h1>Story cards &amp; story types</h1>",
            f'<p class="lead">One factual story card is extracted from each blinded draft without scoring quality; '
            f'then all {len(cards)} cards are clustered by whether two drafts are essentially the same story with different names '
            "and details, showing how similar runs are within the same skill versus across skills.</p>",
        ]
        body.append(
            '<h2 id="method">How cards are extracted and grouped</h2>'
            f'<p>Card extraction ({e(JUDGE_MODEL["opus"])}): system prompt "Extract information faithfully as written.", '
            "followed by the prompt below and the full character bios, episode outline, and scripts.</p>"
            + doc(judge.CARD.replace("{text}", "<full text of the three deliverables>"))
            + '<p>Clustering: system prompt "'
            + e(judge.CLUSTER_SYSTEM)
            + '", followed by the prompt below with one line per drama: ID, title, genre, logline, protagonist, and core hook.</p>'
            + doc(judge.CLUSTER.replace("{n}", str(len(cards))).replace("{lines}", "<one line per drama>"))
            + '<p class="sub">For the GPT second opinion, lines were sorted by ID and shuffled with a fixed seed (20261018) '
            "so anyone can reproduce the exact prompt; the original Opus clustering did not fix or save row order, "
            "so its prompt content is exact while line order is not.</p>"
        )
        for j, groups in r.groups.items():
            s = r.same_type(j)
            body.append(
                f'<h2 id="groups-{j}">{len(groups)} story types identified by {JUDGE_NAME[j]}</h2>'
                f"<p>Pairs of runs from the same entrant landing in the same type: {s['within']}/{s['within_n']} "
                f"({pct(s['within'], s['within_n'])}); across different entrants: {s['between']}/{s['between_n']} "
                f"({pct(s['between'], s['between_n'])}).</p>"
            )
            items = []
            for g in sorted(groups, key=lambda g: -len(g["codes"])):
                members = ", ".join(
                    f'<a href="#card-{c}">{c}</a> ({self.run_link(r.key[c], self.name(r.key[c].rsplit(".", 1)[0]))})'
                    for c in g["codes"]
                )
                items.append(
                    f'<li><b>{e(g["name"])}</b> ({len(g["codes"])} {"drama" if len(g["codes"]) == 1 else "dramas"}): '
                    f'{e(g["pattern"])}<br><small>{members}</small></li>'
                )
            body.append(f'<ul class="groups">{"".join(items)}</ul>')
        agree = r.cluster_agreement()
        if agree is not None:
            body.append(
                f"<p>Agreement between the two judges' groupings: Adjusted Rand Index {agree:.2f} "
                "(1 is identical, 0 is random). Granularity naturally varies between judges, so the main check is "
                "whether both find that runs within the same skill cluster together more often.</p>"
            )
        n, who = r.name_count("Xiaoman")
        pw = r.paywalls()
        body.append(
            '<h2 id="defaults">Model defaults that appear regardless of skill</h2><ul>'
            f'<li>Story cards with a character named "Xiaoman": {n}, across {who} of {len(self.repos)} entrants.</li>'
            + "".join(
                f'<li>Story cards with a character named "{x}": {r.name_count(x)[0]}.</li>'
                for x in ("Guodong", "Gu Chengze")
            )
            + "<li>First paywall episode: "
            + ", ".join(f"Ep. {k}: {v}" for k, v in sorted(pw.items(), key=lambda kv: str(kv[0])))
            + ".</li></ul>"
        )
        body.append(f'<h2 id="cards">{len(cards)} story cards</h2>')
        fields = [
            ("genre", "Genre"),
            ("logline", "Logline"),
            ("era_place", "Era & setting"),
            ("hook_device", "Core hook"),
            ("protagonist", "Protagonist"),
            ("opening", "Episode 1 opening"),
            ("first_paywall_episode", "First paywall episode"),
            ("ending", "Ending"),
        ]
        for code in sorted(cards, key=lambda c: r.key[c]):
            c = cards[code]
            dl = "".join(f"<dt>{lab}</dt><dd>{e(str(c[k]))}</dd>" for k, lab in fields)
            dl += f"<dt>Character names</dt><dd>{e(', '.join(c['names']))}</dd>"
            body.append(
                f'<details class="ev" id="card-{code}"><summary><b>{code}</b> "{e(c["title"])}" '
                f'<small>{self.name(r.key[code].rsplit(".", 1)[0])} · Run {r.key[code].rsplit("-", 1)[1]}</small></summary>'
                f'<div><dl class="facts">{dl}</dl><p class="sub">{self.run_link(r.key[code], "This run")} · '
                + " · ".join(
                    f'<a href="{self.raw}blind/{code}.{p}.md">Blinded · {self.sp.parts[p]}</a>'
                    for p in self.sp.parts
                )
                + "</p></div></details>"
            )
        body.append(
            f'<p class="sub">Raw data: <a href="{self.raw}cards.jsonl">cards.jsonl</a> · '
            + " · ".join(
                f'<a href="{self.raw}{f}">{f}</a>'
                for f in ("clusters.json", "clusters-gpt.json")
                if (r.dir / f).exists()
            )
            + "</p>"
        )
        self.page(
            f"{self.base}stories/",
            f"Story cards & story types · {self.title} evaluation record",
            f"Story cards and story-type clustering for all {len(cards)} drafts in {self.title.lower()}: "
            "how similar runs are within the same skill versus across different skills.",
            "".join(body),
            [("Story cards", self.base + "stories/")],
        )

    # -- Judge health checks --

    def checks(self) -> None:
        r = self.r
        body = [
            "<h1>Judge health checks</h1>",
            '<p class="lead">AI judges have biases too: favoring whichever draft appears first, preferring longer text, '
            "or hallucinating quotes. This page checks every measurable bias directly from the raw verdict records.</p>",
        ]
        rows = []
        for j in r.duels:
            for t in self.tracks:
                c, p, ln = r.consistency(j, t), r.position(j, t), r.length(j, t)
                dec = p["A"] + p["B"]
                rows.append(
                    f"<tr><th>{JUDGE_NAME[j]} · {self.tracks[t]}</th><td>{c.get('same', 0)}/{c['pairs']}"
                    f"<br><small>Full flips: {c.get('flip', 0)}</small></td>"
                    f"<td>A {p['A']} · B {p['B']} · Tie {p['tie']}<br><small>Picked A {ci(p['A'], dec)}</small></td>"
                    f"<td>{ln['longer']}/{ln['decided']}<br><small>{ci(ln['longer'], ln['decided'])}</small></td></tr>"
                )
        body.append(
            '<h2 id="bias">Order consistency, position, and length</h2>'
            "<ul><li><b>Order consistency</b>: how many pairs kept the same winner when A and B were swapped. "
            'A "full flip" means the judge picked opposite winners in the two orders — showing uncertainty, which counts as a tie.</li>'
            "<li><b>Position</b>: how often the judge picked A vs. B. Since every pair is judged in both orders, "
            "an unbiased judge should pick A close to half the time.</li>"
            f"<li><b>Length</b>: among decisive calls, how often the longer draft won. {self.length_rule}</li></ul>"
            '<table class="tbl"><thead><tr><th></th><th>Order consistency</th><th>Position</th><th>Longer won</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>' + self.length_note()
        )
        if self.show_quotes:
            body.append(self.quotes_html())
        a = r.agreement()
        if a:
            dims = "".join(f"<li>{e(k)}: {v[0]}/{v[1]} ({pct(*v)})</li>" for k, v in a["dims"].items())
            disp = "".join(f'<li><a href="{url}">{e(label)}</a></li>' for url, label in self.disputed_items())
            body.append(
                '<h2 id="agreement">Inter-judge agreement</h2>'
                "<p>Opus and GPT judged the exact same set of prompts.</p><ul>"
                f"<li>Overall agreement per call ({a['calls']} calls): {a['same']}/{a['calls']} ({pct(a['same'], a['calls'])}), "
                f"Cohen's kappa {a['kappa']:.2f} (chance-corrected; 1 is perfect agreement, 0 is chance).</li>"
                f"<li>Final pair outcome agreement (Win/Tie/Loss): {a['pairs_same']}/{a['pairs']}, "
                f"kappa {a['pairs_kappa']:.2f}.</li>"
                + (f"<li>Per-dimension agreement per call:<ul>{dims}</ul></li>" if dims else "")
                + "</ul>"
                f"<h3>{len(r.disputed())} disputed pairs</h3><ul>{disp}</ul>"
            )
        body.append('<h2 id="limits">What these checks cannot catch</h2><ul>' + "".join(f"<li>{x}</li>" for x in self.limits()) + "</ul>")
        body.append(self.blocked())
        self.page(
            f"{self.base}checks/",
            f"Judge health checks · {self.title} evaluation record",
            f"Judge diagnostics for {self.title.lower()}: order consistency, position bias, length bias, "
            "quote verification, inter-judge agreement, and disputed pairs.",
            "".join(body),
            [("Judge health checks", self.base + "checks/")],
        )

    def quotes_html(self) -> str:
        """Quote verification section of the judge health checks page."""
        qrows, misses = [], []
        for j in self.r.duels:
            q = self.r.quotes(j)
            qrows.append(f"<li>{JUDGE_NAME[j]}: {q['found']}/{q['total']} quotes verified ({pct(q['found'], q['total'])})</li>")
            for d, text in q["misses"][:40]:
                misses.append(
                    f'<li><small>{JUDGE_NAME[j]} · <a href="{self.duel_link(d)}">'
                    f'{self.tracks[d["track"]]} {d["a"]} vs. {d["b"]}</a></small> "{e(text[:80])}"</li>'
                )
        return (
            '<h2 id="quotes">Quote verification</h2>'
            '<p>The prompt instructs judges to cite exact text in their rationale. Every quoted passage is checked against '
            "both drafts (ignoring whitespace, splitting around ellipses, and skipping fragments shorter than 4 characters):</p>"
            f'<ul>{"".join(qrows)}</ul>'
            '<p class="sub">Most misses happen when a judge condenses two sentences, changes punctuation, or quotes its own '
            "paraphrase; some may be genuine misquotes. The first 40 misses are listed below with links to the drafts.</p>"
            f'<details class="ev"><summary>Unmatched quotes</summary><div><ul>{"".join(misses)}</ul></div></details>'
        )

    def duel_link(self, d: dict) -> str:
        """Blind comparison page URL for a single verdict record."""
        return self.duel_url(d["track"], d["a_run"] if not d["a_run"].startswith("baseline.") else d["b_run"])

    def disputed_items(self) -> list[tuple[str, str]]:
        return [
            (self.duel_url(t, run), f'{TRACK[t]}: {self.name(run.rsplit(".", 1)[0])} Run {run.rsplit("-", 1)[1]}')
            for t, run in sorted(self.r.disputed())
        ]

    def length_note(self) -> str:
        return (
            '<p class="sub">On scripts, judges more often favored shorter drafts, matching the prompt instruction '
            '"judge against 1–2 minutes per episode; running long is a flaw"; on characters &amp; outlines, longer drafts '
            "won more often. Neither figure proves who is right, only that length correlates with outcomes — keep it in mind when reading results.</p>"
        )

    def limits(self) -> list[str]:
        return [
            "The primary judge is the same model that wrote the drafts (claude-opus-5-5). It may prefer its own writing style; "
            "the control was also written by the same model, so this bias affects skills and control similarly, but it cannot be ruled out. "
            "GPT re-judging checks whether switching models changes the conclusions.",
            f"Each skill only ran {self.r.runs_per} times, leaving wide confidence intervals that show direction rather than fine ranking.",
            'No human screenwriters did blind judging. Both judges are AI models judging what "AI considers good".',
            "Skills were only compared against the control, never directly against each other, so we do not rank them.",
        ]

    def blocked(self) -> str:
        items = []
        for run in self.meta:
            uses = {}
            for ev in self.events(run):
                if ev["type"] == "assistant":
                    for b in ev["message"]["content"]:
                        if b.get("type") == "tool_use":
                            uses[b["id"]] = b
                elif ev["type"] == "user" and isinstance(ev["message"]["content"], list):
                    for b in ev["message"]["content"]:
                        if b.get("type") == "tool_result" and BLOCKED.search(block_text(b["content"])):
                            u = uses.get(b["tool_use_id"], {})
                            target = u.get("input", {}).get("file_path") or u.get("input", {}).get("command", "")
                            items.append(
                                f'<li>{self.run_link(run)}: <a href="{self.run_url(run)}#t-{e(b["tool_use_id"])}">'
                                f'{e(u.get("name", ""))}</a> <code>{e(target.splitlines()[0][:90])}</code></li>'
                            )
        return (
            '<h2 id="blocked">Blocked tool calls during runs</h2>'
            f"<p>{len(items)} calls were blocked; none attempted network access or reading another entrant's workspace. "
            "Most occurred when an agent tried to read a spilled long-output file saved by Claude Code inside the home directory, "
            "which both permission rules and the sandbox forbid. This is a side effect of the sandbox rules; no exceptions were "
            "granted, so every entrant faced identical conditions.</p>"
            f"<ul>{''.join(items)}</ul>"
        )

    # -- Process log --

    def timeline_page(self) -> None:
        items = []
        for ev in self.timeline:
            t = utc(ev["time"])
            links = []
            for ref in ev.get("evidence", []):
                kind, _, target = ref.partition(":")
                if kind == "log":
                    links.append(f'<a href="{self.base}logs/{target.lower()}/">{e(self.log_title(target))}</a>')
                elif kind == "file":
                    links.append(f'<a href="{self.repo_url}/blob/main/{e(target)}">{e(target.rsplit("/", 1)[-1])}</a>')
                elif kind == "page":
                    links.append(f'<a href="{self.base}{e(target)}">{e(ev.get("page_label", "Related page"))}</a>')
            ev_html = f'<p class="sub">Evidence: {" · ".join(links)}</p>' if links else ""
            items.append(
                f'<li><time datetime="{ev["time"]}">{t.strftime("%m-%d %H:%M")}</time>'
                f'<div><b>{e(ev["title"])}</b><p>{e(ev["body"])}</p>{ev_html}</div></li>'
            )
        body = (
            "<h1>Process log</h1>"
            '<p class="lead">Pilots and sandbox checks run before the official runs, plus what changed along the way and why, '
            "in chronological order (UTC). Outputs from pilots and checks were not judged, but their logs are published in full.</p>"
            f'<ol class="timeline">{"".join(items)}</ol>'
        )
        self.page(
            f"{self.base}timeline/",
            f"Process log · {self.title} evaluation record",
            f"Process log for {self.title.lower()}: timestamps for pilots, sandbox checks, official runs, and judging, "
            "mid-round changes and reasons, with raw logs.",
            body,
            [("Process log", self.base + "timeline/")],
        )

    def build(self) -> None:
        self.overview()
        self.run_pages()
        self.log_pages()
        self.duel_pages()
        self.stories()
        self.checks()
        self.timeline_page()


def short_title(title: str) -> str:
    """Premises often list both a web-novel title and a short-drama title; keep only the first title in tables."""
    m = re.search(r'"([^"]+)"', title)
    return m.group(1) if m else re.split(r"[(;/|]", title, maxsplit=1)[0].strip()


class PairRecord(Record):
    """All-pairs round-robin evaluations (round two onward), ranked by points across all entrants including control.
    Page structure matches round one; only pairing- and deliverable-specific sections are overridden here."""

    deliv_label = "the premise deliverable"
    kind = "premise"
    topic = "Premise skills · One shared brief for web novels and short dramas"
    input_step = (
        "An open brief: pitch a premise for a new wish-fulfillment / revenge-fantasy story that can work both as a "
        "web novel and as a vertical short drama; no genre or length constraints"
    )
    deliv_step = (
        "Locate premise deliverable",
        "Each run may write several files; identify the logline and premise document, then verify by hand",
    )
    entry_note = "Repos with a dedicated premise/ideation skill use it as the entry point; others use their main entry skill."
    reply_note = (
        'In round one, the fixed reply said "pick option n on run n" so three runs would produce different stories. '
        "This round evaluates premise selection itself — choosing the strongest concept from its own candidates is part "
        "of what a premise skill should do, so the reply tells it to pick its own top recommendation."
    )
    checks_step = "Order consistency, position bias, length bias, quote verification, and inter-judge agreement"
    site_desc = "AI web-novel and short-drama premise skills"
    extras = "premise collisions, "

    def name(self, slug: str) -> str:
        """Entrants come from both short-drama and web-novel lists, so always show owner/repo to avoid name collisions."""
        return "Control (no skill)" if slug == "baseline" else slug.replace("__", "/")

    def name_cell(self, slug: str) -> str:
        """Link listed projects to their site pages and unlisted ones (from the web-novel list) to GitHub."""
        if slug == "baseline":
            return super().name_cell(slug)
        s = self.site.d.by_repo.get(slug.replace("__", "/").lower())
        href = self.repo_path(s) if s else f"https://github.com/{slug.replace('__', '/')}"
        return f'<a href="{href}">{e(self.name(slug))}</a>'

    fingerprints = "compares them against the prompt hashes recorded by both judges"

    def __init__(self, *args, **kw) -> None:
        super().__init__(*args, **kw)
        self.tracks = {t: " & ".join(self.sp.parts[p] for p in parts) for t, parts in self.sp.tracks.items()}
        self.said = runner.wording(self.premise)
        self.order = {repo.replace("/", "__"): i for i, repo in enumerate(self.repos)}

    # -- Links --

    def duel_url(self, track: str, x: str, y: str) -> str:
        """Blind comparison URL for a pair of runs, sorted by run ID to match stats.Round.pairs."""
        x, y = sorted((x, y))
        return f"{self.base}duels/{track}-{self.r.code_of[x]}-{self.r.code_of[y]}/"

    def duel_link(self, d: dict) -> str:
        return self.duel_url(d["track"], d["a_run"], d["b_run"])

    def opponents(self, run: str) -> list[str]:
        n = run.rsplit(".", 1)[1]
        return [o for o in (f"{repo.replace('/', '__')}.{n}" for repo in self.repos) if o != run]

    def winner(self, x: str, y: str, outcome: str | None) -> str:
        """Translate the first entrant's W/T/L outcome into a readable winner label."""
        if outcome is None:
            return "—"
        if outcome == "T":
            return "Tie"
        return f"{self.name((x if outcome == 'W' else y).rsplit('.', 1)[0])} wins"

    def run_lead(self, run: str, card: dict) -> str:
        return f"Chose the premise {e(self.story_title(run))}. {e(card['logline'])}"

    def story_title(self, run: str) -> str:
        card = next(c for c in self.r.cards if c["code"] == self.r.code_of[run])
        return "(untitled)" if card["title"].strip().lower() in ("", "none", "n/a") else f'"{short_title(card["title"])}"'

    def run_duels(self, run: str) -> str:
        links = " · ".join(
            f'<a href="{self.duel_url(t, run, o)}">{e(self.name(o.rsplit(".", 1)[0]))}</a>'
            for t in self.tracks
            for o in self.opponents(run)
        )
        return (
            f"<dt>Blind comparisons</dt><dd>One matchup against each of the other {len(self.repos) - 1} entrants' "
            f"run {run.rsplit('-', 1)[1]}: {links}</dd>"
        )

    # -- Overview --

    def overview(self) -> None:
        r = self.r
        n_runs = len(self.meta)
        n_skills = len(self.repos) - 1
        cost = sum(self.run_cost(k) for k in self.meta)
        prem = (ROOT / "evals" / "premises" / f"{self.premise}.md").read_text(encoding="utf-8")
        groups = {j: len(g) for j, g in r.groups.items()}
        n_calls = {j: len(d) for j, d in r.duels.items()}
        steps = [
            ("#input", "Brief", self.input_step),
            (
                "#runs",
                f"{n_runs} runs",
                f"{n_skills} skills plus 1 no-skill control, {r.runs_per} runs each, "
                f"same model, same opening prompt and fixed reply; {money(cost)} total at API rates",
            ),
            ("#runs", *self.deliv_step),
            (
                f"{self.tree}blind",
                f"{len(list((r.dir / 'blind').glob('*.md')))} blinded files",
                "Random 3-digit IDs, scrubbing skill, repo, and author names",
            ),
            *(
                [
                    (
                        f"{self.base}stories/",
                        f"{len(r.cards)} story cards, clustering & collisions",
                        "Extract one story card per premise, then group stories that are essentially the same plot under different names: "
                        + ", ".join(f"{JUDGE_SHORT[j]} found {g} groups" for j, g in groups.items()),
                    )
                ]
                if r.cards
                else []
            ),
            (
                f"{self.base}duels/",
                f"{len(r.pairs('opus'))} blind comparisons",
                f"All {len(self.repos)} entrants (including control) compared round-robin, run n vs. run n, in both A/B orders: "
                + ", ".join(f"{JUDGE_NAME[j]} {c} calls" for j, c in n_calls.items()),
            ),
            (
                "#results",
                "Standings",
                "1 point for winning both A/B orders, 0 for losing both, and 0.5 points for a tie",
            ),
            (f"{self.base}checks/", "Judge health checks", self.checks_step),
            (
                f"{self.base}timeline/",
                "Process log",
                "Security review, sandbox checks, and pilots in chronological order, with raw logs",
            ),
        ]
        flow = "".join(
            f'<li><a href="{h}"><b>{i}. {e(t)}</b><span>{e(s)}</span></a></li>'
            for i, (h, t, s) in enumerate(steps, 1)
        )
        anchor = self.base.strip("/").rsplit("/", 1)[-1]
        body = [
            f"<h1>{e(self.title)} evaluation record: {e(self.topic)}</h1>",
            f'<p class="lead">This page lays out the entire {e(self.title.lower())} process: everything given to the agent, '
            "every step of each run, what the judges saw, and how they decided. Every step opens into its raw inputs "
            "and outputs. All figures on this page are recomputed from raw repository data when the site builds.</p>",
            f'<p class="sub">See the <a href="/evals/#{e(anchor)}">Tests page</a> for conclusions and per-skill notes. '
            "This page only holds the process and raw evidence.</p>",
            f'<ol class="flow">{flow}</ol>',
        ]

        body.append(
            '<h2 id="input">Everything given to the agent</h2>'
            "<p>Each run starts in a fresh empty directory containing only this brief (premise.md) and the installed skill.</p>"
            f"<h3>Original brief (premise.md)</h3>{doc(prem)}"
            "<h3>Opening prompt</h3><ul>"
            f'<li>Control: <code>{e(self.said["task"])}</code></li>'
            f'<li>With an entry skill: <code>/{e("<entry-skill>")} {e(self.said["task"])}</code> — entry skills are listed in '
            f'<a href="{self.raw}contestants.toml">contestants.toml</a>. {e(self.entry_note)}</li>'
            f'<li>Toolkit-style repos without a single entry skill: <code>{e(self.said["toolkit"])}</code></li></ul>'
            "<h3>Fixed reply for every subsequent turn</h3>"
            f'{doc(self.said["reply"])}'
            f"<p>{e(self.reply_note)}</p>"
            "<h3>Stopping rule</h3>"
            "<p>After a turn finishes, if the agent is not asking a question, made no file edits during that turn, "
            "and the workspace already contains deliverables, the run stops; three consecutive turns with no file edits "
            f"also stop the run; maximum {runner.MAX_TURNS} turns. See "
            f'<a href="{self.repo_url}/blob/main/evals/run.py">evals/run.py</a>.</p>'
        )
        body.append(self.env_html())
        body.append(self.runs_html())

        total_matches = (len(self.repos) - 1) * r.runs_per
        body.append(
            '<h2 id="results">Standings: all-pairs round robin</h2>'
            f"<p>Every entrant faces each of the other {len(self.repos) - 1} entrants {r.runs_per} times (run n vs. run n), "
            f"for {total_matches} matchups total. In each matchup, winning both A/B orders earns 1 point, losing both earns 0, "
            "and anything else is a tie worth 0.5 points. Rankings follow primary judge Opus, with GPT as a second opinion; "
            f'pairs where the two judges disagree are marked "Disputed" in the <a href="{self.base}duels/">blind comparisons list</a>.</p>'
        )
        body.append(self.standings_table())
        body.append(self.matrix())
        body.append(self.verify_html())
        self.page(
            self.base,
            f"{self.title} evaluation record: all runs and round-robin judging for {n_skills} {self.kind} skills",
            f"Full record of {self.title.lower()} for {self.site_desc}: everything given to the agent, every step of "
            f"all {n_runs} runs, blinded drafts, every comparison prompt and verdict, standings, {self.extras}"
            "judge health checks, and the process log, computed directly from raw data.",
            "".join(body),
        )

    def standings_table(self) -> str:
        r = self.r
        t = next(iter(self.tracks))
        rows_by = {j: r.standings(j, t) for j in r.duels}
        rank_of = {}
        for j, rows in rows_by.items():
            last, place = None, 0
            for i, (s, _, pts) in enumerate(rows, 1):
                if pts != last:
                    place, last = i, pts
                rank_of[j, s] = place
        rec = {j: {s: (wtl_, pts) for s, wtl_, pts in rows} for j, rows in rows_by.items()}
        vs_base = r.head_to_head("opus", t)
        disputed = r.disputed()
        head = "".join(f"<th>{JUDGE_NAME[j]}<br><small>W-T-L · Pts · Rank</small></th>" for j in rows_by)
        trs = []
        for s, w, pts in rows_by["opus"]:
            cells = "".join(
                f"<td>{wtl(rec[j][s][0])} · {rec[j][s][1]:g} · {ordinal(rank_of[j, s])}</td>"
                for j in rows_by
            )
            n = sum(w)
            share = ci(w[0], n) if n else "—"
            base = "—" if s == "baseline" else wtl(vs_base.get((s, "baseline")))
            n_disp = sum(1 for _, x, y in disputed if s in (x.rsplit(".", 1)[0], y.rsplit(".", 1)[0]))
            trs.append(
                f"<tr><td>{rank_of['opus', s]}</td><th>{self.name_cell(s)}</th>{cells}"
                f"<td>{share}</td><td>{base}</td><td>{n_disp or ''}</td></tr>"
            )
        return (
            f'<table class="tbl"><thead><tr><th>Rank</th><th>Entrant</th>{head}<th>Win rate (Opus)</th>'
            f'<th>vs. Control (Opus)</th><th>Disputed</th></tr></thead><tbody>{"".join(trs)}</tbody></table>'
            '<p class="sub">Ordered by Opus points (ties share a rank). "Win rate" is outright wins divided by total matchups, '
            "with a 95% confidence interval in parentheses: heavily overlapping intervals mean small rank differences are not decisive.</p>"
        )

    def matrix(self) -> str:
        r = self.r
        t = next(iter(self.tracks))
        h2h = r.head_to_head("opus", t)
        order = [s for s, _, _ in r.standings("opus", t)]
        head = "".join(f"<th><small>{e(self.name(s))}</small></th>" for s in order)
        trs = []
        for s in order:
            cells = "".join("<td>—</td>" if s == o else f"<td>{wtl(h2h.get((s, o)))}</td>" for o in order)
            trs.append(f"<tr><th>{self.name_cell(s)}</th>{cells}</tr>")
        return (
            '<h3 id="matrix">Head-to-head matrix (Opus)</h3>'
            "<p>Each cell shows the row entrant's Wins-Ties-Losses against the column entrant across three runs. "
            f'Individual drafts and verdicts are in the <a href="{self.base}duels/">blind comparisons list</a>.</p>'
            f'<table class="tbl"><thead><tr><th></th>{head}</tr></thead>'
            f'<tbody>{"".join(trs)}</tbody></table>'
        )

    # -- Blind comparisons --

    def duel_pages(self) -> None:
        r = self.r
        pairs = {j: r.pairs(j) for j in r.duels}
        outs = {j: r.pair_outcomes(j) for j in r.duels}
        disputed = r.disputed()

        def sort_key(k):
            _, x, y = k
            return self.order[x.rsplit(".", 1)[0]], self.order[y.rsplit(".", 1)[0]], x

        rows = {t: [] for t in self.tracks}
        for k in sorted(pairs["opus"], key=sort_key):
            t, x, y = k
            self.pair_page(
                t,
                x,
                y,
                {j: pairs[j].get(k, []) for j in pairs},
                {j: outs[j].get(k) for j in outs},
                k in disputed,
            )
            cells = "".join(
                f"<td>{e(self.winner(x, y, outs[j].get(k)))}<br><small>"
                f"{' / '.join(WTL[v] for _, v in pairs[j].get(k, []))}</small></td>"
                for j in pairs
            )
            flag = '<span class="badge bad">Disputed</span>' if k in disputed else ""
            rows[t].append(
                f'<tr><td><a href="{self.duel_url(t, x, y)}">{r.code_of[x]} vs. {r.code_of[y]}</a></td>'
                f"<td>{self.run_link(x)}</td><td>{self.run_link(y)}</td>{cells}<td>{flag}</td></tr>"
            )
        a = r.agreement()
        n_pairs = len(pairs["opus"])
        body = [
            f"<h1>Blind comparisons: {n_pairs} pairs, both A/B orders each</h1>",
            f'<p class="lead">All {len(self.repos)} entrants (including control) are compared round-robin: entrant X\'s run n '
            "against entrant Y's run n, judged twice with A and B swapped. Judges only see blinded drafts and 3-digit IDs.</p>"
            f'<p>Primary judge: {e(JUDGE_MODEL["opus"])}; second-opinion judge: {e(JUDGE_MODEL["gpt"])}, '
            "re-judging with the exact same prompt and output schema."
            + (
                f" The two judges agreed on {a['same']}/{a['calls']} individual calls and {a['pairs_same']}/{a['pairs']} "
                f'final pair outcomes; the {len(disputed)} disagreements are marked "Disputed", while standings follow Opus.'
                if a
                else ""
            )
            + "</p>"
            '<p class="sub">Each cell shows the final outcome, with the two individual A/B verdicts underneath from the perspective of the first entrant (left column).</p>',
        ]
        for t in self.tracks:
            head = "".join(f"<th>{JUDGE_NAME[j]}</th>" for j in pairs)
            body.append(
                f'<h2 id="{t}">{self.tracks[t]}</h2><table class="tbl"><thead><tr><th>IDs</th><th>First entrant</th>'
                f'<th>Second entrant</th>{head}<th></th></tr></thead><tbody>{"".join(rows[t])}</tbody></table>'
            )
        self.page(
            f"{self.base}duels/",
            f"Blind comparisons · {self.title} evaluation record",
            f"All blind comparisons from {self.title.lower()}: every entrant compared round-robin on {self.kind}, "
            "in both A/B orders, by both judges.",
            "".join(body),
            [("Blind comparisons", self.base + "duels/")],
        )

    def pair_page(
        self,
        track: str,
        x: str,
        y: str,
        pairs: dict[str, list],
        final: dict[str, str | None],
        disputed: bool,
    ) -> None:
        r = self.r
        cx, cy = r.code_of[x], r.code_of[y]
        sides = "".join(
            f'<article class="side" data-code="{c}"><h3>Draft {c} <small>{len(r.packet(c, track)):,} chars</small></h3>'
            f'{doc(r.packet(c, track), "doc scroll")}</article>'
            for c in (cx, cy)
        )
        body = [
            f"<h1>{self.tracks[track]} blind comparison: Draft {cx} vs. {cy}</h1>",
            f'<p class="lead">The judges compared these two {self.tracks[track].lower()} drafts. Below is the exact text '
            "shown to the judges, with random IDs and sources hidden; sources are revealed at the bottom of the page.</p>",
            f'<section class="duel" data-round="{e(self.premise)}" data-track="{track}" data-a="{cx}" data-b="{cy}">'
            f'<div class="pair">{sides}</div></section>',
            "<h2>Verdicts</h2>",
        ]
        for a, b in ((cx, cy), (cy, cx)):
            calls = {j: next((d for d, _ in pairs[j] if d["a"] == a), None) for j in pairs}
            body.append(f"<h3>A = {a}, B = {b}</h3>")
            dims = list(judge.track_dims(track, self.sp))
            head = "".join(f"<th>{JUDGE_NAME[j]}</th>" for j in calls)

            def mark(v: str | None) -> str:
                return {"A": f"A ({a})", "B": f"B ({b})", "tie": "Tie"}.get(v, "—")

            trs = "".join(
                f"<tr><th>{e(dm)}</th>"
                + "".join(f"<td>{mark(c and c['dims'].get(dm))}</td>" for c in calls.values())
                + "</tr>"
                for dm in dims
            )
            trs += (
                "<tr><th>Overall</th>"
                + "".join(f"<td><b>{mark(c and c['winner'])}</b></td>" for c in calls.values())
                + "</tr>"
            )
            body.append(f'<table class="tbl"><thead><tr><th>Dimension</th>{head}</tr></thead><tbody>{trs}</tbody></table>')
            for j, c in calls.items():
                if c:
                    body.append(f"<p><b>{JUDGE_NAME[j]} rationale:</b> {e(c['reason'])}</p>")
            body.append(self.prompt_box(track, a, b))
        verdict = " · ".join(f"{JUDGE_NAME[j]}: {self.winner(x, y, o)}" for j, o in final.items())
        body.append(
            f'<h2>Outcome</h2><p>{e(verdict)}{" <span class=\"badge bad\">Disputed</span>" if disputed else ""}</p>'
            '<p class="sub">Counts as a win only when both A/B orders pick the same draft; otherwise a tie.</p>'
        )
        body.append(
            '<details class="ev reveal"><summary><b>Reveal sources</b></summary><div><ul>'
            f"<li>Draft {cx}: {self.run_link(x)}</li><li>Draft {cy}: {self.run_link(y)}</li></ul></div></details>"
        )
        self.page(
            self.duel_url(track, x, y),
            f"{self.tracks[track]} blind comparison {cx} vs. {cy} · {self.title} evaluation record",
            f"A {self.tracks[track].lower()} blind comparison from {self.title.lower()}: both blinded drafts, full prompts "
            "sent to the judges, both A/B orders, and verdicts from both judges.",
            "".join(body),
            [("Blind comparisons", self.base + "duels/")],
            wide=True,
        )

    # -- Story cards, clustering, and premise collisions --

    def stories(self) -> None:
        r = self.r
        cards = {c["code"]: c for c in r.cards}
        body = [
            "<h1>Story cards, story types &amp; premise collisions</h1>",
            f'<p class="lead">One factual story card is extracted from each premise without scoring quality; then all {len(cards)} '
            "cards are clustered by whether two pitches are essentially the same story with different names and details. "
            "Sharing a cluster with another entrant counts as a premise collision.</p>",
        ]
        part_names = ", ".join(self.sp.parts.values())
        body.append(
            '<h2 id="method">How cards are extracted and grouped</h2>'
            f'<p>Card extraction ({e(JUDGE_MODEL["opus"])}): system prompt "Extract information faithfully as written.", '
            f"followed by the prompt below and the full text of {e(part_names)}.</p>"
            + doc(self.sp.card.replace("{text}", f"<full text of {part_names}>"))
            + '<p>Clustering: system prompt "'
            + e(self.sp.cluster_system)
            + '", followed by the prompt below with one line per premise: ID, title, genre, logline, protagonist, and core hook.</p>'
            + doc(self.sp.cluster.replace("{n}", str(len(cards))).replace("{lines}", "<one line per premise>"))
            + f'<p class="sub">Lines are sorted by ID and shuffled with a fixed seed ({self.sp.seed}), so both judges saw '
            "the exact same order and anyone can reproduce the identical prompt.</p>"
        )
        for j, groups in r.groups.items():
            s = r.same_type(j)
            body.append(
                f'<h2 id="groups-{j}">{len(groups)} story types identified by {JUDGE_NAME[j]}</h2>'
                f"<p>Pairs of runs from the same entrant landing in the same type: {s['within']}/{s['within_n']} "
                f"({pct(s['within'], s['within_n'])}); across different entrants: {s['between']}/{s['between_n']} "
                f"({pct(s['between'], s['between_n'])}).</p>"
            )
            items = []
            for g in sorted(groups, key=lambda g: -len(g["codes"])):
                members = ", ".join(
                    f'<a href="#card-{c}">{c}</a> ({self.run_link(r.key[c], self.name(r.key[c].rsplit(".", 1)[0]))})'
                    for c in g["codes"]
                )
                items.append(
                    f'<li><b>{e(g["name"])}</b> ({len(g["codes"])} {"pitch" if len(g["codes"]) == 1 else "pitches"}): '
                    f'{e(g["pattern"])}<br><small>{members}</small></li>'
                )
            body.append(f'<ul class="groups">{"".join(items)}</ul>')
        if r.groups:
            heads = "".join(f"<th>{JUDGE_NAME[j]}</th>" for j in r.groups)
            col = {j: r.collisions(j) for j in r.groups}
            trs = "".join(
                f"<tr><th>{self.name_cell(s)}</th>"
                + "".join(
                    f"<td>{col[j].get(s, {}).get('shared', 0)}/{col[j].get(s, {}).get('runs', 0)}"
                    f"<br><small>with control: {col[j].get(s, {}).get('with_baseline', 0)}</small></td>"
                    for j in r.groups
                )
                + "</tr>"
                for s in [repo.replace("/", "__") for repo in self.repos]
            )
            body.append(
                '<h2 id="collisions">Premise collisions</h2>'
                "<p>How many of each entrant's runs landed in the same story type as another entrant. "
                '"With control" counts collisions with the no-skill baseline: frequent collisions mean the skill did not '
                "pull the model out of its default story ruts.</p>"
                f'<table class="tbl"><thead><tr><th>Entrant</th>{heads}</tr></thead><tbody>{trs}</tbody></table>'
            )
        agree = r.cluster_agreement()
        if agree is not None:
            body.append(
                f"<p>Agreement between the two judges' groupings: Adjusted Rand Index {agree:.2f} "
                "(1 is identical, 0 is random).</p>"
            )
        top = ", ".join(f"{k}: {v}" for k, v in r.surnames().most_common(4))
        rows = []
        for n in ("Yan", "Zhou Yan", "He"):
            k, who = r.name_count(n)
            base = any(n in x for c in r.cards if r.key[c["code"]].startswith("baseline.") for x in c["names"])
            rows.append(f'"{n}": {k} drafts across {who} entrants' + (" (including control)" if base else ""))
        body.append(
            '<h2 id="defaults">Model defaults</h2>'
            f"<p>Most common protagonist surnames (first token of the protagonist field): {top} across {len(cards)} drafts. "
            f"Recurring character name tokens: {'; '.join(rows)}. Because these names scatter across many entrants, "
            "they reflect the underlying model's own habits rather than any single skill. Distinctive character names still require human editing.</p>"
            f'<p>The same pattern shows up in motifs: {r.mentions("ledger")[0]} of {len(cards)} story cards mention '
            f'"ledger" (settling accounts, auditing ledgers, account books), across {r.mentions("ledger")[1]} entrants (including control).</p>'
        )
        body.append(f'<h2 id="cards">{len(cards)} story cards</h2>')
        fields = [
            ("genre", "Genre"),
            ("logline", "Logline"),
            ("era_place", "Era & setting"),
            ("hook_device", "Core hook"),
            ("protagonist", "Protagonist"),
            ("antagonist", "Antagonist"),
            ("audience", "Target audience"),
            ("length", "Planned length"),
        ]
        for code in sorted(cards, key=lambda c: r.key[c]):
            c = cards[code]
            dl = "".join(f"<dt>{lab}</dt><dd>{e(str(c[k]))}</dd>" for k, lab in fields)
            dl += f"<dt>Character names</dt><dd>{e(', '.join(c['names']))}</dd>"
            body.append(
                f'<details class="ev" id="card-{code}"><summary><b>{code}</b> {e(self.story_title(r.key[code]))} '
                f'<small>{self.name(r.key[code].rsplit(".", 1)[0])} · Run {r.key[code].rsplit("-", 1)[1]}</small></summary>'
                f'<div><dl class="facts">{dl}</dl><p class="sub">{self.run_link(r.key[code], "This run")} · '
                + " · ".join(
                    f'<a href="{self.raw}blind/{code}.{p}.md">Blinded · {self.sp.parts[p]}</a>'
                    for p in self.sp.parts
                )
                + "</p></div></details>"
            )
        body.append(
            f'<p class="sub">Raw data: <a href="{self.raw}cards.jsonl">cards.jsonl</a> · '
            + " · ".join(
                f'<a href="{self.raw}{f}">{f}</a>'
                for f in ("clusters.json", "clusters-gpt.json")
                if (r.dir / f).exists()
            )
            + "</p>"
        )
        self.page(
            f"{self.base}stories/",
            f"Story cards, story types & premise collisions · {self.title} evaluation record",
            f"Story cards, story-type clusters, and premise collision counts for all {len(cards)} premises in {self.title.lower()}.",
            "".join(body),
            [("Story cards", self.base + "stories/")],
        )

    # -- Judge health check overrides for round-robin rounds --

    def disputed_items(self) -> list[tuple[str, str]]:
        return [
            (
                self.duel_url(t, x, y),
                f"{self.tracks[t]}: {self.name(x.rsplit('.', 1)[0])} vs. "
                f"{self.name(y.rsplit('.', 1)[0])}, Run {x.rsplit('-', 1)[1]}",
            )
            for t, x, y in sorted(self.r.disputed())
        ]

    def length_note(self) -> str:
        return (
            '<p class="sub">The prompt explicitly states that extra length, fancy formatting, market analyses, and '
            "checklists earn no extra credit. This number does not prove which side is right, only whether length "
            "correlates with verdicts — keep it in mind when reading results.</p>"
        )

    def limits(self) -> list[str]:
        return [
            "The primary judge is the same model that wrote the drafts (claude-opus-5-5). It may prefer its own writing style; "
            "the control was also written by the same model, so this bias affects all entrants similarly, but it cannot be ruled out. "
            "GPT re-judging checks whether switching models changes the conclusions.",
            f"Each pair of entrants only met {self.r.runs_per} times. Aggregating all {(len(self.repos) - 1) * self.r.runs_per} "
            "matchups per entrant into points is steadier than comparing only against the control, but overlapping intervals "
            "still mean close ranks are not decisive.",
            'No human screenwriters did blind judging. Both judges are AI models deciding what "AI thinks is worth writing and filming". '
            "Whether real readers and viewers actually buy in is something AI judges cannot replace.",
            "No internet access. Skills that rely on live web scraping for trend discovery were excluded, and tested skills "
            "had to judge the market solely from built-in knowledge.",
        ]


class SkeletonRecord(PairRecord):
    """Round three: all entrants write a whole-series outline from the same premise card, compared round-robin and
    ranked by points. Differences from round two: everyone writes the same story so no story cards or clustering;
    brief caps length at 3,000 characters and longer drafts are truncated before judging; judges give only an overall
    verdict with no per-dimension scores."""

    deliv_label = "the whole-series outline"
    kind = "series-outline"
    topic = "Whole-series outline skills · One shared premise card"
    input_step = (
        'One shared premise card ("The Coroner\'s Wedding"): write a whole-series outline for a 60-episode vertical '
        "short drama produced entirely by AI, outline only, within 3,000 characters"
    )
    deliv_step = (
        "Locate outline deliverable",
        "Each run delivered a single whole-series outline; the 10 drafts exceeding 3,000 characters were truncated at "
        "3,000 characters with a truncation notice appended",
    )
    entry_note = (
        "Repos with a dedicated series-outline / story-bible skill use it as the entry point; repos where that step is "
        "only reachable through the main entry use the main entry."
    )
    reply_note = (
        "The fixed reply matches round two — asking the skill to pick its own top recommendation — with one added clause "
        '("do not write episode outlines or scripts beyond the whole-series outline") reiterating the outline-only scope '
        "identically for every entrant."
    )
    checks_step = "Order consistency, position bias, length bias, and inter-judge agreement"
    site_desc = "AI short-drama whole-series outline skills"
    extras = ""
    show_quotes = False  # Quote-matching heuristics are being revised; omitted for this round
    length_rule = "The brief caps drafts at 3,000 characters and truncates longer ones before judging; measured by original length here."
    raw_files = (
        "per-outline character counts (lengths.json), every comparison verdict, and the no-truncation-notice control "
        "(duels-nonote.jsonl, duels-nonote-gpt.jsonl, judge-raw-nonote/)"
    )
    fingerprints = "compares them against the prompt hashes recorded by both judges (including the no-notice control)"

    @functools.cached_property
    def lengths(self) -> dict:
        return json.loads((self.r.dir / "lengths.json").read_text(encoding="utf-8"))

    def story_title(self, run: str) -> str:
        return f"{self.lengths[run]['skeleton']:,} chars"

    def run_lead(self, run: str, card: dict | None) -> str:
        n = self.lengths[run]["skeleton"]
        cut = " Exceeded the 3,000-character limit; judges only saw the first 3,000 characters." if n > 3000 else ""
        return f"Wrote a whole-series outline of {n:,} characters (excluding whitespace).{cut}"

    def stories(self) -> None:
        """Round three does not extract story cards."""

    def length_note(self) -> str:
        return (
            "<p class=\"sub\">Even after truncation, both judges still favored the over-length drafts, and re-judging "
            f'without the truncation notice produced the same pattern (see the "truncation notice check" in the '
            f'<a href="{self.raw}review.md">review notes</a>). Among pairs where neither draft exceeded 3,000 characters, '
            "the longer draft also won more often. These figures do not prove who is right, only that length correlates "
            "with verdicts — keep it in mind when reading results.</p>"
        )

    def limits(self) -> list[str]:
        return [
            "The primary judge is the same model that wrote the drafts (claude-opus-5-5). It may prefer its own writing style; "
            "the control was also written by the same model, so this bias affects all entrants similarly, but it cannot be ruled out. "
            "GPT re-judging checks whether switching models changes the conclusions.",
            f"Each pair of entrants only met {self.r.runs_per} times; overlapping confidence intervals mean close ranks are not decisive.",
            "Only one premise was tested. Rankings could shift with a different premise card or genre.",
            "No human screenwriters did blind judging. Both judges are AI models evaluating outlines on paper without actually scripting or filming them.",
        ]


def build(site, rounds: dict, repo_url: str, repo_path, display_name) -> None:
    for premise, info in rounds.items():
        run_dir = ROOT / "evals" / "runs" / premise
        if not (run_dir.exists() and (run_dir / "contestants.toml").exists() and (run_dir / "timeline.toml").exists()):
            continue
        title, slug = info[0], info[-1]
        sp = judge.spec(premise)
        cls = Record if sp.pairing != "all" else SkeletonRecord if getattr(sp, "bare", False) else PairRecord
        cls(site, premise, slug, title, repo_url, repo_path, display_name).build()
