"""List added or modified third-party text (GitHub repo descriptions and SKILL.md summaries) for manual review.

Website project pages render this text directly after automated weekly refreshes. This script compares
git HEAD against the working tree and lists entries blocked by lib.third_party_text separately.

Usage:
  python3 scripts/text_changes.py               # print to stdout
  python3 scripts/text_changes.py --out FILE    # write FILE when changes exist; omit if unchanged
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from lib import DATA, META_PATH, ROOT, third_party_text

INDEX_PATH = DATA / "skill_index.json"
SITE = "https://shortdramaskills.com"
BODY_MAX = 60_000  # GitHub issue body limit is 65,536 characters


def at_head(path: Path) -> dict:
    rel = path.relative_to(ROOT).as_posix()
    out = subprocess.run(["git", "show", f"HEAD:{rel}"], cwd=ROOT, capture_output=True, text=True)
    return json.loads(out.stdout) if out.returncode == 0 else {}


def in_tree(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def texts(meta: dict, index: dict) -> dict[tuple[str, str], str]:
    """Map (repo, location) -> text, where location is 'repo description' or a SKILL.md path."""
    out = {}
    for repo, m in meta.get("repos", {}).items():
        if (m.get("description") or "").strip():
            out[(repo, "repo description")] = m["description"].strip()
    for repo, entry in index.get("repos", {}).items():
        for k in entry.get("skills", []):
            if k.get("description"):
                out[(repo, k["path"])] = k["description"]
    return out


def section(title: str, rows: list[tuple[tuple[str, str], str]]) -> list[str]:
    if not rows:
        return []
    lines = [f"## {title} ({len(rows)})", ""]
    by_repo: dict[str, list[tuple[str, str]]] = {}
    for (repo, where), text in rows:
        by_repo.setdefault(repo, []).append((where, text))
    for repo, items in by_repo.items():
        lines += [f"**{repo}** · [Site page]({SITE}/skills/{repo.lower()}/) · [GitHub](https://github.com/{repo})", "",
                  "```text"]
        # Code fences prevent @mentions, links, and images in third-party text from rendering in GitHub issues
        lines += [f"{where}: " + text.replace("```", "'''") for where, text in items]
        lines += ["```", ""]
    return lines


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, help="Write report to this file if changes exist")
    args = ap.parse_args()

    old = texts(at_head(META_PATH), at_head(INDEX_PATH))
    new = texts(in_tree(META_PATH), in_tree(INDEX_PATH))
    changed = [(key, new[key]) for key in sorted(new) if old.get(key) != new[key]]
    if not changed:
        print("No third-party text changes")
        return

    blocked = [(key, text) for key, text in changed if not third_party_text(text)]
    shown = [(key, text) for key, text in changed if third_party_text(text)]
    lines = [
        "Website project pages display repository descriptions and SKILL.md summaries directly. Below are entries added "
        "or modified during this refresh — scan for ads, spam, or prompt-injection attempts. If anything looks wrong, "
        "remove the project in `data/ignore.toml` or add a pattern to `THIRD_PARTY_BLOCK` in `scripts/lib.py`.",
        "",
        *section("Blocked (hidden on site)", blocked),
        *section("Added or changed (shown on site)", shown),
    ]
    body = "\n".join(lines)
    if len(body) > BODY_MAX:
        body = body[:BODY_MAX].rsplit("\n", 1)[0]
        if body.count("```") % 2:
            body += "\n```"
        body += "\n\n(Output truncated due to length; see the data/ diff in this commit for the full changes.)\n"

    print(f"Third-party text: {len(shown)} added or changed, {len(blocked)} blocked")
    if args.out:
        args.out.write_text(body, encoding="utf-8")
    else:
        print(body)


if __name__ == "__main__":
    main()
