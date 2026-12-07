# Benchmark Evaluations

The "human-verified" check in the catalog only confirms that project metadata is accurate. This directory holds the benchmark framework: handing the same prompt to different skills and placing their outputs side by side so readers can judge for themselves.

> **Note:** Archived Chinese evaluation run logs and raw outputs under `evals/runs/` are excluded in this pure-English repository edition. All evaluation scripts, premise briefs, rubrics, and verification tools remain intact here so you can reproduce runs or execute new English benchmarks.

## Evaluation Protocol

For each evaluation round:

1. **Identical, minimal input**: Briefs live under `premises/` and are shared by all competing skills. Each brief specifies only the goal and required deliverables, leaving genre, characters, and plot open unless the round specifically tests a fixed story concept card.
2. **Only the skill varies**: Every run uses the same agent (Claude Code), model, reasoning effort, and tool permissions, with exact versions recorded. The control group (`baseline`) runs in the exact same environment with no skill installed.
3. **Pinned skill versions**: Each repository's exact commit hash is recorded.
4. **Follow each skill's own workflow**: The opening turn invokes only the entry skill with no extra instructions. When a skill pauses to ask questions, the runner sends a single standardized reply, deferring all other choices to the skill's own recommendation. When a skill offers multiple genres or story pitches, Round 1 selects option *n* on run *n* so the three runs explore different stories; from Round 2 onward (where topic selection itself is being evaluated), the reply tells it to pick its top recommendation. Each round's exact wording is stored under `[prompts]` in `contestants.toml`.
5. **Bundled scripts may run safely**: Shell commands run inside Claude Code's OS sandbox with no network access, no read access outside the working directory, and no visibility into other contestants' outputs.
6. **Multiple runs, all kept**: Every contestant is run multiple times and all runs are preserved — never cherry-picking the best run.
7. **Anonymous blind judging**: Judges never see which skill produced a draft. In Round 1, each skill is compared head-to-head against the baseline; from Round 2 onward, all contestants (including baseline) compete in a full round-robin ranked by points. A second model independently re-judges every matchup, and pairs where the two judges disagree are flagged as "disputed".
8. **Judged for AI video production**: Judges assume the deliverable will be handed directly to AI video models to produce from scratch with no human actors or physical sets. VFX, supernatural powers, large-scale spectacle, crowd scenes, numerous locations, and large casts are neither penalized nor rewarded on their own — what matters is whether viewers will keep watching.
9. **Full process transparency**: Raw logs, anonymized packets, prompt SHA-256 fingerprints, pilot runs, sandbox checks, and mid-round adjustments are designed to be published so every statistic can be independently recomputed.

## Directory Layout

```
evals/
├── run.py                     # Runner: executes a skill headlessly in Claude Code inside an isolated directory
├── judge.py                   # Judge: builds blind packets, extracts story cards, runs pairwise blind duels, reveals keys
├── stats.py                   # Stats: win-tie-loss records, swap consistency, position & length bias, quote checks, inter-judge agreement
├── verify.py                  # Verifier: checks SHA-256 manifest, rebuilds judge prompts, recomputes all stats
├── clean_logs.py              # Log sanitizer: strips local paths, usernames, and internal CLI records before publication
├── premises/
│   ├── 001-open-brief.md      # Round 1 brief: open vertical short drama (bios, 60-ep outline, episodes 1-3 scripts)
│   ├── 002-topic.md           # Round 2 brief: story concept / pitch for web fiction and vertical short drama
│   └── 003-skeleton.md        # Round 3 brief: full-series skeleton from a fixed story concept card
└── runs/                      # (Excluded in this pure-English edition; created when running new evaluations)
    └── 001-<name>/
        ├── contestants.toml   # Roster, entry skills, runs per contestant, standardized prompts
        ├── run.md             # Environment, versions, prompts, pinned commits, constraints
        ├── <owner>__<repo>/run-<n>/  # Run n deliverables (output/), Q&A transcript (transcript.md), metadata (run.json)
        ├── deliverables.toml  # Which output files map to each deliverable part
        ├── cards.jsonl        # Extracted story cards for each run
        ├── clusters.json      # Story archetype clusters (clusters-gpt.json for second-model check)
        ├── duels.jsonl        # Pairwise blind duel verdicts (duels-gpt.jsonl for second-model check)
        ├── blind/             # Anonymized text packets shown to judges
        ├── judge-raw/         # Prompt SHA-256 fingerprints and raw responses for every judge call
        ├── logs/              # Sanitized logs: runs/ (official), pilots/, checks/ (sandbox self-checks)
        ├── timeline.toml      # Chronological log of pilots, checks, and mid-round adjustments
        ├── MANIFEST.sha256    # SHA-256 checksums for every file in the round
        ├── blind_key.json     # Mapping between anonymous 3-digit codes and runs
        └── review.md          # Written review summary
```

