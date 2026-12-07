"""Fetch SKILL.md frontmatter (name and description) from each listed repo into data/skill_index.json for website project pages.

Usage:
  python3 scripts/index_skills.py                  # all listed repos
  python3 scripts/index_skills.py --only a/b c/d   # update specific repos only
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

from lib import DATA, NotFound, gh_get, has_token, load_meta, load_valid

INDEX_PATH = DATA / "skill_index.json"
MAX_PER_REPO = 40   # Store details for at most this many skills per repo; count the rest
DESC_MAX = 300


def parse_frontmatter(text: str) -> dict[str, str]:
    """Parse name and description fields from YAML frontmatter, supporting quotes, > / | blocks, and indented continuations."""
    text = text.lstrip("\ufeff")
    m = re.match(r"^---\s*\n(.*?)\n---\s*(\n|$)", text, re.S)
    if not m:
        return {}
    out: dict[str, str] = {}
    lines = m.group(1).splitlines()
    i = 0
    while i < len(lines):
        km = re.match(r"^(name|description)\s*:\s*(.*)$", lines[i])
        i += 1
        if not km:
            continue
        key, value = km.group(1), km.group(2).strip()
        block = []
        while i < len(lines) and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
            block.append(lines[i].strip())
            i += 1
        if value in ("", ">", "|", ">-", "|-", ">+", "|+"):
            value = " ".join(b for b in block if b)
        elif block:
            value = " ".join([value, *(b for b in block if b)])
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = re.sub(r"\s+", " ", value).strip()
    return out


def skill_paths(full_name: str, branch: str, prefixes: list[str] | None = None) -> tuple[list[str], int]:
    """Return deduplicated SKILL.md paths (shortest path per folder name) and total count. Restrict to prefixes if provided."""
    try:
        tree = gh_get(f"repos/{full_name}/git/trees/{branch}?recursive=1")
    except NotFound:
        return [], 0
    by_name: dict[str, str] = {}
    for item in tree.get("tree", []):
        path = item["path"]
        if prefixes and not path.startswith(tuple(prefixes)):
            continue
        if item["type"] == "blob" and path.rsplit("/", 1)[-1].lower() == "skill.md":
            parent = path.rsplit("/", 1)[0] if "/" in path else ""
            name = parent.rsplit("/", 1)[-1]
            if name not in by_name or len(path) < len(by_name[name]):
                by_name[name] = path
    paths = sorted(by_name.values())
    return paths, len(paths)


def fetch_raw(full_name: str, branch: str, path: str) -> str | None:
    """Return file contents; empty string if 404, or None on persistent error so the caller keeps prior data."""
    url = f"https://raw.githubusercontent.com/{full_name}/{branch}/{urllib.parse.quote(path)}"
    req = urllib.request.Request(url, headers={"User-Agent": "awesome-short-drama-skills"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read(64_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return ""
        except OSError:
            pass
    return None


def index_repo(repo: str, meta: dict, old: dict, prefixes: list[str] | None = None) -> dict:
    full_name = meta.get("full_name", repo)
    old_skills = {k["path"]: k for k in old.get("skills", [])}
    info = gh_get(f"repos/{full_name}")
    branch = info["default_branch"]
    paths, total = skill_paths(full_name, branch, prefixes)
    skills = []
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        texts = list(pool.map(lambda p: fetch_raw(full_name, branch, p), paths[:MAX_PER_REPO]))
    for path, text in zip(paths[:MAX_PER_REPO], texts):
        if text is None and path in old_skills:
            skills.append(old_skills[path])
            continue
        fm = parse_frontmatter(text or "")
        folder = path.rsplit("/", 2)[-2] if "/" in path else full_name.split("/")[1]
        desc = fm.get("description", "")
        if len(desc) > DESC_MAX:
            desc = desc[:DESC_MAX - 1].rstrip() + "…"
        skills.append({"name": fm.get("name") or folder, "description": desc, "path": path})
    return {"branch": branch, "total": total, "skills": skills}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="+", metavar="OWNER/REPO", help="Update only these repositories")
    args = ap.parse_args()

    _, skills, _, _ = load_valid()
    meta = load_meta().get("repos", {})
    index = json.loads(INDEX_PATH.read_text(encoding="utf-8")) if INDEX_PATH.exists() else {"repos": {}}
    # SKILL.md files inside full apps are usually dev helpers; only index them when skill_paths is set in skills.toml
    paths_of = {s["repo"]: s.get("skill_paths") for s in skills}
    repos = [s["repo"] for s in skills if s["format"] != "app" or s.get("skill_paths")]
    if args.only:
        wanted = {r.lower() for r in args.only}
        repos = [r for r in repos if r.lower() in wanted]
    else:
        index["repos"] = {k: v for k, v in index["repos"].items() if k in repos}

    if not has_token():
        print("Note: no GITHUB_TOKEN or gh login detected; anonymous rate limit is 60 req/hr.", file=sys.stderr)

    failed = []
    for repo in repos:
        if meta.get(repo, {}).get("status") == "missing":
            continue
        try:
            entry = index_repo(repo, meta.get(repo, {}), index["repos"].get(repo, {}), paths_of[repo])
        except NotFound:
            print(f"  ✗ {repo}  missing (404)")
            continue
        except Exception as exc:  # Do not let one repo error abort the whole run; retain previous entry
            failed.append(repo)
            print(f"  ! {repo}  fetch failed, keeping previous data: {exc}")
            continue
        index["repos"][repo] = entry
        print(f"  ✓ {repo}  {entry['total']} SKILL.md files")

    index["fetched_at"] = dt.date.today().isoformat()
    INDEX_PATH.write_text(json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"\nWrote {INDEX_PATH}")
    if failed:
        # ::warning:: surfaces in the GitHub Actions run summary
        print(f"::warning::{len(failed)} repos failed SKILL.md indexing (kept prior data): {', '.join(failed)}")


if __name__ == "__main__":
    main()
