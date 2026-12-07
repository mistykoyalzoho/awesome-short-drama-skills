"""Fetch GitHub metadata for listed repos into data/meta.json and report renamed, missing, archived, or stale repos.

Usage:
  python3 scripts/refresh.py                  # refresh all repos
  python3 scripts/refresh.py --only a/b c/d   # refresh specific repos only (e.g. when adding entries)
  python3 scripts/refresh.py --fix-renames    # rewrite renamed repos in data/*.toml
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys

from lib import DATA, NotFound, gh_get, has_token, load_meta, load_valid, save_meta

STALE_DAYS = 180


def count_skills(full_name: str, branch: str) -> tuple[int, bool]:
    """Count SKILL.md files in a repo, deduplicating duplicate copies with the same folder name."""
    try:
        tree = gh_get(f"repos/{full_name}/git/trees/{branch}?recursive=1")
    except NotFound:  # empty repository
        return 0, False
    names = set()
    for item in tree.get("tree", []):
        path = item["path"]
        if item["type"] == "blob" and path.rsplit("/", 1)[-1].lower() == "skill.md":
            parent = path.rsplit("/", 1)[0] if "/" in path else ""
            names.add(parent.rsplit("/", 1)[-1])
    return len(names), bool(tree.get("truncated"))


def fetch(repo: str) -> dict:
    info = gh_get(f"repos/{repo}")
    n, truncated = count_skills(info["full_name"], info["default_branch"])
    license_id = (info.get("license") or {}).get("spdx_id")
    return {
        "full_name": info["full_name"],
        "stars": info["stargazers_count"],
        "forks": info["forks_count"],
        "pushed_at": info["pushed_at"][:10],
        "license": None if license_id in (None, "NOASSERTION") else license_id,
        "archived": info["archived"],
        "description": info.get("description") or "",
        "skill_count": n,
        "skill_count_truncated": truncated,
        "status": "ok",
    }


def fix_renames(pairs: list[tuple[str, str]], meta: dict) -> None:
    for name in ("skills.toml", "packs.toml"):
        path = DATA / name
        text = path.read_text(encoding="utf-8")
        for old, new in pairs:
            text = text.replace(f'"{old}"', f'"{new}"')
        path.write_text(text, encoding="utf-8")
    for old, new in pairs:
        meta["repos"][new] = meta["repos"].pop(old)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="+", metavar="OWNER/REPO", help="Refresh only these repositories")
    ap.add_argument("--fix-renames", action="store_true", help="Write renamed repository slugs back to data/*.toml")
    args = ap.parse_args()

    _, skills, _, _ = load_valid()
    meta = load_meta()
    repos = [s["repo"] for s in skills]

    if args.only:
        wanted = {r.lower() for r in args.only}
        unknown = wanted - {r.lower() for r in repos}
        if unknown:
            sys.exit(f"Not found in skills.toml: {', '.join(sorted(unknown))}")
        repos = [r for r in repos if r.lower() in wanted]
    else:
        # Drop metadata entries removed from skills.toml
        meta["repos"] = {k: v for k, v in meta["repos"].items() if k in repos}

    if not has_token():
        print("Note: no GITHUB_TOKEN or gh login detected; anonymous rate limit is 60 req/hr.", file=sys.stderr)

    today = dt.date.today()
    renamed, missing, archived, stale = [], [], [], []

    for repo in repos:
        try:
            m = fetch(repo)
        except NotFound:
            meta["repos"][repo] = {**meta["repos"].get(repo, {}), "status": "missing"}
            missing.append(repo)
            print(f"  ✗ {repo}  missing (404)")
            continue
        # first_seen: date the repo was first fetched, used for "New this week" (omitted on initial seed batch)
        prev = meta["repos"].get(repo)
        first_seen = prev.get("first_seen") if prev is not None else today.isoformat()
        if first_seen:
            m["first_seen"] = first_seen
        meta["repos"][repo] = m
        print(f"  ✓ {repo}  ★{m['stars']}  skills:{m['skill_count']}  {m['pushed_at']}")

        if m["full_name"] != repo:
            renamed.append((repo, m["full_name"]))
        if m["archived"]:
            archived.append(repo)
        if (today - dt.date.fromisoformat(m["pushed_at"])).days > STALE_DAYS:
            stale.append(f"{repo} ({m['pushed_at']})")

    if args.fix_renames and renamed:
        fix_renames(renamed, meta)

    if not args.only or not meta.get("fetched_at"):
        meta["fetched_at"] = today.isoformat()
    save_meta(meta)

    print(f"\nRefreshed {len(repos)} repos → {DATA / 'meta.json'}")
    report = [
        ("Renamed", [f"{a} → {b}" for a, b in renamed],
         "Updated data/*.toml" if args.fix_renames else "Pass --fix-renames to update data/*.toml automatically"),
        ("Missing", missing, "Verify and remove from skills.toml or move to ignore.toml"),
        ("Archived", archived, "Consider demoting or removing"),
        (f"Inactive for over {STALE_DAYS} days", stale, "Marked with 💤 in README"),
    ]
    for title, items, hint in report:
        if items:
            print(f"\n{title} ({len(items)}) — {hint}")
            for it in items:
                print(f"  - {it}")


if __name__ == "__main__":
    main()
