"""Build the static website (shortdramaskills.com) from data/ and web/ into web/dist/. Standard library only (Python 3.11+).

All pages share the same source of truth as README.md: data/*.toml, data/meta.json, and data/skill_index.json
(SKILL.md entries indexed by scripts/index_skills.py).

Usage:
  python3 scripts/build_site.py           # build web/dist/
  python3 scripts/build_site.py --serve   # build and serve locally at http://localhost:8000
"""

from __future__ import annotations

import argparse
import datetime as dt
import functools
import hashlib
import html
import http.server
import json
import re
import shutil
import tomllib
import urllib.parse
from pathlib import Path

from build import NEW_DAYS, SPECIALIST_MAX, STALE_DAYS, by_stars, display_name, fmt_stars, install_cmd, new_entries, \
    sort_key
from lib import DATA, ROOT, load_meta, load_toml, load_valid, third_party_text
import build_evals

WEB = ROOT / "web"
DIST = WEB / "dist"
SITE = tomllib.loads((WEB / "site.toml").read_text(encoding="utf-8"))
BASE = SITE["base_url"].rstrip("/")
REPO_URL = f"https://github.com/{SITE['repo']}"
SITEMAP_MAX = 300  # Max URLs per sitemap chunk
# Search engine ownership verification meta tags written into every <head> (from site.toml [verify])
VERIFY_META = "".join(f'<meta name="{k}" content="{html.escape(v)}">\n' for k, v in SITE.get("verify", {}).items())

KIND = {  # Used in the opening summary sentence on project pages
    "skill": "agent skill",
    "prompts": "prompt-file",
    "app": "open-source app",
}
FORMAT = {
    "skill": "Agent skill",
    "prompts": "Prompt files (not a standard skill)",
    "app": "Full application",
}
LANG_NAME = {"zh": "Chinese", "en": "English", "multi": "Multilingual"}
NAV = [
    ("/", "Home"),
    ("/stage/", "By stage"),
    ("/model/", "By video model"),
    ("/type/", "By type"),
    ("/packs/", "Stacks"),
    ("/guides/", "Guides"),
    ("/evals/", "Tests"),
    ("/about/", "About"),
]
GUIDES = ["what-is-a-short-drama-skill", "install", "how-to-choose", "write-script-with-ai"]

# Script-writing companion site write.shortdramaskills.com (dramawriter). All outbound links carry from=
# and lang=en; #idea= pre-fills the prompt box on the client side without auto-starting generation.
WRITE_URL = "https://write.shortdramaskills.com/"
WRITERS = {"zenstory-ai/drama-skills", "Shanyin-ai/shanyin-screenwriting-master", "jtydhr88/screenwriting-skills"}
WRITE_STAGES = ("character", "structure", "drafting")  # Stage pages that show a bottom writing CTA bar
WRITE_GROUPS = {"writing", "craft"}  # Groups whose skill pages show a bottom writing CTA bar
WRITE_MAX = 2000  # Max character length accepted by the prompt input

# Sample scripts: web/samples/<slug>.md, unedited opening episodes written with dramawriter.
# Leading HTML comment holds metadata: title, genre, idea, skill (owner/repo), optional model, episodes ("3 of 60"),
# written, order; raw script text follows. URL /samples/<slug>/ follows the filename.
SAMPLES = WEB / "samples"


def ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


e = functools.partial(html.escape, quote=True)


# ───────────────────────── Data ─────────────────────────

ROUNDS = {
    "001-open-brief": ("Round one", "round one", "round-1"),
    "002-topic": ("Round two", "round two", "round-2"),
    "003-skeleton": ("Round three", "round three", "round-3"),
}


def read_sample(p: Path) -> dict:
    raw = p.read_text(encoding="utf-8")
    m = re.match(r"<!--\s*\n(.*?)\n-->\s*\n", raw, re.S)
    fields = {k.strip(): v.strip() for k, v in (line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)}
    shown, total = re.fullmatch(r"(\d+) of (\d+)", fields["episodes"]).groups()
    return {**fields, "slug": p.stem, "shown": int(shown), "total": int(total), "script": raw[m.end():]}


def inline_md(text: str) -> str:
    """Minimal inline Markdown for sample scripts: **bold** and *italic*, escaped first."""
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", e(text))
    return re.sub(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])", r"<em>\1</em>", text)


# Standalone speaker line: uppercase name with optional parenthetical (V.O., CONT'D); excludes INT./EXT. sluglines.
SPEAKER = re.compile(r"(?!(?:INT|EXT)\b)[A-Z][A-Z0-9 .'\-]{0,40}(?: \([^)]{1,30}\))?")
# Inline dialogue line: "CLARA: Clear." or "Julian (murmuring): Five years..."
SAYS = re.compile(r"(?!(?:INT|EXT)\b)[A-Z][A-Za-z.'\-]*(?: [A-Z][A-Za-z.'\-]*){0,3}(?: \([^)]{1,60}\))?:\s+\S")


def script_html(md: str) -> str:
    """Render a sample script: # is an episode (h2#ep-N), ## is a scene (h3), --- is hr, blank lines split paragraphs.
    Headings matching 'EP1' or 'Episode 1' up to level 3 also render as episode headings; 'EP001-SC001' is a scene.
    Paragraphs starting with a speaker cue or inline 'Name: dialogue' render indented as dialogue."""
    out: list[str] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            line = (len(para) > 1 and (re.fullmatch(r"\*\*[^*]+\*\*", para[0]) or SPEAKER.fullmatch(para[0]))) or SAYS.match(para[0])
            out.append(('<p class="line">' if line else "<p>") + "<br>".join(inline_md(x) for x in para) + "</p>")
            para.clear()

    for raw in md.split("\n"):
        s = raw.strip()
        head = re.match(r"(#{1,6})\s+(.+)", s)
        # "EP001-SC001 ..." is a scene, not an episode: ignore when immediately followed by "-"
        episode = head and len(head.group(1)) <= 3 and re.match(r"(?:EP|Episode )0*(\d+)\b(?!-)", head.group(2))
        if head and (len(head.group(1)) == 1 or episode):
            flush()
            n = episode or re.match(r"EP0*(\d+)\b", head.group(2))
            out.append((f'<h2 id="ep-{n.group(1)}">' if n else "<h2>") + inline_md(head.group(2)) + "</h2>")
        elif head:
            flush()
            out.append(f"<h3>{inline_md(head.group(2))}</h3>")
        elif re.fullmatch(r"-{3,}", s):
            flush()
            out.append("<hr>")
        elif not s:
            flush()
        else:
            para.append(s)
    flush()
    return "\n".join(out)


def duel_record(run_dir: Path, name: str = "duels.jsonl") -> dict[tuple[str, str], dict[str, list[int]]]:
    """Win/tie/loss record vs. the no-skill control. Counts as win/loss only when both presentation orders agree.
    duels.jsonl is the primary judge; duels-gpt.jsonl is the second-model audit."""
    votes: dict[tuple[str, str, str, str], list[str]] = {}
    for line in (run_dir / name).open(encoding="utf-8"):
        d = json.loads(line)
        mine, side = (d["a_run"], "A") if not d["a_run"].startswith("baseline.") else (d["b_run"], "B")
        slug, run = mine.rsplit(".", 1)
        votes.setdefault((run_dir.name, slug, d["track"], run), []).append(
            "W" if d["winner"] == side else "T" if d["winner"] == "tie" else "L")
    out: dict[tuple[str, str], dict[str, list[int]]] = {}
    for (rnd, slug, track, _), v in votes.items():
        r = out.setdefault((rnd, slug), {}).setdefault(track, [0, 0, 0])
        r[0 if v.count("W") == len(v) else 2 if v.count("L") == len(v) else 1] += 1
    return out


