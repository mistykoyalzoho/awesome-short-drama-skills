# Contributing

## Inclusion Criteria

A project must meet all of the following criteria:

1. **Serves short-drama / manju production**: topic selection, novel adaptation, screenwriting, script review, storyboards, visual assets, video prompts, production/editing, or companion tools directly serving these stages (such as de-AI editing or general screenwriting craft).
2. **Installable in an AI agent**: standard `SKILL.md`, a Claude Code plugin, or a well-structured prompt workflow. Prompt-only repos are marked with 📝. Full applications are listed only under "Related open-source platforms" (threshold: 1,000★); if an app bundles standalone `SKILL.md` files usable inside an agent, those can be listed as a skill.
3. **Clear documentation**: the README explains what it does and how to install it.
4. **Actively maintained**: updated within the last 6 months, or stable enough not to require frequent updates.
5. **No real-person impersonation**: projects designed to generate likenesses or content targeting real individuals are not accepted.

Star count is not a barrier — niche projects with distinct, thoughtful methods are welcome. Forks and heavily overlapping derivatives are not listed; we list the original project.

## How to Submit

**Without touching code**: [open an issue](../../issues/new?template=submit-skill.yml) with the repository URL and why you recommend it.

**Via Pull Request**:

1. Append an entry under the matching group in `data/skills.toml` (see field reference below).
2. Run locally (requires Python 3.11+, standard library only):

   ```bash
   python3 scripts/refresh.py --only owner/repo   # fetch stars, license, and metadata
   python3 scripts/build.py                       # regenerate README.md
   ```

   You can also skip this step; maintainers will refresh and rebuild after merge.
3. Open a PR. To validate formatting beforehand, run `python3 scripts/build.py --validate`; maintainers run this before merging as well.

## Field Reference

```toml
[[skills]]
repo    = "owner/repo"             # required: GitHub repository
desc    = "One-line English desc"  # required: <= 260 chars, focus on concrete capabilities, avoid hype
group   = "writing"                # required: group key from data/taxonomy.toml [groups]
stages  = ["drafting", "prompt"]   # required: production stages covered, from [stages]
format  = "skill"                  # required: skill / prompts / app
lang    = "en"                     # required: zh / en / multi (primary language of the skill's own files)
agents  = ["claude-code"]          # optional: agents explicitly named by the repo, from [agents]
models  = ["seedance"]             # optional: image/video models explicitly supported, from [models]
install = "npx skills add ..."     # optional: defaults to `npx skills add owner/repo`
name    = "Display Name"           # optional: defaults to the repository name
tier    = "featured"               # optional: featured pick; defaults to listed
note    = "Caveat or extra info"   # optional: displayed below the description
skill_paths = ["skills/"]          # optional: for format = "app" only; list SKILL.md files only under these dirs
checked = 2026-10-13               # optional: manual verification date (unquoted TOML date)
```

Only fill in `agents` and `models` that are explicitly stated in the repository — do not guess. Stars, license, last-updated date, and skill count are fetched automatically by `scripts/refresh.py`.

The website project pages also use `data/overviews.toml`, which holds 2–4 sentences of editor notes per project (how to use it, concrete methods, and prerequisites — verified facts from the repo only).

Group labels and introductions live in `data/taxonomy.toml`, and README UI strings live in `scripts/build.py` (`UI`).

## Listing Badge

Once listed, you can add the badge to your project's README — see the [Badge section in README.md](README.md#badge).

## Excluded Projects

Repositories reviewed and excluded are recorded in `data/ignore.toml` with a reason so `scripts/discover.py` does not surface them again.

## Maintainer Workflow

| Script | Purpose |
|---|---|
| `scripts/refresh.py` | Refresh GitHub metadata and report renamed, missing, archived, or stale repositories |
| `scripts/build.py` | Generate `README.md`; `--check` verifies it is up to date, `--validate` validates `data/` only |
| `scripts/discover.py` | Search GitHub using keywords from `taxonomy.toml` and output a candidate list |
| `scripts/index_skills.py` | Fetch `SKILL.md` names and descriptions from each repo into `data/skill_index.json` |
| `scripts/text_changes.py` | Report added or changed third-party repo descriptions and `SKILL.md` summaries for manual review |
| `scripts/build_site.py` | Build the static website into `web/dist/`; `--serve` starts a local preview server |
| `functions/_middleware.js` | Cloudflare Pages access logger writing to Analytics Engine (`CRAWL_LOG`) and handling redirects/headers |

Metadata and the `SKILL.md` index can be refreshed weekly to regenerate `README.md` and open issues for new candidates or third-party text changes; the website rebuilds on Cloudflare Pages on each push.
