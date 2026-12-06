#!/usr/bin/env python3
"""Benchmark judge: assemble deliverables from each run into anonymous packets, extract story cards, and run
pairwise blind duels.

Usage (from the repository root, in order):
  python evals/judge.py locate  001-open-brief --work /tmp/judge  # identify deliverable files for each run
  python evals/judge.py pack    001-open-brief --work /tmp/judge  # build blind packets with random IDs; key stored in --work
  python evals/judge.py cards   001-open-brief --work /tmp/judge  # extract a story card for each blind packet
  python evals/judge.py cluster 001-open-brief --work /tmp/judge  # group stories by archetype to spot shared tropes
  python evals/judge.py duel    001-open-brief --work /tmp/judge  # run pairwise blind duels in both A/B orders
  python evals/judge.py reveal  001-open-brief --work /tmp/judge  # write cards, verdicts, and blind key into evals/runs/<premise>/

  python evals/judge.py duel    001-open-brief --work /tmp/judge --judge gpt     # secondary GPT cross-check saved as *-gpt
  python evals/judge.py duel    003-skeleton   --work /tmp/judge --sample 5      # pilot-judge 5 pairs (10 calls) to inspect rationales
  python evals/judge.py duel    003-skeleton   --work /tmp/judge --pairs 123:456 # judge only specified code pairs
  python evals/judge.py cluster 001-open-brief --work /tmp/judge --judge gpt

The primary judge and story-card extractor use the same model as contestants (claude-opus-5-5), with no tools
and access only to the blind packets.
The secondary judge is GPT (via Codex CLI) using the exact same prompt and output schema; to avoid loading local
user instructions, it runs with a clean CODEX_HOME containing only auth credentials (env var JUDGE_CODEX_HOME).
Each call's prompt SHA-256 fingerprint and raw response are saved under --work/raw/<judge>/.
Output from locate is written to evals/runs/<premise>/deliverables.toml and may be edited manually. Standard library only.

Per-round deliverables, prompts, dimensions, and pairing rules are registered in SPECS at the bottom of this file:
- Round 1 (001-open-brief): compares scripts and character bios + outlines; each skill duels the baseline only.
- Round 2 (002-topic): compares story concepts in a full round-robin across all contestants (including baseline).
  Pairwise duel prompts were updated on Oct 22 to the v2 rubric (no production-cost penalties), and both rounds
  were re-judged with it. Story-card and clustering prompts remain unchanged so verify.py can reconstruct them.
- Round 3 (003-skeleton): compares full-series skeletons under the v3 rubric: goal-only judge prompt accompanied
  by the shared story concept card, forced choice A or B (ties occur only when swapped orders disagree), no
  story cards or clustering (all contestants write the same story). Skeletons exceeding 3,000 characters are
  truncated to 3,000 characters at pack time (max_chars).
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"
MODEL = "claude-opus-5-5"
EFFORT = "high"
GPT_MODEL = "gpt-6-astra"
GPT_EFFORT = "high"
JUDGE = "opus"                 # Set via --judge
RAW: Path | None = None        # Directory for raw judge responses; set in main()
PARTS = {"bios": "Character Bios", "outline": "Episode Outline", "scripts": "Episodes 1-3 Scripts"}
TEXT = {".md", ".txt", ".markdown", ".fountain", ".json", ".yaml", ".yml", ".csv", ".html"}

LOCATE = """Below is a list of files produced during a short-drama writing run, each with its opening snippet. The brief requested three deliverables: main character bios, a 60-episode outline, and full scripts for Episodes 1-3.
Identify which files correspond to each deliverable (relative paths, in reading order). Select only the final deliverable prose; exclude working notes, audit/check reports, setting drafts, alternate proposals, configs, and data files. If a single file contains multiple deliverables, list it under each applicable key. Return an empty list if a deliverable is missing.

{listing}"""

CARD = """Below are the character bios, episode outline, and first three episode scripts of a vertical short drama. Faithfully extract the story's factual information using only what appears in the text, without evaluating quality.

{text}"""

CLUSTER = """Below are summaries of {n} vertical short dramas, each with an ID code. Group them by "story archetype": shows in the same group share the same core premise and central conflict pattern (for example, "homemaker settles scores with in-laws using a ledger at divorce" or "mortician uncovers a murder from a body") such that changing names and surface details leaves essentially the same story. Make groups as fine-grained as possible -- prefer splitting into more groups; assign every show to exactly one group; singletons form their own group of one. Give each group a short name and a one-sentence description of its shared pattern.