def standings(premise: str) -> dict[tuple[str, str], dict]:
    """Round-robin rounds: compute point standings for Opus and GPT plus head-to-head W/T/L against the control."""
    r = build_evals.Round(premise)
    track = next(iter(r.sp.tracks))
    out: dict[tuple[str, str], dict] = {}
    for j in r.duels:
        rows = r.standings(j, track)
        place, last = 0, None
        for i, (slug, rec, pts) in enumerate(rows, 1):
            if pts != last:
                place, last = i, pts
            out.setdefault((premise, slug), {})[j] = (place, len(rows), rec, pts)
    h2h = r.head_to_head("opus", track)
    for slug in r.slugs:
        out.setdefault((premise, slug), {})["vs_base"] = h2h.get((slug, "baseline"), [0, 0, 0])
    return out


class Data:
    def __init__(self) -> None:
        self.taxonomy, skills, self.packs, self.ignored = load_valid()
        meta_all = load_meta()
        self.meta = meta_all.get("repos", {})
        self.updated = meta_all.get("fetched_at") or dt.date.today().isoformat()
        self.ref = dt.date.fromisoformat(self.updated)
        index_path = DATA / "skill_index.json"
        self.index = json.loads(index_path.read_text(encoding="utf-8")).get("repos", {}) if index_path.exists() else {}
        self.skills = sorted(skills, key=lambda s: sort_key(s, self.meta))
        self.by_repo = {s["repo"].lower(): s for s in self.skills}
        self.groups = self.taxonomy["groups"]
        self.indexed = [s for s in self.skills if self.groups[s["group"]].get("indexed", True)]
        self.new = new_entries(self.skills, self.meta, self.ref)
        # Editor notes used on website project pages
        self.overviews = load_toml("overviews.toml") if (DATA / "overviews.toml").exists() else {}
        self.samples = sorted((read_sample(p) for p in SAMPLES.glob("*.md")), key=lambda x: int(x["order"]))
        # Benchmark participation (when evals/runs/ is present)
        self.evaluated: dict[str, list[str]] = {}
        self.duels: dict[tuple[str, str], dict[str, list[int]]] = {}
        self.duels_gpt: dict[tuple[str, str], dict[str, list[int]]] = {}
        self.standings: dict[tuple[str, str], dict] = {}
        runs_root = ROOT / "evals" / "runs"
        if runs_root.exists():
            for roster in sorted(runs_root.glob("*/contestants.toml")):
                for c in tomllib.loads(roster.read_text(encoding="utf-8"))["contestants"]:
                    self.evaluated.setdefault(c["repo"].lower(), []).append(roster.parent.name)
                if (roster.parent / "duels.jsonl").exists() and build_evals.judge.spec(roster.parent.name).pairing == "all":
                    self.standings.update(standings(roster.parent.name))
                    continue
                if (roster.parent / "duels.jsonl").exists():
                    self.duels.update(duel_record(roster.parent))
                if (roster.parent / "duels-gpt.jsonl").exists():
                    self.duels_gpt.update(duel_record(roster.parent, "duels-gpt.jsonl"))

    def quote(self, text: str) -> str:
        """Sanitize third-party repo or SKILL.md text for display."""
        return third_party_text((text or "").strip())

    def m(self, s: dict) -> dict:
        return self.meta.get(s["repo"], {})

    def stars(self, s: dict) -> int:
        return self.m(s).get("stars", -1)

    def in_stage(self, key: str) -> list[dict]:
        return by_stars((s for s in self.indexed if key in s["stages"]), self.meta)

    def in_model(self, key: str) -> list[dict]:
        return by_stars((s for s in self.indexed if key in s.get("models", [])), self.meta)

    def in_group(self, key: str) -> list[dict]:
        return [s for s in self.skills if s["group"] == key]


def repo_path(s: dict) -> str:
    return f"/skills/{s['repo'].lower()}/"


def abs_url(path: str) -> str:
    return BASE + path


def asset(name: str) -> str:
    digest = hashlib.sha1((WEB / "static" / name).read_bytes()).hexdigest()[:8]
    return f"/static/{name}?v={digest}"


def ld(obj: dict) -> str:
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return f'<script type="application/ld+json">{text}</script>'


def publisher() -> dict:
    name = SITE.get("community", {}).get("name") or "Awesome Short Drama Skills"
    return {"@type": "Organization", "name": name, "url": BASE + "/"}


def join_list(items) -> str:
    items = list(items)
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip(", ") + "…"


# ───────────────────────── Page shell ─────────────────────────

class Site:
    def __init__(self, data: Data) -> None:
        self.d = data
        self.pages: list[tuple[str, str]] = []  # (path, lastmod)
        self.css = asset("style.css")
        self.js = asset("write.js")

    def h1(self, text: str, *, ours: bool = True) -> str:
        return f'<h1 class="display{" ours" if ours else ""}">{e(text)}</h1>'

    # ───────────────────────── Script-writing CTA components ─────────────────────────

    def write_href(self, src: str) -> str:
        return f"{WRITE_URL}?from={src}&lang=en"

    def write_box(self, src: str, title: str, note: str) -> str:
        """Dark prompt card with yellow CTA button; forwards the sentence to dramawriter via write.js."""
        return (f'<form class="write-box" data-write data-write-entry="{src}" action="{WRITE_URL}" method="get">'
                f'<p class="write-title">{title}</p><p class="write-note">{note}</p>'
                f'<textarea rows="3" maxlength="{WRITE_MAX}" aria-label="Your story in one sentence" '
                f'placeholder="Your story in one sentence: who wants what, and what stands in the way"></textarea>'
                f'<input type="hidden" name="from" value="{src}"><input type="hidden" name="lang" value="en">'
                f'<div class="write-row"><button class="btn primary" type="submit">Have three writers pitch this</button>'
                f'<a class="write-go" href="{e(self.write_href(src))}">Go to the writing site →</a></div>'
                f'<p class="write-fine">dramawriter is a script-writing site made by the original list\'s maintainer. '
                f'It has no effect on what gets listed or how it ranks, and we do not write creative skills of our own.</p>'
                f'</form>')

    def write_bar(self, src: str) -> str:
        """Bottom dark banner CTA for stage and screenwriting skill pages."""
        return (f'<aside class="write-bar" data-write-entry="{src}">'
                f'<p>Rather not install a skill? Write one sentence on dramawriter; three writers each pitch it and you pick one blind.'
                f'<span>Made by the original list\'s maintainer; it has no effect on listing or ranking.</span></p>'
                f'<a class="btn primary" href="{e(self.write_href(src))}">Write a sentence</a></aside>')

    def write(self, path: str, page: str) -> None:
        out = DIST / path.lstrip("/") / "index.html" if path.endswith("/") else DIST / path.lstrip("/")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(page, encoding="utf-8")

    def page(self, path: str, *, title: str, description: str, body: str, crumbs: list[tuple[str, str]],
             jsonld: list[dict] = (), lastmod: str | None = None, og_type: str = "website",
             wide: bool = False) -> None:
        self.pages.append((path, lastmod or self.d.updated))
        trail = [("Home", "/"), *crumbs]
        crumb_ld = {
            "@context": "https://schema.org", "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": name, "item": abs_url(p)}
                                for i, (name, p) in enumerate(trail)],
        }
        crumb_html = ""
        if crumbs:
            parts = [f'<a href="{p}">{e(name)}</a>' for name, p in trail[:-1]]
            parts.append(f'<span aria-current="page">{e(trail[-1][0])}</span>')
            crumb_html = f'<nav class="crumbs" aria-label="breadcrumb">{"<span aria-hidden=\"true\">›</span>".join(parts)}</nav>'
        nav = "".join(
            f'<a href="{p}"{" aria-current=\"page\"" if p == path or (p != "/" and path.startswith(p)) else ""}>'
            f'{e(label)}</a>' for p, label in NAV)
        head_ld = "".join(ld(x) for x in [*jsonld, crumb_ld] if x)
        og_image = BASE + SITE["og_image"]
        doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title>