## Completed Rounds

The original Chinese-language benchmark artifacts (`evals/runs/`) are archived upstream and omitted from this English edition. Full records of the completed rounds are published online:

- **Round 1: Scriptwriting Skills — Open Brief** (2026-10-18): 10 scriptwriting skills plus 1 no-skill baseline given only the episode length and three deliverables, 3 runs each, blind-compared head-to-head against the baseline. Full process record: [Round 1 Benchmark Record](https://shortdramaskills.com/evals/round-1/)
- **Round 2: Story Concept / Topic Skills** (2026-10-20): 11 web-fiction and short-drama topic skills plus 1 no-skill baseline pitching a crowd-pleasing story adaptable to both web fiction and vertical short drama, with no genre or length constraints, 3 runs each, full round-robin blind comparison ranked by points. Full process record: [Round 2 Benchmark Record](https://shortdramaskills.com/evals/round-2/)
- **Round 3: Series Skeleton Skills** (`003-skeleton`): All contestants write a full-series skeleton (within 3,000 characters) from the same story concept card (*The Coroner's Wedding*), evaluated via full round-robin blind comparison.

## Reproducing a Run

```bash
python evals/run.py 001-open-brief zenstory-ai/drama-skills --run 1 --work /tmp/evals
```

Requires an authenticated `claude` CLI and `git`, plus an `evals/runs/<premise>/contestants.toml` roster for the round you want to run. The agent can only write inside its own working directory; shell commands run in the OS sandbox with no network access and no read access to the home directory or other workspaces; no MCP servers are connected.

## Evaluation Rubric

| Dimension | What It Measures |
|---|---|
| Hooks | Whether the opening and episode endings make viewers want to keep watching |
| Character | Whether motivations are clear and behavior stays consistent |
| Structure | Whether pacing, conflict escalation, and twists hold up |
| Dialogue | Whether lines sound like natural human speech with distinct character voices |
| AI-isms | How much formulaic phrasing, parallelism, and hollow adjective padding appears |
| Usability | How much editing is needed before production use; how smooth the workflow is |

In pairwise blind duels, Round 1 evaluates scripts on **Hooks**, **Dialogue**, **AI-isms**, and **Screen-Readiness**, and evaluates character bios + outlines on **Character**, **Originality**, **Structure**, and **Paywall Hooks**. Round 2 evaluates story concepts on five dimensions: **Logline Appeal**, **Originality**, **Conflict & Payoffs**, **Longevity**, and **Screen-Readiness**. **Screen-Readiness** measures whether emotion and dramatic payoffs land visibly on characters' faces and actions rather than relying on inner monologue or voiceover narration. Exact dimension definitions live in `DIMS` and `TOPIC_DIMS` in [judge.py](judge.py).

Reviews focus on concrete observations and textual examples. Round 1 reports head-to-head results without an overall leaderboard; Round 2 onward runs a full round-robin ranked by points, with the primary judge determining official rankings alongside the secondary judge's rankings for cross-checking.