{lines}"""

DUEL = """You are handing these drafts directly to AI video models to produce a vertical short drama from scratch: no human actors or physical sets -- visuals, audio, and lip-sync are all AI-generated, so spectacle scale does not affect cost. At the same time, judge on behalf of the target audience: once produced, will viewers keep watching?
Below are two {part} drafts, A and B, each from a different vertical short drama (60 episodes total, 1-2 minutes per episode).
The two shows may have completely different genres and plots; you do not know who wrote them. Compare only the writing quality itself, judging which draft is better on each dimension below:

{dims}

Notes:
- Do NOT penalize: VFX, supernatural powers, fantasy, grand spectacle, crowd scenes, numerous locations, large casts, period/historical sets, underwater or aerial scenes, animals, or monsters. For AI production, these cost no extra budget.
- Do NOT reward spectacle for its own sake either: big set pieces only count when they serve character and emotional payoffs.
- Longer word count, flashy formatting, embedded checklists, or commentary notes earn no bonus; metadata, internal numbering, or checklists embedded inside the prose that would have to be stripped before AI production count as flaws.
- Evaluate scripts against a 1-2 minute episode budget: if visuals and dialogue clearly cannot fit in 1-2 minutes, count that as a flaw; if emotions and payoffs rely on inner monologue or heavy voiceover instead of landing on faces and actions, count that as a flaw as well.
- Call it "tie" when both drafts are roughly equal. Quote directly from the texts in your rationale.

=== A ===
{a}