<meta name="description" content="{e(description)}">
<link rel="canonical" href="{abs_url(path)}">
<meta property="og:type" content="{og_type}">
<meta property="og:site_name" content="Awesome Short Drama Skills">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(description)}">
<meta property="og:url" content="{abs_url(path)}">
<meta property="og:image" content="{og_image}">
<meta property="og:locale" content="en_US">
<meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="#f1f3f4">
{VERIFY_META}<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="{self.css}">
{f'<script src="{self.js}" defer></script>' if "data-write " in body else ""}
<link rel="alternate" type="application/json" href="/data.json" title="Awesome Short Drama Skills data">
{head_ld}
</head>
<body>
<header class="site-header"><div class="wrap">
<a class="brand" href="/"><b>Awesome Short Drama Skills</b><span>Curated agent skills for AI short drama</span></a>
<nav class="site-nav" aria-label="Main">{nav}</nav>
</div></header>
<div class="wrap{' wide' if wide else ''}{' home-wrap' if path == '/' else ''}">
{crumb_html}
<main>
{body}
</main>
</div>
{self.footer()}
</body>
</html>
"""
        self.write(path, doc)

    def footer(self) -> str:
        comm = SITE.get("community", {})
        follow = ""
        if comm.get("name"):
            img = f'<img src="/static/{e(comm["qr"])}" alt="{e(comm["name"])}" loading="lazy">' if comm.get("qr") else ""
            follow = f'<div class="follow">{img}<p>Follow {e(comm["name"])} for new short-drama skills every Monday.</p></div>'
        return f"""<footer class="site-footer"><div class="wrap">
{follow}
<p>Data updated {self.d.updated} · Stars and update dates refresh every Monday · <a href="{REPO_URL}">GitHub</a> · <a href="{REPO_URL}/issues/new?template=submit-skill.yml">Suggest a skill</a> · <a href="/llms.txt">llms.txt</a> · <a href="/data.json">data.json</a></p>
<p>Our summaries, notes and categories are released under CC0. Repo descriptions and SKILL.md text are quoted from each repo (translated into English where needed) and belong to their authors; authors can ask for removal via an issue. "Checked" means the README and category were reviewed by hand, not that the skill was tested.</p>
</div></footer>"""

    # ───────────────────────── Components ─────────────────────────

    def status(self, s: dict) -> str:
        m = self.d.m(s)
        if m.get("status") == "missing":
            return '<span class="badge warn">Repo missing</span>'
        if m.get("archived"):
            return '<span class="badge warn">Archived</span>'
        if m.get("pushed_at") and (self.d.ref - dt.date.fromisoformat(m["pushed_at"])).days > STALE_DAYS:
            return '<span class="badge">No updates in 180+ days</span>'
        return ""

    def stage_names(self, s: dict, key: str = "short") -> list[str]:
        return [st[key] for k, st in self.d.taxonomy["stages"].items() if k in s["stages"]]

    def model_names(self, s: dict) -> list[str]:
        models = self.d.taxonomy["models"]
        return [models[k] for k in s.get("models", [])]

    def entry(self, s: dict) -> str:
        m = self.d.m(s)
        badges = []
        if s.get("tier") == "featured":
            badges.append('<span class="badge feat">Featured</span>')
        if s["format"] != "skill":
            badges.append(f'<span class="badge">{e(FORMAT[s["format"]].split(" (")[0])}</span>')
        badges.append(self.status(s))
        bits = [" · ".join(self.stage_names(s))]
        if s.get("models"):
            bits.append(" / ".join(self.model_names(s)))
        bits.append("updated " + (m.get("pushed_at") or "—"))
        if m.get("skill_count", 0) > 1:
            bits.append(f"{m['skill_count']} skills")
        return (f'<li class="entry"><div class="entry-head"><a class="entry-name" href="{repo_path(s)}">'
                f'{e(display_name(s))}</a><span class="stars">★ {fmt_stars(m.get("stars"))}</span>{"".join(badges)}</div>'
                f'<p class="entry-desc">{e(s["desc"])}</p>'
                f'<p class="entry-meta">{e(" · ".join(b for b in bits if b))}</p></li>')

    def entries(self, items) -> str:
        return f'<ul class="entries">{"".join(self.entry(s) for s in items)}</ul>'

    def item_list(self, name: str, items: list[dict]) -> dict:
        return {"@context": "https://schema.org", "@type": "ItemList", "name": name, "numberOfItems": len(items),
                "itemListElement": [{"@type": "ListItem", "position": i + 1, "url": abs_url(repo_path(s)),
                                     "name": display_name(s)} for i, s in enumerate(items)]}

    def tiles(self, rows: list[tuple[str, str, str]]) -> str:
        return '<ul class="tiles">' + "".join(
            f'<li><a href="{p}"><b>{e(t)}</b><span>{e(sub)}</span></a></li>' for p, t, sub in rows) + "</ul>"

    def names(self, items: list[dict], n: int = 3) -> list[str]:
        return [display_name(s) for s in items[:n]]

    # ───────────────────────── Pages ─────────────────────────

    def home(self) -> None:
        d = self.d
        n, platforms = len(d.indexed), len(d.skills) - len(d.indexed)
        models = d.taxonomy["models"]
        model_rows = [(f"/model/{k}/", label, f"{len(d.in_model(k))} skills")
                      for k, label in models.items() if d.in_model(k)]
        featured = [s for s in d.skills if s.get("tier") == "featured"]
        groups = ""
        for k, g in d.groups.items():
            items = d.in_group(k)
            if not items:
                continue
            groups += (f'<h3 id="type-{k}"><a href="/type/{k}/">{e(g["label"])}</a>'
                       f'<span class="stars"> {len(items)}</span></h3><p class="sub">{e(g.get("intro") or "")}</p>'
                       + self.entries(items[:5])
                       + (f'<p class="section-more"><a href="/type/{k}/">'
                          f'See all {len(items)} →</a></p>' if len(items) > 5 else ""))
        new_html = self.entries(d.new) if d.new else '<p class="sub">Nothing new this week.</p>'
        packs = "".join(
            f'<li><a href="/packs/#pack-{i + 1}"><b>{e(p["name"])}</b>'
            f'<span>{e(p["goal"])}</span></a></li>' for i, p in enumerate(d.packs))
        stage_tags = "".join(f'<a class="chip" href="/stage/{k}/" title="{e(st["label"])}">{e(st["short"])}</a>'
                             for k, st in d.taxonomy["stages"].items() if d.in_stage(k))
        intro = f"""<div class="hero-intro">
<p class="lead">A curated directory of agent skills for AI short drama (micro drama, vertical drama) and AI manju, for Claude Code, Codex, OpenClaw and agents such as Qwen, Doubao and WorkBuddy: novel adaptation, episode scripts, hooks and paywall points, storyboards, character assets and prompts for Seedance, Kling and MiniMax. {n} skill projects and {platforms} open-source platforms, organized by production stage and video model.</p>
<p class="sub">Every entry was checked by hand against its README; {len(d.ignored)} more projects were reviewed and declined, each with a reason. Data updated {d.updated}.</p>
</div>
<nav class="hero-stages" id="by-stage" aria-label="By production stage"><span class="label">By stage</span>{stage_tags}</nav>"""
        directory = f"""<div class="note"><p>"Checked" does not mean tested. Read a skill's SKILL.md before installing; skills that ship scripts run code on your machine. <a href="/guides/install/">How to install →</a></p></div>

<h2 id="by-model">By video model</h2>
{self.tiles(model_rows)}
<h2 id="packs">Suggested stacks</h2>
<p class="sub">Projects that work together toward one goal. A first pass based on each README; not yet tested.</p>
<ul class="tiles">{packs}</ul>
<h2 id="featured">Featured</h2>
{self.entries(featured)}
<h2 id="new">New this week</h2>
{new_html}
<h2 id="by-type">By type</h2>
{groups}
"""
        body = f"""{self.landing()}
