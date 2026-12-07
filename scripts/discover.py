"""Search GitHub for candidate projects to list and output a Markdown review table.
Already-listed (skills.toml) and ignored (ignore.toml) repos are excluded. Search queries live in taxonomy.toml [discover].

Usage:
  python3 scripts/discover.py                          # pushed within 30 days, >= 5 stars
  python3 scripts/discover.py --days 90 --min-stars 10
  python3 scripts/discover.py --out candidates.md
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
import time
import urllib.parse

from lib import NotFound, gh_get, load_valid
from refresh import count_skills

SEARCH_INTERVAL = 2.5  # Search API rate limit: 30 requests/minute


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=30, help="Only include repos pushed within the last N days (default: 30)")
    ap.add_argument("--min-stars", type=int, default=5, help="Minimum star count (default: 5)")
    ap.add_argument("--out", help="Write Markdown output to this file instead of stdout")
    args = ap.parse_args()

    taxonomy, skills, _, ignored = load_valid()
    known = {s["repo"].lower() for s in skills} | {i["repo"].lower() for i in ignored}
    since = (dt.date.today() - dt.timedelta(days=args.days)).isoformat()

    found: dict[str, dict] = {}
    queries = taxonomy["discover"]["queries"]
    for i, q in enumerate(queries):
        if i:
            time.sleep(SEARCH_INTERVAL)
        params = urllib.parse.urlencode({
            "q": f"{q} pushed:>={since} stars:>={args.min_stars}",
            "sort": "stars",
            "per_page": 50,
        })
        items = gh_get(f"search/repositories?{params}")["items"]
        print(f"  {q}: {len(items)}", file=sys.stderr)
        for it in items:
            key = it["full_name"].lower()
            if key in known or key.startswith(("underleveledbuilder/", "mistykoyalzoho/")):
                continue
            entry = found.setdefault(key, {"repo": it, "queries": []})
            entry["queries"].append(q)

    rows = sorted(found.values(), key=lambda e: -e["repo"]["stargazers_count"])
    lines = [
        f"# Candidate Projects ({dt.date.today().isoformat()})",
        "",
        f"Updated within the last {args.days} days with at least {args.min_stars} stars, excluding listed and ignored repos ({len(rows)} total).",
        "To include: add an entry to `data/skills.toml`. To exclude: add to `data/ignore.toml` with a reason.",
        "",
        "| Repository | ★ | Last push | SKILL.md | Description | Matched queries |",
        "|---|--:|---|--:|---|---|",
    ]
    for e in rows:
        r = e["repo"]
        try:
            n, truncated = count_skills(r["full_name"], r["default_branch"])
            skill_md = f"{n}{'+' if truncated else ''}"
        except NotFound:
            skill_md = "?"
        desc = (r.get("description") or "").replace("|", "\\|").replace("\n", " ")[:120]
        lines.append(
            f"| [{r['full_name']}]({r['html_url']}) | {r['stargazers_count']} | {r['pushed_at'][:10]} "
            f"| {skill_md} | {desc} | {', '.join(e['queries'])} |"
        )
    text = "\n".join(lines) + "\n"

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"Wrote {args.out}: {len(rows)} candidates.", file=sys.stderr)
    else:
        print(text)


if __name__ == "__main__":
    main()