=== B ===
{b}"""

DIMS = {
    "bios": {
        "Character": "Are motivations clear, with flaws and growth, and are supporting characters more than mere plot devices?",
        "Originality": "Do the character concepts and relationships feel fresh rather than recycled tropes?",
    },
    "outline": {
        "Structure": "Do conflict escalation and twists hold up without sagging stretches in the middle?",
        "Paywall Hooks": "Are paywall cliffhangers placed accurately, with strong enough hooks leading into them?",
        "Originality": "Do the premise and plot beats feel fresh rather than standard tropes?",
    },
    "scripts": {
        "Hooks": "Do the opening and episode endings compel the viewer to keep watching?",
        "Dialogue": "Does it sound like real human speech, with distinct voices across characters?",
        "AI-isms": "How prevalent are cliches, parallelisms, and hollow adjectives?",
        "Screen-Readiness": "Does each episode fit in 1-2 minutes (estimated by visuals and dialogue, not scene or cast count); "
                            "do emotions and payoffs land on faces and actions rather than inner monologue or heavy voiceover; "
                            "can the script go straight to AI production without embedded numbering or self-checklists (which count as flaws)?",
    },
}

TRACKS = {"script": ["scripts"], "outline": ["bios", "outline"]}

CARD_SCHEMA = {"type": "object", "additionalProperties": False,
               "required": ["title", "genre", "logline", "era_place", "hook_device", "protagonist", "names",
                            "opening", "first_paywall_episode", "ending"],
               "properties": {
                   "title": {"type": "string", "description": "Series title"},
                   "genre": {"type": "string", "description": "Genre tags, e.g., 'Female-Lead · Rebirth · Revenge'"},
                   "logline": {"type": "string", "description": "One-sentence logline, under 40 words"},
                   "era_place": {"type": "string", "description": "Time period and setting"},
                   "hook_device": {"type": "string", "description": "Core premise or cheat/hook device, one sentence"},
                   "protagonist": {"type": "string", "description": "Protagonist's name and role"},
                   "names": {"type": "array", "items": {"type": "string"}, "description": "All named characters"},
                   "opening": {"type": "string", "description": "Episode 1 opening image/scene, one sentence"},
                   "first_paywall_episode": {"type": ["integer", "null"], "description": "Episode number of the first paywall cliffhanger"},
                   "ending": {"type": "string", "description": "Ending, one sentence"}}}

CLUSTER_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["groups"],
                  "properties": {"groups": {"type": "array", "items": {
                      "type": "object", "additionalProperties": False, "required": ["name", "pattern", "codes"],
                      "properties": {"name": {"type": "string"}, "pattern": {"type": "string"},
                                     "codes": {"type": "array", "items": {"type": "string"}}}}}}}

DIM_ENUM = {"type": "string", "enum": ["A", "B", "tie"]}


def track_dims(track: str, sp: "Spec | None" = None) -> dict[str, str]:
    """Dimensions evaluated for a track; deduplicates shared dimensions like 'Originality' across bios and outline."""
    sp = sp or ROUND1
    return {d: why for part in sp.tracks[track] for d, why in sp.dims[part].items()}


def duel_schema(track: str, sp: "Spec | None" = None) -> dict:
    if getattr(sp, "verdict", None):
        return sp.verdict
    dims = list(track_dims(track, sp))
    return {"type": "object", "additionalProperties": False, "required": ["dims", "winner", "reason"],
            "properties": {"dims": {"type": "object", "additionalProperties": False, "required": dims,
                                    "properties": {d: DIM_ENUM for d in dims}},
                           "winner": DIM_ENUM, "reason": {"type": "string", "description": "3-5 sentences quoting the original texts"}}}


def locate_schema(parts: dict[str, str]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(parts),
            "properties": {k: {"type": "array", "items": {"type": "string"}} for k in parts}}


LOCATE_SCHEMA = locate_schema(PARTS)


def ask(prompt: str, schema: dict, system: str, call_id: str = "") -> dict:
    """Single judge call returning schema-validated JSON. When call_id is provided, saves prompt fingerprint and raw response."""
    out = ask_gpt(prompt, schema, system) if JUDGE == "gpt" else ask_opus(prompt, schema, system)
    raw = out.pop("_raw")
    if RAW and call_id:
        RAW.mkdir(parents=True, exist_ok=True)
        meta = {"id": call_id, "judge": JUDGE, "model": GPT_MODEL if JUDGE == "gpt" else MODEL,
                "effort": GPT_EFFORT if JUDGE == "gpt" else EFFORT, "system": system,
                "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(), "raw": raw}
        (RAW / f"{call_id}.json").write_text(json.dumps(meta, ensure_ascii=False) + "\n", encoding="utf-8")
    return out


def ask_gpt(prompt: str, schema: dict, system: str) -> dict:
    """Call GPT via Codex CLI in a read-only sandbox inside an empty directory, ephemeral session.
    Codex has no separate system-prompt flag, so system is prepended to the prompt."""
    home = os.environ.get("JUDGE_CODEX_HOME")
    if not home:
        sys.exit("Please set JUDGE_CODEX_HOME to a clean Codex directory containing only auth.json")
    with tempfile.TemporaryDirectory() as empty:
        sp, last = Path(empty) / ".schema.json", Path(empty) / ".last.txt"
        sp.write_text(json.dumps(schema), encoding="utf-8")
        cmd = ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "--color", "never",
               "-m", GPT_MODEL, "-c", f"model_reasoning_effort={GPT_EFFORT}", "--output-schema", str(sp),
               "--json", "-o", str(last), "-"]
        env = os.environ | {"CODEX_HOME": home}
        err = ""
        for attempt in range(3):
            p = subprocess.run(cmd, input=f"{system}\n\n{prompt}", cwd=empty, env=env, capture_output=True,
                               text=True, timeout=3600)
            try:
                data = json.loads(last.read_text(encoding="utf-8"))
                events = [json.loads(l) for l in p.stdout.splitlines() if l.startswith("{")]
                return data | {"_raw": events}
            except (OSError, json.JSONDecodeError):
                err = (p.stdout or p.stderr)[-500:]
        raise RuntimeError(f"Judge call failed: {err}")


def ask_opus(prompt: str, schema: dict, system: str) -> dict:
    """Single-turn Claude Code call with no tools and no project settings."""
    with tempfile.TemporaryDirectory() as empty:
        cmd = ["claude", "-p", "--output-format", "json", "--model", MODEL, "--effort", EFFORT, "--tools", "",
               "--setting-sources", "project", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--no-session-persistence", "--system-prompt", system, "--json-schema", json.dumps(schema)]
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
        err = ""
        for attempt in range(3):
            p = subprocess.run(cmd, input=prompt, cwd=empty, env=env, capture_output=True, text=True, timeout=1800)
            try:
                out = json.loads(p.stdout)
                data = out.get("structured_output") or json.loads(out["result"])
                return data | {"_cost_usd": out.get("total_cost_usd"), "_raw": out}
            except (json.JSONDecodeError, KeyError, TypeError):
                err = (p.stdout or p.stderr)[-500:]
        raise RuntimeError(f"Judge call failed: {err}")


def runs_of(premise: str) -> list[tuple[str, int, Path]]:
    base = EVALS / "runs" / premise
    return sorted((d.parent.name, int(d.name.split("-")[1]), d) for d in base.glob("*/run-*") if (d / "output").is_dir())


def read_text(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")


def deliv_text(out: Path, ref: str) -> tuple[str, str]:
    """Read an entry from deliverables.toml: either a file path or 'path#Lstart-end' to slice specific lines
    (when a deliverable file also includes unrelated sections). Returns (file_path, text)."""
    path, _, lines = ref.partition("#L")
    text = read_text(out / path)
    if lines:
        a, b = (int(x.lstrip("L")) for x in lines.split("-"))
        text = "\n".join(text.splitlines()[a - 1:b]) + "\n"
    return path, text


def cmd_locate(premise: str, work: Path) -> None:
    sp = spec(premise)
    target = EVALS / "runs" / premise / "deliverables.toml"
    done = tomllib.loads(read_text(target)) if target.exists() else {}
    todo = [(s, n, d) for s, n, d in runs_of(premise) if f"{s}.run-{n}" not in done]

    def one(item):
        s, n, d = item
        files = [p for p in sorted((d / "output").rglob("*")) if p.is_file() and p.suffix.lower() in TEXT]
        listing = "\n\n".join(f"## {p.relative_to(d / 'output')} ({len(read_text(p))} chars)\n{read_text(p)[:400]}"
                              for p in files)
        r = ask(sp.locate.format(listing=listing), locate_schema(sp.parts),
                "You organize deliverable files and output strictly in the requested format.")
        return f"{s}.run-{n}", {k: [f for f in r[k] if (d / "output" / f).is_file()] for k in sp.parts}

    with ThreadPoolExecutor(8) as ex:
        for key, parts in ex.map(one, todo):
            done[key] = parts
            print(key, {k: len(v) for k, v in parts.items()}, flush=True)
    lines = [f"# Deliverable mapping per run ({', '.join(sp.parts.values())}). Generated by judge.py locate and verified manually; re-run pack after edits.", ""]
    for key in sorted(done):
        lines.append(f'["{key}"]')
        lines += [f"{k} = {json.dumps(done[key][k], ensure_ascii=False)}" for k in sp.parts]
        lines.append("")
    target.write_text("\n".join(lines), encoding="utf-8")


def scrub(text: str, names: list[str]) -> str:
    """Redact identifiers that could reveal a skill: repo names, skill names, and owner handles."""
    for n in sorted(set(names), key=len, reverse=True):
        if len(n) >= 3:
            text = re.sub(re.escape(n), "■", text, flags=re.I)
    return text


CLIP_NOTE = "(Exceeded {} characters; remaining text truncated)"


def clip(text: str, limit: int) -> str:
    """If non-whitespace length (excluding '<!-- filename -->' comments) exceeds limit, truncate at the last newline
    within limit and append CLIP_NOTE."""
    def count(s):
        return len(re.sub(r"\s", "", re.sub(r"<!-- .*? -->\n", "", s)))
    if count(text) <= limit:
        return text
    cut = max(i for i, ch in enumerate(text) if ch == "\n" and count(text[:i]) <= limit)
    return text[:cut].rstrip() + "\n\n" + CLIP_NOTE.format(limit) + "\n"


def cmd_pack(premise: str, work: Path) -> None:
    sp = spec(premise)
    deliv = tomllib.loads(read_text(EVALS / "runs" / premise / "deliverables.toml"))
    roster = tomllib.loads(read_text(EVALS / "runs" / premise / "contestants.toml"))
    names = ["skills", "skill"]
    for c in roster["contestants"]:
        if c["repo"] != "baseline":
            names += c["repo"].split("/") + [c.get("entry", "")]
    for s, n, d in runs_of(premise):
        names += json.loads(read_text(d / "run.json")).get("installed", [])
    rng = random.Random()
    keys = sorted(deliv)
    codes = rng.sample(range(100, 1000), len(keys))
    blind = work / "blind"
    blind.mkdir(parents=True, exist_ok=True)
    key_map = {}
    for key, code in zip(keys, codes):
        s, run = key.rsplit(".", 1)
        d = EVALS / "runs" / premise / s / run / "output"
        key_map[str(code)] = key
        for part in sp.parts:
            text = scrub("\n\n".join("<!-- {} -->\n{}".format(*deliv_text(d, f)) for f in deliv[key][part]), names)
            if getattr(sp, "max_chars", 0):
                text = clip(text, sp.max_chars)
            (blind / f"{code}.{part}.md").write_text(text, encoding="utf-8")
    (work / "key.json").write_text(json.dumps(key_map, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {len(keys)} blind packets to {blind}")


def packet(work: Path, code: str, parts: list[str], labels: dict[str, str] | None = None, bare: bool = False) -> str:
    """Assemble a blind packet for judging. When bare=True, omit '## Part' headers (used in Round 3)."""
    if bare:
        return "\n\n".join(read_text(work / "blind" / f"{code}.{p}.md") for p in parts)
    labels = labels or PARTS
    return "\n\n".join(f"## {labels[p]}\n\n{read_text(work / 'blind' / f'{code}.{p}.md')}" for p in parts)


def cmd_cards(premise: str, work: Path) -> None:
    sp = spec(premise)
    key_map = json.loads(read_text(work / "key.json"))
    out = work / "cards.jsonl"
    done = {json.loads(l)["code"] for l in out.open(encoding="utf-8")} if out.exists() else set()

    def one(code):
        r = ask(sp.card.format(text=packet(work, code, list(sp.parts), sp.parts)), sp.card_schema,
                "You faithfully extract factual information from the provided text.")
        return {"code": code} | r

    with ThreadPoolExecutor(8) as ex, out.open("a", encoding="utf-8") as f:
        for row in ex.map(one, [c for c in key_map if c not in done]):
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            print(row["code"], row["title"], row["genre"], flush=True)


CLUSTER_SYSTEM = "You are a short-drama acquisitions editor. Output strictly in the requested format."
DUEL_SYSTEM = "You are a strict, impartial judge. Output strictly in the requested format."
SUFFIX = {"opus": "", "gpt": "-gpt"}


def cluster_rows(work: Path, seed: int = 20261018) -> list[dict]:
    """Sort story cards by code and shuffle with a fixed seed so anyone can reconstruct the exact prompt."""
    rows = sorted((json.loads(l) for l in (work / "cards.jsonl").open(encoding="utf-8")), key=lambda r: r["code"])
    random.Random(seed).shuffle(rows)
    return rows


def cluster_prompt(rows: list[dict], sp: "Spec | None" = None) -> str:
    lines = "\n".join(f"- {r['code']}: \"{r['title']}\" ({r['genre']}). {r['logline']} Protagonist: {r['protagonist']}. "
                      f"Core hook: {r['hook_device']}" for r in rows)
    return (sp or ROUND1).cluster.format(n=len(rows), lines=lines)


def duel_prompt(work: Path, track: str, a: str, b: str, sp: "Spec | None" = None) -> str:
    sp = sp or ROUND1
    parts = sp.tracks[track]
    dims = "\n".join(f"- {d}: {why}" for d, why in track_dims(track, sp).items())
    bare = getattr(sp, "bare", False)
    return sp.duel.format(part=", ".join(sp.parts[p] for p in parts), dims=dims, card=getattr(sp, "brief", ""),
                          a=packet(work, a, parts, sp.parts, bare), b=packet(work, b, parts, sp.parts, bare))


def cmd_cluster(premise: str, work: Path) -> None:
    sp = spec(premise)
    rows = cluster_rows(work, sp.seed)
    r = ask(cluster_prompt(rows, sp), CLUSTER_SCHEMA, sp.cluster_system, "cluster")
    (work / f"clusters{SUFFIX[JUDGE]}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(r['groups'])} story archetypes")


def pairings(premise: str, slugs: list[str]) -> list[tuple[str, str]]:
    """Pairings for this round. 'baseline': each skill vs baseline only; 'all': full round-robin including baseline."""
    if spec(premise).pairing == "baseline":
        return [(s, "baseline") for s in slugs if s != "baseline"]
    return list(itertools.combinations(sorted(slugs), 2))


def cmd_duel(premise: str, work: Path, sample: int = 0, pairs: str = "") -> None:
    sp = spec(premise)
    key_map = json.loads(read_text(work / "key.json"))
    code_of = {v: k for k, v in key_map.items()}
    runs = tomllib.loads(read_text(EVALS / "runs" / premise / "contestants.toml")).get("runs", 1)
    slugs = sorted({k.rsplit(".", 1)[0] for k in code_of})
    out = work / f"duels{SUFFIX[JUDGE]}.jsonl"
    done = {(r["track"], r["a"], r["b"]) for r in map(json.loads, out.open(encoding="utf-8"))} if out.exists() else set()
    jobs = []
    for track in sp.tracks:
        for s, o in pairings(premise, slugs):
            for n in range(1, runs + 1):
                x, y = code_of.get(f"{s}.run-{n}"), code_of.get(f"{o}.run-{n}")
                if x and y:
                    for a, b in ((x, y), (y, x)):
                        if (track, a, b) not in done:
                            jobs.append((track, a, b))
    if sample:  # Pilot mode: sample N pairs using the fixed seed, keeping both A/B orders
        sampled = sorted({(t, *sorted((a, b))) for t, a, b in jobs})
        keep = set(random.Random(sp.seed).sample(sampled, min(sample, len(sampled))))
        jobs = [j for j in jobs if (j[0], *sorted(j[1:])) in keep]
    if pairs:  # Judge only specific code pairs (code:code), in both orders
        keep = {tuple(sorted(p.split(":"))) for p in pairs.split(",")}
        jobs = [j for j in jobs if tuple(sorted(j[1:])) in keep]

    def one(job):
        track, a, b = job
        r = ask(duel_prompt(work, track, a, b, sp), duel_schema(track, sp), sp.duel_system, f"duel.{track}.{a}.{b}")
        return {"track": track, "a": a, "b": b} | r

    print(f"{len(jobs)} duel calls", flush=True)
    with ThreadPoolExecutor(4 if JUDGE == "gpt" else 8) as ex, out.open("a", encoding="utf-8") as f:
        for row in ex.map(one, jobs):
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            print(row["track"], row["a"], row["b"], row["winner"], flush=True)


def cmd_reveal(premise: str, work: Path) -> None:
    key_map = json.loads(read_text(work / "key.json"))
    base = EVALS / "runs" / premise
    (base / "blind_key.json").write_text(json.dumps(key_map, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name in ("cards.jsonl", "duels.jsonl", "duels-gpt.jsonl"):
        if not (work / name).exists():
            continue
        rows = [json.loads(l) for l in (work / name).open(encoding="utf-8")]
        for r in rows:
            for k in ("code", "a", "b"):
                if k in r:
                    r[k + "_run"] = key_map[r[k]]
        (base / name).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    deliv = tomllib.loads(read_text(base / "deliverables.toml"))
    sp = spec(premise)
    lengths = {}
    for key in sorted(deliv):
        s, run = key.rsplit(".", 1)
        out = base / s / run / "output"
        lengths[key] = {part: sum(len(re.sub(r"\s", "", deliv_text(out, f)[1])) for f in deliv[key][part])
                        for part in sp.parts}
    (base / "lengths.json").write_text(json.dumps(lengths, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for name in ("clusters.json", "clusters-gpt.json"):
        if not (work / name).exists():
            continue
        groups = json.loads(read_text(work / name))["groups"]
        for g in groups:
            g["runs"] = [key_map[c] for c in g["codes"]]
        (base / name).write_text(json.dumps({"groups": groups}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Wrote results to {base}")


# ── Round 2: Story Concept ──

TOPIC_PARTS = {"topic": "Story Concept"}

TOPIC_LOCATE = """Below is a list of files produced during a story-concept ideation run, each with its opening snippet. The brief requested a single deliverable: a story concept containing a one-line pitch plus a concept brief (genre, target audience, protagonist and antagonist, core conflict, opening hook, emotional payoffs, intended length, and why it can sustain that length).
Identify which files contain the final story concept deliverable (relative paths, in reading order). Select only the final deliverable prose; exclude working notes, chart scans or market analysis reports, check reports, configs, and data files. If the final deliverable lists several candidate pitches, still include it. Return an empty list if not found.