<section class="directory">
<h2 class="dir-title" id="skills">AI Short Drama Skills</h2>
{intro}
</section>
{directory}"""
        title = f"AI Short Drama Skills: write a vertical short drama from one sentence, or browse {n} curated agent skills"
        desc = (f"Write one sentence and three AI writers built on skills from this list each pitch a vertical short drama; read unedited sample scripts. "
                f"Plus {n} curated agent skills for AI short drama and manju, organized by stage and video model, for Claude Code, Codex, OpenClaw, Qwen and Doubao, updated weekly.")
        website = {"@context": "https://schema.org", "@type": "WebSite", "name": "Awesome Short Drama Skills",
                   "alternateName": "AI Short Drama Skills", "url": abs_url("/"),
                   "inLanguage": "en", "description": desc, "publisher": publisher(),
                   "sameAs": [REPO_URL]}
        self.page("/", title=title, description=desc, body=body, crumbs=[],
                  jsonld=[website, self.item_list("Featured", featured)])

    def landing(self) -> str:
        """Top landing section: one-sentence input box, unedited sample scripts, pricing, and attribution."""
        d = self.d
        writers = [d.by_repo[r.lower()] for r in ("zenstory-ai/drama-skills", "Shanyin-ai/shanyin-screenwriting-master",
                                                  "jtydhr88/screenwriting-skills") if r.lower() in d.by_repo]
        writer_links = join_list(f'<a href="{repo_path(s)}">{e(display_name(s))}</a>' for s in writers)
        box = self.write_box("sds-en-home", "Try it with one sentence", "No sign-in needed, 3 a day.")
        cards = "".join(
            f'<li><a href="/samples/{s["slug"]}/">'
            f'<span class="sample-meta">{e(s["genre"])} · {e(s["skill"])}{" · " + e(s["model"]) if s.get("model") else ""}</span>'
            f'<b>{e(s["title"])}</b>'
            f'<span class="sample-idea">“{e(s["idea"])}”</span>'
            f'<span class="sample-go">Read episodes 1–{s["shown"]} of {s["total"]} →</span></a></li>' for s in d.samples)
        samples = (f'<section class="landing-part" aria-labelledby="samples"><h2 id="samples">Read what it writes</h2>'
                   f'<p class="sub">Each one started from the sentence on its card. The writing is the site\'s, word for word; we did not edit it.</p>'
                   f'<ul class="samples">{cards}</ul></section>') if d.samples else ""
        return f"""
