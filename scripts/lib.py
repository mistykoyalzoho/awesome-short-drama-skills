"""Data loading, schema validation, and GitHub API helpers. Standard library only (Python 3.11+)."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import re
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
META_PATH = DATA / "meta.json"

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SKILL_FIELDS = {
    "required": {"repo", "desc", "group", "stages", "format", "lang"},
    "optional": {"name", "agents", "models", "install", "tier", "note", "checked", "skill_paths"},
}
TIERS = {"featured", "listed"}
DESC_MAX = 260


# Third-party text shown on website project pages (repo descriptions, SKILL.md descriptions) is refreshed
# automatically without manual review. Strip URLs before display and drop snippets that look like spam or
# prompt injection. scripts/text_changes.py lists changes weekly for human review.
THIRD_PARTY_URL = re.compile(r"(https?://|www\.)\S+", re.I)
THIRD_PARTY_BLOCK = re.compile(
    r"ignore\s+(all\s+|any\s+)?(previous|prior|above)\s+(instructions|prompts)|system\s+prompt"
    r"|add\s+(wechat|wx|vx|qq)\b|wechat\s*id|qq\s*group|vx\s*:|wx\s*:",
    re.I,
)


def third_party_text(text: str) -> str:
    """Sanitize third-party text for display: strip URLs; return empty string if blocked."""
    if not text or THIRD_PARTY_BLOCK.search(text):
        return ""
    return re.sub(r"\s{2,}", " ", THIRD_PARTY_URL.sub("", text)).strip()


def load_toml(name: str) -> dict:
    with open(DATA / name, "rb") as f:
        return tomllib.load(f)


def load_meta() -> dict:
    if not META_PATH.exists():
        return {"fetched_at": None, "repos": {}}
    return json.loads(META_PATH.read_text(encoding="utf-8"))


def save_meta(meta: dict) -> None:
    META_PATH.write_text(
        json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def load_all() -> tuple[dict, list[dict], list[dict], list[dict]]:
    taxonomy = load_toml("taxonomy.toml")
    skills = load_toml("skills.toml").get("skills", [])
    packs = load_toml("packs.toml").get("packs", [])
    ignored = load_toml("ignore.toml").get("ignored", [])
    return taxonomy, skills, packs, ignored


def validate(taxonomy: dict, skills: list[dict], packs: list[dict], ignored: list[dict]) -> list[str]:
    errors: list[str] = []
    seen: dict[str, int] = {}
    allowed = SKILL_FIELDS["required"] | SKILL_FIELDS["optional"]

    for i, s in enumerate(skills, 1):
        where = f"skills.toml entry #{i} ({s.get('repo', '?')})"
        missing = SKILL_FIELDS["required"] - s.keys()
        if missing:
            errors.append(f"{where}: missing required fields {sorted(missing)}")
        unknown = s.keys() - allowed
        if unknown:
            errors.append(f"{where}: unknown fields {sorted(unknown)}")

        repo = s.get("repo", "")
        if not REPO_RE.match(repo):
            errors.append(f"{where}: repo must use owner/name format")
        key = repo.lower()
        if key in seen:
            errors.append(f"{where}: duplicate of entry #{seen[key]}")
        seen[key] = i

        if len(s.get("desc", "")) > DESC_MAX:
            errors.append(f"{where}: desc exceeds {DESC_MAX} chars (got {len(s['desc'])})")
        if s.get("group") not in taxonomy["groups"]:
            errors.append(f"{where}: group '{s.get('group')}' is not defined in taxonomy.groups")
        stages = s.get("stages", [])
        if not stages:
            errors.append(f"{where}: stages cannot be empty")
        for st in stages:
            if st not in taxonomy["stages"]:
                errors.append(f"{where}: stage '{st}' is not defined in taxonomy.stages")
        if s.get("format") not in taxonomy["formats"]:
            errors.append(f"{where}: format '{s.get('format')}' is not defined in taxonomy.formats")
        if s.get("lang") not in taxonomy["langs"]:
            errors.append(f"{where}: lang '{s.get('lang')}' is not defined in taxonomy.langs")
        for ag in s.get("agents", []):
            if ag not in taxonomy["agents"]:
                errors.append(f"{where}: agent '{ag}' is not defined in taxonomy.agents")
        for md in s.get("models", []):
            if md not in taxonomy["models"]:
                errors.append(f"{where}: model '{md}' is not defined in taxonomy.models")
        if s.get("tier", "listed") not in TIERS:
            errors.append(f"{where}: tier must be one of {sorted(TIERS)}")
        if "checked" in s and not isinstance(s["checked"], dt.date):
            errors.append(f"{where}: checked must be an unquoted TOML date, e.g. 2026-10-12")

    for p in packs:
        for repo in p.get("repos", []):
            if repo.lower() not in seen:
                errors.append(f"packs.toml '{p.get('name')}': {repo} is not listed in skills.toml")

    for ig in ignored:
        if ig.get("repo", "").lower() in seen:
            errors.append(f"ignore.toml: {ig['repo']} is also listed in skills.toml")
        if not ig.get("reason"):
            errors.append(f"ignore.toml: {ig.get('repo')} is missing a reason")

    return errors


def load_valid() -> tuple[dict, list[dict], list[dict], list[dict]]:
    data = load_all()
    errors = validate(*data)
    if errors:
        print("Data validation failed:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        sys.exit(1)
    return data


# ───────────────────────── GitHub API ─────────────────────────

class NotFound(Exception):
    pass


def github_token() -> str | None:
    for var in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(var):
            return os.environ[var]
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return None


_TOKEN = github_token()


def gh_get(path: str) -> dict:
    url = path if path.startswith("https://") else f"https://api.github.com/{path.lstrip('/')}"
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "awesome-short-drama-skills",
        **({"Authorization": f"Bearer {_TOKEN}"} if _TOKEN else {}),
    })
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code in (404, 409, 451):  # 409: empty repo has no git tree
                raise NotFound(path) from e
            if e.code == 403 and e.headers.get("X-RateLimit-Remaining") == "0":
                reset = dt.datetime.fromtimestamp(int(e.headers.get("X-RateLimit-Reset", "0")))
                sys.exit(f"GitHub API rate limit exceeded; resets at {reset:%H:%M}. Set GITHUB_TOKEN or log in with gh.")
            if e.code < 500 or attempt == 2:
                raise
        except (OSError, http.client.HTTPException):
            # Transient network errors (SSL drop, timeout, incomplete read) during bulk refreshes: retry twice
            if attempt == 2:
                raise
        time.sleep(2 * (attempt + 1))


def has_token() -> bool:
    return _TOKEN is not None