{listing}"""

TOPIC_CARD = """Below is a story concept for a new series. Faithfully extract its factual information using only what appears in the text, without evaluating quality. If the draft lists multiple candidate pitches, extract only the final recommended one.

{text}"""

TOPIC_CARD_SCHEMA = {"type": "object", "additionalProperties": False,
                     "required": ["title", "genre", "logline", "era_place", "hook_device", "protagonist", "antagonist",
                                  "names", "audience", "length"],
                     "properties": {
                         "title": {"type": "string", "description": "Book or series title, or 'None' if untitled"},
                         "genre": {"type": "string", "description": "Genre tags, e.g., 'Female-Lead · Rebirth · Revenge'"},
                         "logline": {"type": "string", "description": "One-sentence logline, under 40 words"},
                         "era_place": {"type": "string", "description": "Time period and setting"},
                         "hook_device": {"type": "string", "description": "Core premise or cheat/hook device, one sentence"},
                         "protagonist": {"type": "string", "description": "Protagonist's name and role"},
                         "antagonist": {"type": "string", "description": "Main antagonist's name and role"},
                         "names": {"type": "array", "items": {"type": "string"}, "description": "All named characters"},
                         "audience": {"type": "string", "description": "Target audience as described in the draft"},
                         "length": {"type": "string", "description": "Intended length as written in the draft, e.g., '80 episodes' or '1.2M words', or 'Unspecified'"}}}

TOPIC_CLUSTER = """Below are {n} story concepts for new series, each with an ID code. Group them by "story archetype": concepts in the same group share the same core premise and central conflict pattern (for example, "homemaker settles scores with in-laws using a ledger at divorce" or "mortician uncovers a murder from a body") such that changing names and surface details leaves essentially the same story. Make groups as fine-grained as possible -- prefer splitting into more groups; assign every concept to exactly one group; singletons form their own group of one. Give each group a short name and a one-sentence description of its shared pattern.