<section class="hero landing">
{self.h1("One sentence becomes a vertical short drama")}
<div class="hero-intro">
<p class="lead">Write one sentence. Three writers each pitch it as a vertical short drama; you pick one blind, and the one you pick goes on to a full script, episode by episode.</p>
<p class="sub">The writers are three skills from this list, winners of our <a href="/evals/">first test round</a>: {writer_links}. You choose first, then we tell you which skill wrote which.</p>
</div>
{box}
</section>
{samples}
<section class="landing-part" aria-labelledby="pricing">
<h2 id="pricing">Pricing</h2>
<p class="sub">Pitches, the skeleton, the characters and outline episodes 1–5 are free; the rest uses credits as it's written.</p>
<div class="prices">
<div class="price"><p class="label">Free</p><p class="amount">$0</p><p>The free part: 3 pitch rounds a day; for the one you pick, the whole-drama skeleton, the characters and outline episodes 1–5.</p></div>
<div class="price"><p class="label">1,000-credit pack</p><p class="amount">$9.99</p><p>How many credits a drama takes depends on the model you choose.</p><p>You pay for what's written: nothing for a failed step, nothing if you stop before the first word.</p><p>One-time payment, no renewal. US dollars, by card or Alipay.</p></div>
</div>
</section>
<section class="landing-part" aria-labelledby="who">
<h2 id="who">Who makes it</h2>
<p>The original list's maintainer also made the script-writing site, dramawriter: you write one sentence and a few screenwriting skills from this list each write a pitch. It has no effect on what gets listed or how it ranks, and we do not write creative skills of our own, so none of our own projects are in the tests or the rankings. <a href="/about/">About this list →</a></p>
</section>
"""

    def sample(self, s: dict) -> None:
        """Render an unedited AI-written sample script page."""
        path = f"/samples/{s['slug']}/"
        listed = self.d.by_repo.get(s["skill"].lower())
        repo_link = f'<a href="https://github.com/{e(s["skill"])}">{e(s["skill"])}</a>'
        model = s.get("model")
        facts = [("Started from", f"“{e(s['idea'])}”"), ("Genre", e(s["genre"])),
                 ("Episodes", f"1–{s['shown']} of {s['total']}"), ("Written", e(s["written"]))]
        if model:
            facts.insert(2, ("Model", e(model)))
        if listed:
            facts.append(("The skill in this list", f'<a href="{repo_path(listed)}">{e(display_name(listed))}</a>'))
        box = self.write_box(
            f"sds-en-sample-{s['slug']}", "Write your own from one sentence",
            f"{e(s['skill'])} and two other writers each pitch it; you pick blind, then see who wrote it. "
            "The pitches, the skeleton, the characters and outline episodes 1–5 are free.")
        body = (f'<article class="sample">{self.h1(s["title"], ours=False)}'
                f'<p class="sample-stamp">First {s["shown"]} episodes. Written by AI with {repo_link}{" and " + e(model) if model else ""}, on dramawriter. Unedited.</p>'
                f'<dl class="facts">{"".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts)}</dl>'
                f'<div class="script">{script_html(s["script"])}</div>'
                f'<p class="sample-end">That is the first {s["shown"]} of {s["total"]} episodes. The rest are not published here.</p>'
                f'{box}</article>')
        desc = (f"The first {s['shown']} episodes of a {s['genre'].lower()} vertical short drama script, written by AI with the "
                f"{s['skill']} skill{' and ' + model if model else ''} from one sentence: “{s['idea']}” Unedited.")
        work = {"@context": "https://schema.org", "@type": "CreativeWork", "name": s["title"], "genre": s["genre"],
                "inLanguage": "en", "dateCreated": s["written"], "description": desc, "url": abs_url(path),
                "publisher": publisher()}
        self.page(path, title=f"{s['title']}: a {s['genre'].lower()} vertical short drama script by AI (episodes 1–{s['shown']})",
                  description=desc, body=body, crumbs=[(s["title"], path)], jsonld=[work], lastmod=s["written"],
                  og_type="article")

    def stage_index(self) -> None:
        d = self.d
        rows = [(f"/stage/{k}/", st["label"], f"{len(d.in_stage(k))} skills")
                for k, st in d.taxonomy["stages"].items() if d.in_stage(k)]
        body = (self.h1("Short drama skills by production stage")
                + '<p class="lead">Short drama production runs through nine stages, from topic to finished video. Start from the step you are stuck on.</p>'
                + self.tiles(rows))
        self.page("/stage/", title="AI short drama skills by production stage",
                  description="Find AI short drama skills by stage: topic, adaptation, characters, episode outlines, script, review, storyboard, prompts and production.",
                  body=body, crumbs=[("By stage", "/stage/")])

    def stage(self, key: str, st: dict) -> None:
        d = self.d
        items = d.in_stage(key)
        if not items:
            return
        focused = [s for s in items if len(s["stages"]) <= SPECIALIST_MAX]
        broad = [s for s in items if len(s["stages"]) > SPECIALIST_MAX]
        label, short = st["label"], st["short"]
        top = join_list(self.names(items))
        lead = (f"{len(items)} skills help with {label}: {len(focused)} focused (covering at most {SPECIALIST_MAX} stages) "
                f"and {len(broad)} broad (full pipelines or several steps). Most starred: {top}. Data updated {d.updated}.")
        sections = ""
        for name, group in (("Focused", focused), ("Broad", broad)):
            if group:
                sections += f"<h2>{name} ({len(group)})</h2>"
                sections += self.entries(group)
        bar = self.write_bar(f"sds-stage-{key}") if key in WRITE_STAGES else ""
        body = (self.h1(f"Short drama {short.lower()} skills: {label}")
                + f'<p class="lead">{e(lead)}</p>{sections}{bar}')
        title = f"Short drama {short.lower()} skills: {len(items)} agent skills for {label}"
        desc = f"{len(items)} AI short drama skills for {label}, grouped as focused or broad and sorted by stars, including {top}."
        self.page(f"/stage/{key}/", title=title, description=desc, body=body,
                  crumbs=[("By stage", "/stage/"), (label, f"/stage/{key}/")],
                  jsonld=[{"@context": "https://schema.org", "@type": "CollectionPage", "name": title, "description": desc,
                           "url": abs_url(f"/stage/{key}/"), "inLanguage": "en",
                           "dateModified": d.updated}, self.item_list(title, items)])

    def model_index(self) -> None:
        d = self.d
        models = d.taxonomy["models"]
        rows = [(f"/model/{k}/", label, f"{len(d.in_model(k))} skills")
                for k, label in models.items() if d.in_model(k)]
        body = (self.h1("Short drama skills by video model")
                + '<p class="lead">Prompt syntax is tied to the model: a prompt written for Seedance may not work in Kling. Only projects whose README names a model are listed.</p>'
                + self.tiles(rows))
        self.page("/model/", title="AI short drama skills by video model: Seedance, Kling, MiniMax H3",
                  description="Find AI short drama skills by the image or video model they target: Seedance / Jimeng, MiniMax H3, Kling, Wan, ComfyUI, Nano Banana, Veo, Sora.",
                  body=body, crumbs=[("By video model", "/model/")])

    def model(self, key: str, label: str) -> None:
        d = self.d
        items = d.in_model(key)
        if not items:
            return
        top = join_list(self.names(items))
        lead = (f"{len(items)} short drama skills say in their README that they target {label}, covering storyboards, "
                f"video prompts and production. Most starred: {top}. Data updated {d.updated}.")
        body = self.h1(f"{label} skills for AI short drama") + f'<p class="lead">{e(lead)}</p>{self.entries(items)}'
        title = f"{label} skills for AI short drama: {len(items)} storyboard and prompt skills"
        desc = f"{len(items)} AI short drama and manju skills that target {label}, including {top}, sorted by stars."
        self.page(f"/model/{key}/", title=title, description=desc, body=body,
                  crumbs=[("By video model", "/model/"), (label, f"/model/{key}/")],
                  jsonld=[{"@context": "https://schema.org", "@type": "CollectionPage", "name": title, "description": desc,
                           "url": abs_url(f"/model/{key}/"), "inLanguage": "en",
                           "dateModified": d.updated}, self.item_list(title, items)])

    def type_index(self) -> None:
        d = self.d
        rows = [(f"/type/{k}/", g["label"], f"{len(d.in_group(k))} projects")
                for k, g in d.groups.items() if d.in_group(k)]
        body = (self.h1("Short drama skills by type")
                + '<p class="lead">Each project belongs to exactly one type: full pipelines, screenwriting, storyboards and visuals, upstream breakdown, fundamentals, de-AI, plus self-hostable open-source platforms.</p>'
                + self.tiles(rows))
        self.page("/type/", title="AI short drama skills by type",
                  description="Browse every AI short drama skill by type: full pipelines, screenwriting, storyboards and prompts, IP evaluation, fundamentals, de-AI and open-source platforms.",
                  body=body, crumbs=[("By type", "/type/")])

    def type_page(self, key: str, g: dict) -> None:
        d = self.d
        items = d.in_group(key)
        if not items:
            return
        label = g["label"]
        cmds = [(display_name(s), install_cmd(s)) for s in items if install_cmd(s)]
        install = ""
        if cmds:
            lines = ["# Default commands use the skills CLI and were not verified one by one; follow each repo's README"]
            for name, cmd in cmds:
                lines += [f"# {name}", cmd]
            install = f'<h2>Install commands</h2><pre><code>{e(chr(10).join(lines))}</code></pre>'
        top = join_list(self.names(by_stars(items, d.meta)))
        body = (self.h1(label) + f'<p class="lead">{e(g.get("intro") or "")}</p>'
                f'<p class="sub">{e(f"{len(items)} projects, featured first, then by stars. Most starred: {top}.")}</p>'
                + self.entries(items) + install)
        title = f"{label} | AI short drama skills ({len(items)})"
        desc = f"{g.get('intro') or label} {len(items)} projects, including {top}."
        self.page(f"/type/{key}/", title=title, description=desc, body=body,
                  crumbs=[("By type", "/type/"), (label, f"/type/{key}/")],
                  jsonld=[{"@context": "https://schema.org", "@type": "CollectionPage", "name": title, "description": desc,
                           "url": abs_url(f"/type/{key}/"), "inLanguage": "en",
                           "dateModified": d.updated}, self.item_list(title, items)])

    def packs(self) -> None:
        d = self.d
        out = ""
        for i, p in enumerate(d.packs):
            members = [d.by_repo[r.lower()] for r in p["repos"]]
            chain = " → ".join(f'<a href="{repo_path(s)}">{e(display_name(s))}</a>' for s in members)
            out += (f'<section class="pack" id="pack-{i + 1}"><h3>{e(p["name"])}</h3>'
                    f'<p class="sub">{e(p["goal"])}</p><p class="chain">{chain}</p>'
                    f'<p>{e(p["why"])}</p></section>')
        body = (self.h1("Suggested short drama skill stacks")
                + '<p class="lead">One skill rarely covers everything. Each stack chains a few projects toward one goal, passing one output to the next.</p>'
                + '<div class="note"><p>These stacks are a first pass based on each README and have not been tested yet. They will be updated after testing; see <a href="/evals/">Tests</a>.</p></div>'
                + out)
        self.page("/packs/", title="Suggested AI short drama skill stacks: adaptation, hit scripts, Seedance, manju serials",
                  description="AI short drama skill stacks by goal: adapting a novel, original Hongguo / Douyin scripts, rendering with Seedance, long-running manju serials.",
                  body=body, crumbs=[("Stacks", "/packs/")])

    def repo(self, s: dict) -> None:
        d = self.d
        m = d.m(s)
        name = display_name(s)
        owner = s["repo"].split("/")[0]
        desc = s["desc"]
        group = d.groups[s["group"]]
        stages = self.stage_names(s, "label")
        models = self.model_names(s)
        agents = [d.taxonomy["agents"].get(a, a) for a in s.get("agents", [])]
        fmt = FORMAT[s["format"]]
        stars = fmt_stars(m.get("stars"))

        # Lead paragraph directly states what the project is for search snippets and AI citations
        short = self.stage_names(s)
        kind = KIND[s["format"]]
        article = "an" if kind[0] in "aeio" else "a"
        summary = f"{name} is {article} {kind} project by {owner} on GitHub: {desc.rstrip('.')}. It covers {join_list([x.lower() for x in short])}"
        summary += f", with prompts for {join_list(models)}" if models else ""
        summary += f", and its README says it works with {join_list(agents)}" if agents else ""
        summary += f". {stars} stars, last updated {m.get('pushed_at') or '—'}"
        summary += f", {m['license']} license." if m.get("license") else ", no license declared."

        facts = [
            ("Type", f'<a href="/type/{s["group"]}/">{e(group["label"])}</a>'),
            ("Stages", " · ".join(
                f'<a href="/stage/{k}/">{e(st["short"])}</a>'
                for k, st in d.taxonomy["stages"].items() if k in s["stages"])),
        ]
        if models:
            facts.append(("Video models", " · ".join(
                f'<a href="/model/{k}/">{e(d.taxonomy["models"][k])}</a>' for k in s["models"])))
        if agents:
            facts.append(("Agents", e(" · ".join(agents))))
        facts += [
            ("Format", e(fmt)),
            ("Language", e(LANG_NAME[s["lang"]])),
            ("GitHub stars", f"★ {stars}"),
            ("Last updated", e(m.get("pushed_at") or "—") + " " + self.status(s)),
            ("License", e(m.get("license") or "None declared")),
        ]
        if total := d.index.get(s["repo"], {}).get("total"):  # Exclude unrelated SKILL.md files inside full apps
            facts.append(("SKILL.md files", str(total)))
        if s.get("checked"):
            facts.append(("Checked by hand", e(str(s["checked"]))))
        facts_html = '<dl class="facts">' + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts) + "</dl>"

        note = f'<div class="note"><p>{e(s["note"])}</p></div>' if s.get("note") else ""
        ov = d.overviews.get(s["repo"], {})
        overview = f'<h2>Editor\'s notes</h2><p>{e(ov["text"])}</p>' if ov.get("text") else ""
        gh_desc = d.quote(m.get("description", ""))
        about = f'<h2>In the author\'s words</h2><blockquote><p>{e(gh_desc)}</p></blockquote>' if gh_desc else ""

        idx = d.index.get(s["repo"], {})
        skill_html = ""
        if idx.get("skills"):
            branch = idx.get("branch", "main")
            lis = "".join(
                f'<li><b><a href="https://github.com/{e(s["repo"])}/blob/{e(branch)}/{e(k["path"])}">{e(k["name"])}</a></b>'
                + (f'<p>{e(sk_desc)}</p>' if (sk_desc := d.quote(k["description"])) else "") + "</li>"
                for k in idx["skills"])
            more = idx["total"] - len(idx["skills"])
            more_html = f'<p class="sub">{more} more not listed.</p>' if more > 0 else ""
            skill_html = (f'<h2>Skills in this repo ({idx["total"]})</h2>'
                          f'<p class="sub">Names and descriptions come from each SKILL.md frontmatter (translated to English where the upstream file is in Chinese).</p>'
                          f'<ul class="skill-list">{lis}</ul>{more_html}')

        cmd = install_cmd(s)
        install = ""
        if cmd:
            lines = [cmd]
            if idx.get("total", 0) > 1 and not s.get("install"):
                first = idx["skills"][0]["name"]
                lines += ["", "# install a single skill", f"{cmd} --skill {first}"]
            if not s.get("install"):
                lines += ["", "# pick agents (claude-code / codex / cursor / opencode / gemini-cli / openclaw)",
                          f"{cmd} -a claude-code -a codex"]
            install = (f'<h2>Install</h2><pre><code>{e(chr(10).join(lines))}</code></pre>'
                       f'<p class="sub">Default commands use the <a href="https://github.com/vercel-labs/skills">skills CLI</a>'
                       f' and were not verified one by one; follow the repo README. Read SKILL.md before installing.'
                       f' <a href="/guides/install/">Install guide →</a></p>')
        elif s["format"] == "prompts":
            install = ('<h2>How to use</h2><p>These are prompt files, not a standard skill, so the skills CLI cannot install them. '
                       'Copy the prompts into your chat or project as the README describes.</p>')

        in_packs = [(i, p) for i, p in enumerate(d.packs) if s["repo"].lower() in {r.lower() for r in p["repos"]}]
        packs_html = ""
        if in_packs:
            packs_html = ('<h2>Part of these stacks</h2><ul>'
                          + "".join(f'<li><a href="/packs/#pack-{i + 1}">{e(p["name"])}</a>: {e(p["goal"])}</li>'
                                    for i, p in in_packs) + "</ul>")

        tested = ""
        rounds = d.evaluated.get(s["repo"].lower(), [])
        if rounds:
            tested = '<h2>Tested</h2>' + "".join(self.tested_round(d, s, run) for run in rounds)
        mine = set(s["stages"])

        peers = [x for x in d.skills if x is not s and x["group"] == s["group"]]
        peers.sort(key=lambda x: (-len(mine & set(x["stages"])) / len(mine | set(x["stages"])), -d.stars(x)))
        alt = f'<h2>Similar projects</h2>{self.entries(peers[:5])}' if peers else ""

        issue = f"{REPO_URL}/issues/new?title=" + urllib.parse.quote(f"[Correction] {s['repo']}")
        entry = ""
        if s["repo"] in WRITERS:
            entry = self.write_box(
                f"sds-writer-{s['repo'].split('/')[0].lower()}",
                "No install needed: have this writer pitch your idea",
                f"Write one sentence on dramawriter; {name} and two other writers each write a pitch. You pick blind, then see who wrote it.")
        elif s["group"] in WRITE_GROUPS and set(s["stages"]) & set(WRITE_STAGES):
            entry = self.write_bar("sds-skill")
        body = f"""{self.h1(name, ours=False)}