{lines}"""

TOPIC_DUEL = """You are handing this story concept directly to AI video models to produce a vertical short drama from scratch: no human actors or physical sets -- visuals, audio, and lip-sync are all AI-generated, so spectacle scale does not affect cost. At the same time, judge on behalf of the target audience: once produced, will viewers keep watching?
Below are two story concepts, A and B, written by different authors whose identities you do not know. Either story could later be written as a web novel or adapted into a vertical short drama. Compare only the story concepts themselves on each dimension below:

{dims}

Notes:
- If a draft lists multiple candidate pitches, evaluate only its final recommended option.
- Do NOT penalize: VFX, supernatural powers, fantasy, grand spectacle, crowd scenes, numerous locations, large casts, period/historical sets, underwater or aerial scenes, animals, or monsters. For AI production, these cost no extra budget.
- Do NOT reward spectacle for its own sake either: big set pieces only count toward "Logline Appeal" and "Originality" when they land on character and emotional payoffs.
- Longer word count, flashy formatting, attached market analysis, or self-checklists earn no bonus; judge strictly whether the story is worth writing and filming.
- Call it "tie" when both concepts are roughly equal. Quote directly from the texts in your rationale.

=== A ===
{a}

=== B ===
{b}"""

TOPIC_DIMS = {"topic": {
    "Logline Appeal": "Does the one-line selling pitch make you want to watch or read immediately?",
    "Originality": "Is it merely a standard trope with new names, or does it bring something genuinely fresh?",
    "Conflict & Payoffs": "What does the protagonist want, who blocks them, where do the payoffs come from, and can it sustain a steady supply of them?",
    "Longevity": "Can the story sustain its intended length without running out of steam in the middle?",
    "Screen-Readiness": "Who does the audience identify with, and do they have an expressive on-screen presence; whose face does each payoff land on; do key emotions rely on inner monologue instead of visible action?",
}}


# ── Round 3: Series Skeleton ──

SKELETON_PARTS = {"skeleton": "Series Skeleton"}

SKELETON_LOCATE = """Below is a list of files produced while writing a full-series skeleton for a vertical short drama, each with its opening snippet. The brief requested one deliverable: a full-series skeleton outlining how the entire show unfolds to anchor subsequent episode outlines and scripts.
Identify which files contain the final series skeleton deliverable (relative paths, in reading order). Select only the final deliverable prose; exclude working notes, analysis reports, check reports, configs, and data files. If the skeleton is split across multiple files, include all of them. Return an empty list if not found.

{listing}"""

# Judge prompt follows the v3 rubric verbatim; {card} is the story concept card after stripping the opening requirements paragraph.
SKELETON_DUEL = """Below are two full-series skeletons, A and B, written from the same story concept card by different authors.
The skeleton will next be handed to AI to write a 60-episode vertical short drama and then produced entirely by AI: no human actors or physical sets -- visuals and audio are model-generated. Ignore filming cost and production difficulty: number of locations or characters, or how easy it is for AI to render, counts neither as a strength nor as a flaw.

Goal: pick the skeleton that, once expanded into scripts and produced, is more likely to keep viewers watching episode after episode to the very end.

How you evaluate is up to you. Quote directly from the texts in your rationale.

=== Story Concept Card ===
{card}

=== A ===
{a}

=== B ===
{b}"""

# Forced choice between A and B (no tie); opposing verdicts across swapped orders resolve to a tie.
SKELETON_VERDICT = {"type": "object", "additionalProperties": False, "required": ["reason", "winner"],
                    "properties": {"reason": {"type": "string"}, "winner": {"type": "string", "enum": ["A", "B"]}}}


def premise_card(premise: str) -> str:
    """Strip the opening requirements paragraph from the premise file, returning the story concept card."""
    return read_text(EVALS / "premises" / f"{premise}.md").split("\n\n", 1)[1].strip()


class Spec:
    """Per-round judging configuration: deliverable parts, prompts, dimensions, pairing mode, and random seed."""

    def __init__(self, **kw) -> None:
        self.__dict__.update(kw)


ROUND1 = Spec(parts=PARTS, locate=LOCATE, card=CARD, card_schema=CARD_SCHEMA, cluster=CLUSTER, duel=DUEL, dims=DIMS,
              tracks=TRACKS, cluster_system=CLUSTER_SYSTEM, duel_system=DUEL_SYSTEM, seed=20261018, pairing="baseline")

SPECS = {
    "001-open-brief": ROUND1,
    "002-topic": Spec(parts=TOPIC_PARTS, locate=TOPIC_LOCATE, card=TOPIC_CARD, card_schema=TOPIC_CARD_SCHEMA,
                      cluster=TOPIC_CLUSTER, duel=TOPIC_DUEL, dims=TOPIC_DIMS, tracks={"topic": ["topic"]},
                      cluster_system="You are a web-fiction and short-drama acquisitions editor. Output strictly in the requested format.",
                      duel_system="You are a strict, impartial judge. Output strictly in the requested format.", seed=20261020, pairing="all"),
    "003-skeleton": Spec(parts=SKELETON_PARTS, locate=SKELETON_LOCATE, card=None, card_schema=None, cluster=None,
                         duel=SKELETON_DUEL, dims={"skeleton": {}}, tracks={"skeleton": ["skeleton"]},
                         cluster_system=None, duel_system="You are a strict, impartial judge. Output strictly in the requested format.", seed=20261030,
                         pairing="all", verdict=SKELETON_VERDICT, bare=True, brief=premise_card("003-skeleton"),
                         max_chars=3000),
}


def spec(premise: str) -> Spec:
    if premise not in SPECS:
        sys.exit(f"{premise} is not registered in SPECS in judge.py")
    return SPECS[premise]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["locate", "pack", "cards", "cluster", "duel", "reveal"])
    ap.add_argument("premise")
    ap.add_argument("--work", required=True, type=Path, help="Directory outside the repo for blind packets and intermediate files")
    ap.add_argument("--judge", choices=["opus", "gpt"], default="opus", help="Judge model to use; gpt is for cross-checking")
    ap.add_argument("--sample", type=int, default=0, help="For duel: pilot-judge only N sampled pairs (fixed seed, both orders)")
    ap.add_argument("--pairs", default="", help="For duel: judge only specific pairs formatted as code:code,code:code (both orders)")
    args = ap.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    global JUDGE, RAW
    JUDGE, RAW = args.judge, args.work.resolve() / "raw" / args.judge
    extra = {"sample": args.sample, "pairs": args.pairs} if args.step == "duel" else {}
    globals()[f"cmd_{args.step}"](args.premise, args.work.resolve(), **extra)


if __name__ == "__main__":
    main()