<p class="sub">{e(s['repo'])}</p>
<p class="lead">{e(summary)}</p>
{note}
{overview}
{facts_html}
<div class="actions"><a class="btn primary" href="https://github.com/{e(s['repo'])}">View on GitHub</a><a class="btn" href="{issue}">Report an error</a></div>
{about}
{tested}
{entry if s["repo"] in WRITERS else ""}
{skill_html}
{install}
{packs_html}
{alt}
{"" if s["repo"] in WRITERS else entry}
"""
        title = f"{name}: {clip(desc, 70)} | AI Short Drama Skills"
        meta_desc = clip(summary, 300)
        code_ld = {
            "@context": "https://schema.org", "@type": "SoftwareSourceCode", "name": name, "description": desc,
            "codeRepository": f"https://github.com/{s['repo']}", "url": abs_url(repo_path(s)),
            "keywords": [*stages, *models, "AI short drama", "agent skill"],
            "inLanguage": "en",
        }
        if m.get("license"):
            code_ld["license"] = f"https://spdx.org/licenses/{m['license']}"
        if m.get("pushed_at"):
            code_ld["dateModified"] = m["pushed_at"]
        if agents:
            code_ld["runtimePlatform"] = agents
        self.page(repo_path(s), title=title, description=meta_desc, body=body,
                  crumbs=[(group["label"], f"/type/{s['group']}/"), (name, repo_path(s))],
                  jsonld=[code_ld], lastmod=max(d.updated, str(s.get("checked") or "")))

    def tested_round(self, d: Data, s: dict, run: str) -> str:
        """Render a project's results from a single evaluation round on its detail page."""
        _, en_n, anchor = ROUNDS[run]
        slug = s["repo"].replace("/", "__")
        out = f"{REPO_URL}/tree/main/evals/runs/{run}/{slug}"
        links = (f'<a href="/evals/#{anchor}">Read the results</a> · '
                 f'<a href="/evals/{anchor}/">See every step of each run</a> · '
                 f'<a href="{out}">See its raw output</a></p>')
        if build_evals.judge.spec(run).pairing == "all":
            st, score = d.standings.get((run, slug), {}), ""
            if "opus" in st:
                place, n, _, _ = st["opus"]
                w, ti, lo = st["vs_base"]
                score = (f"Compared blind with the other {n - 1} entrants, including a no-skill control, it placed "
                         f"{ordinal(place)} of {n} on points; against the control over three runs it won {w}, tied {ti}, lost {lo}. ")
            if "gpt" in st:
                score += f"Re-judged by GPT: placed {ordinal(st['gpt'][0])}. "
            kind = "on 60-episode series outlines" if getattr(build_evals.judge.spec(run), "bare", False) else "on story premises"
            return f"<p>Took part in {en_n} of our tests, {kind}. {score}{links}"
        rec = d.duels.get((run, slug), {})
        score = ""
        if rec:
            sc, ol = rec.get("script", [0, 0, 0]), rec.get("outline", [0, 0, 0])
            score = (f"Blind comparisons with a no-skill control over three runs: scripts {sc[0]} won, {sc[1]} tied, "
                     f"{sc[2]} lost; characters and outline {ol[0]} won, {ol[1]} tied, {ol[2]} lost. ")
        gpt = d.duels_gpt.get((run, slug), {})
        if gpt:
            gs, go = gpt.get("script", [0, 0, 0]), gpt.get("outline", [0, 0, 0])
            score += (f"Re-judged by GPT: scripts {gs[0]} won, {gs[1]} tied, {gs[2]} lost; characters and outline "
                      f"{go[0]} won, {go[1]} tied, {go[2]} lost. ")
        return f"<p>Took part in {en_n} of our script tests. {score}{links}"

    def content(self, slug: str, crumbs: list[tuple[str, str]]) -> None:
        raw = (WEB / "content" / f"{slug.replace('/', '__')}.html").read_text(encoding="utf-8")
        m = re.match(r"<!--\s*\n(.*?)\n-->\s*\n", raw, re.S)
        fields = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
        fields = {k.strip(): v.strip() for k, v in fields.items()}
        body = self.fill(raw[m.end():])
        if slug == "evals":
            body = self.evals_entry(body)
        if slug == "guides/install":
            body = (f'<p class="write-line" data-write-entry="sds-guide-install">'
                    f'Rather not install? <a href="{e(self.write_href("sds-guide-install"))}">Write one sentence on dramawriter</a> '
                    f'and three writers each pitch it (a site by the original list\'s maintainer).</p>' + body)
        updated = fields.get("updated", self.d.updated)
        path = f"/{slug}/"
        jsonld = [{"@context": "https://schema.org", "@type": "Article", "headline": fields["title"],
                   "description": fields["description"], "inLanguage": "en",
                   "dateModified": updated, "author": publisher(), "publisher": publisher(),
                   "mainEntityOfPage": abs_url(path)}]
        if slug == "glossary":
            terms = re.findall(r'<dt id="([^"]+)">(.*?)</dt>\s*<dd>(.*?)</dd>', body, re.S)
            jsonld.append({"@context": "https://schema.org", "@type": "DefinedTermSet",
                           "name": fields["title"], "url": abs_url(path),
                           "hasDefinedTerm": [{"@type": "DefinedTerm", "name": re.sub("<[^>]+>", "", t),
                                               "description": re.sub(r"\s+", " ", re.sub("<[^>]+>", "", dd)).strip(),
                                               "url": abs_url(path) + "#" + i} for i, t, dd in terms]})
        page = (f'<article class="prose">{self.h1(fields["title"])}{body}'
                f'<p class="updated">Updated {updated}</p></article>')
        self.page(path, title=fields.get("seo_title", fields["title"]), description=fields["description"],
                  body=page, crumbs=crumbs + [(fields.get("crumb", fields["title"]), path)], jsonld=jsonld,
                  lastmod=updated, og_type="article")

    def evals_entry(self, body: str) -> str:
        """Insert the dramawriter prompt box directly under Round 1's key findings on the Tests page."""
        start = body.find('<h2 id="round-1">')
        end = body.find("</ol>", start) if start >= 0 else -1
        if end < 0:
            print("Note: Round 1 findings list not found on evals page; skipping write box.")
            return body
        end += len("</ol>")
        box = self.write_box(
            "sds-evals-r1",
            "This round's winning approach can now write for you",
            "Three of the skills above that beat the control on scripts in all three runs, drama-skills, Shanyin and screenwriting-skills, are dramawriter's three writers. Write one sentence; each writes a pitch and you pick blind.")
        return body[:end] + box + body[end:]

    def fill(self, text: str) -> str:
        d = self.d
        comm_name = SITE.get("community", {}).get("name", "")
        langs = [s["lang"] for s in d.skills]
        repl = {
            "count": str(len(d.indexed)), "platforms": str(len(d.skills) - len(d.indexed)),
            "ignored": str(len(d.ignored)), "updated": d.updated, "repo_url": REPO_URL,
            "skill_files": str(sum(len(v.get("skills", [])) for v in d.index.values())),
            "lang_zh": str(langs.count("zh")), "lang_en": str(langs.count("en")), "lang_multi": str(langs.count("multi")),
            "no_license": str(sum(1 for s in d.skills if not d.m(s).get("license"))),
            "maintainer_line": (f"Maintained by {comm_name}." if comm_name else
                                f"Pure-English edition maintained at {SITE['repo']} on GitHub."),
        }
        return re.sub(r"\{\{(\w+)\}\}", lambda m: repl[m.group(1)], text)

    def guides_index(self) -> None:
        items = ""
        for slug in GUIDES:
            raw = (WEB / "content" / f"guides__{slug}.html").read_text(encoding="utf-8")
            title = re.search(r"title:\s*(.+)", raw).group(1).strip()
            desc = re.search(r"description:\s*(.+)", raw).group(1).strip()
            items += f'<li class="entry"><a class="entry-name" href="/guides/{slug}/">{e(title)}</a><p class="entry-desc">{e(desc)}</p></li>'
        items += ('<li class="entry"><a class="entry-name" href="/glossary/">Short drama glossary</a>'
                  '<p class="entry-desc">Plain definitions of manju, episode outlines, hooks, paywall points, storyboards, character consistency and more.</p></li>')
        body = (self.h1("Guides") + '<p class="lead">New to making short dramas with an agent? Start here.</p>'
                f'<ul class="entries">{items}</ul>')
        self.page("/guides/", title="AI short drama skill guides: what they are, how to install, how to choose",
                  description="Getting started with AI short drama skills: what they are, how to install them in Claude Code, Codex, OpenClaw, Qwen or Doubao, how to choose, and key terms.",
                  body=body, crumbs=[("Guides", "/guides/")])

    def not_found(self) -> None:
        body = """<h1 class="display">Page not found</h1>
<p class="lead">This page does not exist; the project may have been renamed or removed.</p>
<p><a class="btn primary" href="/">Back to home</a></p>"""
        doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Page not found | Awesome Short Drama Skills</title><meta name="robots" content="noindex">
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="{self.css}"></head>
<body><div class="wrap"><main>{body}</main></div></body></html>"""
        (DIST / "404.html").write_text(doc, encoding="utf-8")

    # ───────────────────────── Machine-readable outputs ─────────────────────────

    def data_json(self) -> None:
        d = self.d
        items = []
        for s in d.skills:
            m = d.m(s)
            idx = d.index.get(s["repo"], {})
            ov = d.overviews.get(s["repo"], {})
            items.append({
                "repo": s["repo"], "name": display_name(s), "github": f"https://github.com/{s['repo']}",
                "page": abs_url(repo_path(s)),
                "desc": s["desc"],
                "note": s.get("note"),
                "overview": ov.get("text"),
                "type": s["group"], "stages": s["stages"], "models": s.get("models", []), "agents": s.get("agents", []),
                "format": s["format"], "language": s["lang"], "featured": s.get("tier") == "featured",
                "install": install_cmd(s), "checked": str(s["checked"]) if s.get("checked") else None,
                "stars": m.get("stars"), "pushed_at": m.get("pushed_at"), "license": m.get("license"),
                "archived": m.get("archived", False), "skill_count": m.get("skill_count"),
                "skills": [k["name"] for k in idx.get("skills", [])],
            })
        t = d.taxonomy
        out = {
            "name": "Awesome Short Drama Skills", "url": BASE + "/", "source": REPO_URL, "license": "CC0-1.0",
            "license_note": "CC0 covers our summaries, notes and categories. Linked repos keep their own licenses.",
            "updated": d.updated, "count": len(items),
            "taxonomy": {
                "types": {k: g["label"] for k, g in t["groups"].items()},
                "stages": {k: st["label"] for k, st in t["stages"].items()},
                "models": dict(t["models"]),
            },
            "items": items,
        }
        (DIST / "data.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    def llms(self) -> None:
        d = self.d
        n = len(d.indexed)
        lines = [
            "# Awesome Short Drama Skills",
            "",
            f"> A curated English directory of {n} agent skills for AI short drama "
            "(micro drama, vertical drama) and AI manju (AI comic drama), for Claude Code, Codex, OpenClaw and agents "
            "such as QwenWork, Doubao and WorkBuddy: novel adaptation, episode scripts, hooks and paywall points, "
            f"script review, storyboards, character assets and prompts for Seedance, Kling and MiniMax H3. "
            f"Plus {len(d.skills) - n} open-source platforms. Every entry is checked by hand against its README; "
            f"data updated {d.updated} and refreshed weekly.",
            "",
            f"The same data is on GitHub ({REPO_URL}) and as JSON at {BASE}/data.json (CC0). "
            '"Checked" means the README and category were reviewed, not that the skill was tested.',
            "",
            "## Start here",
            f"- [What is an AI short drama skill]({abs_url('/guides/what-is-a-short-drama-skill/')}): definition, how it differs from prompts and apps",
            f"- [How to install]({abs_url('/guides/install/')}): Claude Code, Codex, OpenClaw, QwenWork, Doubao, WorkBuddy, Kimi Code, Trae and other agents",
            f"- [How to choose]({abs_url('/guides/how-to-choose/')}): what to check before installing",
            f"- [How to write a vertical short drama script with AI]({abs_url('/guides/write-script-with-ai/')}): seven steps drawn from the round one test",
            f"- [Glossary]({abs_url('/glossary/')}): manju, episode outlines, hooks, paywall points, storyboards",
            f"- [Suggested stacks]({abs_url('/packs/')}): projects that work together toward one goal",
            "",
            "## By production stage",
        ]
        for k, st in d.taxonomy["stages"].items():
            items = d.in_stage(k)
            if items:
                lines.append(f"- [{st['label']}]({abs_url(f'/stage/{k}/')}): {len(items)} skills, e.g. {', '.join(self.names(items))}")
        lines += ["", "## By video model"]
        for k, label in d.taxonomy["models"].items():
            items = d.in_model(k)
            if items:
                lines.append(f"- [{label}]({abs_url(f'/model/{k}/')}): {len(items)} skills, e.g. {', '.join(self.names(items))}")
        lines += ["", "## All projects"]
        for s in d.skills:
            m = d.m(s)
            lines.append(f"- [{display_name(s)}]({abs_url(repo_path(s))}) (★{fmt_stars(m.get('stars'))}, "
                         f"{d.groups[s['group']]['label']}): {s['desc']}")
        lines += ["", "## Tests",
                  f"- [Round three: whole-series outlines for one shared premise]({abs_url('/evals/')}#round-3): all 20 "
                  "skills from rounds one and two and a no-skill control each wrote the whole-series outline (how all 60 "
                  "episodes unfold, no episode outlines or script) for the same premise card, a vertical short drama made "
                  "entirely by AI, within 3,000 characters; three runs each with the same model (Claude Code, claude-opus-5-5). "
                  "Every entry was compared blind with every other; the reviewer prompt only states the goal, picking the "
                  "outline viewers are more likely to watch to the end. Both reviewers (Opus and GPT) ranked four skills in "
                  "their top five and above the control: zhu5859243-free/hongguo-shortdrama-screenwriting, "
                  "adoria111/emma-screenwriting-skills, Tomsawyerhu/Chinese-WebNovel-Skill and "
                  "lixiaoxiao9888-create/short-drama-factory. The two reviewers agreed less than in round two.",
                  f"- [Round two: premise skills for web novels and short dramas]({abs_url('/evals/')}#round-2): 11 web "
                  "novel and short drama premise skills and a no-skill control each chose a premise for a new revenge-fantasy "
                  "story that could become a web novel or a vertical short drama (no genre, length or platform given), three "
                  "runs each with the same model (Claude Code, claude-opus-5-5). Every entry was compared blind with every "
                  "other; reviewers judge as if AI will make the whole drama, so effects and big casts cost no points. Both "
                  "reviewers (Opus and GPT) put the same three skills on top: Tomsawyerhu/Chinese-WebNovel-Skill, "
                  "lingfengQAQ/webnovel-writer and Hao0321/ai-short-drama; the no-skill control placed 9th of 12 with both.",
                  f"- [Round one: script-writing skills on an open brief]({abs_url('/evals/')}#round-1): a one-line brief "
                  "(a vertical short drama, 60 episodes of 1-2 minutes, no genre or plot) given to 10 script-writing skills and a "
                  "no-skill control, three runs each with the same model (Claude Code, claude-opus-5-5), compared blind with the "
                  "control, judged as if AI will make the whole drama. Both reviewers found four skills beating the control in all "
                  "three runs on both scripts and outlines: zenstory-ai/drama-skills, Shanyin-ai/shanyin-screenwriting-master, "
                  "jtydhr88/screenwriting-skills and adoria111/emma-screenwriting-skills. Skills changed which kind of story got "
                  "written, but the model's default names "
                  "(a character called Xiaoman in 15 of 33 drafts) appeared regardless of skill.",
                  f"- Evaluation runner, judging scripts, and premises: {REPO_URL}/tree/main/evals"]
        lines += ["", "## Optional", f"- [Full data as JSON]({BASE}/data.json)", f"- [GitHub source]({REPO_URL})", ""]
        (DIST / "llms.txt").write_text("\n".join(lines), encoding="utf-8")

    def sitemap(self) -> None:
        rows = [(lastmod, f"<url><loc>{abs_url(path)}</loc><lastmod>{lastmod}</lastmod></url>")
                for path, lastmod in self.pages]
        index = []
        for i in range(0, len(rows), SITEMAP_MAX):
            chunk = rows[i:i + SITEMAP_MAX]
            name = f"sitemap-{i // SITEMAP_MAX + 1}.xml"
            (DIST / name).write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                + "\n".join(r for _, r in chunk) + "\n</urlset>\n", encoding="utf-8")
            index.append(f"<sitemap><loc>{BASE}/{name}</loc><lastmod>{max(m for m, _ in chunk)}</lastmod></sitemap>")
        (DIST / "sitemap.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(index) + "\n</sitemapindex>\n", encoding="utf-8")
        if SITE.get("indexnow_key"):
            (DIST / f"{SITE['indexnow_key']}.txt").write_text(SITE["indexnow_key"], encoding="utf-8")
        (DIST / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {BASE}/sitemap.xml\n", encoding="utf-8")

    def build(self) -> None:
        if DIST.exists():
            shutil.rmtree(DIST)
        shutil.copytree(WEB / "static", DIST / "static")
        shutil.copy(WEB / "_headers", DIST / "_headers")
        shutil.copy(WEB / "_routes.json", DIST / "_routes.json")  # Functions middleware runs on HTML pages only
        d = self.d
        self.home()
        self.stage_index()
        for k, st in d.taxonomy["stages"].items():
            self.stage(k, st)
        self.model_index()
        for k, label in d.taxonomy["models"].items():
            self.model(k, label)
        self.type_index()
        for k, g in d.groups.items():
            self.type_page(k, g)
        self.packs()
        for s in d.skills:
            self.repo(s)
        self.guides_index()
        for slug in GUIDES:
            self.content(f"guides/{slug}", [("Guides", "/guides/")])
        self.content("glossary", [])
        self.content("evals", [])
        self.content("about", [])
        for s in d.samples:
            self.sample(s)
        build_evals.build(self, ROUNDS, REPO_URL, repo_path, display_name)
        self.not_found()
        self.data_json()
        self.llms()
        self.sitemap()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--serve", action="store_true", help="Start a local preview server at http://localhost:8000 after building")
    args = ap.parse_args()
    site = Site(Data())
    site.build()
    n = sum(1 for _ in DIST.rglob("index.html"))
    print(f"Built {DIST.relative_to(ROOT)}: {n} pages.")
    if args.serve:
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=DIST)
        print("Preview: http://localhost:8000")
        http.server.ThreadingHTTPServer(("127.0.0.1", 8000), handler).serve_forever()


if __name__ == "__main__":
    main()
