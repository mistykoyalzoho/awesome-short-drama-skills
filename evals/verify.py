#!/usr/bin/env python3
"""Verify published benchmark data for a round: check file integrity, rebuild judge prompts, and recompute stats.

Usage (from the repository root):
  python evals/verify.py 001-open-brief           # verify
  python evals/verify.py 001-open-brief --write   # regenerate MANIFEST.sha256 after finalizing round data

Performs three checks:
  1. Verifies every SHA-256 checksum in evals/runs/<round>/MANIFEST.sha256 and flags unlisted files.
     The manifest uses standard sha256sum format, so `shasum -a 256 -c MANIFEST.sha256` inside the round
     directory also works.
  2. Rebuilds every judge prompt from the blind packets using judge.py and compares its SHA-256 against the
     recorded fingerprint (for both judges on pairwise duels, and GPT on Round 1 clustering).
     Also verifies the Round 3 no-truncation-note control (judge-raw-nonote/) by stripping the trailing
     truncation notice and preceding blank line from truncated packets before rebuilding.
  3. Recomputes and prints all benchmark statistics via stats.py for cross-checking against published pages.
Uses Python standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import judge  # noqa: E402
import stats  # noqa: E402

MANIFEST = "MANIFEST.sha256"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def files(base: Path) -> list[Path]:
    return sorted(p for p in base.rglob("*") if p.is_file() and p.name != MANIFEST and p.name != ".DS_Store")


def check_manifest(base: Path) -> int:
    listed = {}
    for line in (base / MANIFEST).read_text(encoding="utf-8").splitlines():
        digest, rel = line.split("  ", 1)
        listed[rel] = digest
    bad = 0
    for rel, digest in listed.items():
        p = base / rel
        if not p.exists():
            print(f"  Missing file: {rel}")
            bad += 1
        elif sha(p) != digest:
            print(f"  Checksum mismatch: {rel}")
            bad += 1
    extra = [str(p.relative_to(base)) for p in files(base) if str(p.relative_to(base)) not in listed]
    for rel in extra:
        print(f"  Unlisted file: {rel}")
    print(f"1. Manifest: {len(listed)} files listed, {bad} mismatched/missing, {len(extra)} unlisted")
    return bad + len(extra)


def nonote_view(base: Path, sp) -> Path:
    """Create a temporary blind-packet view with the trailing truncation notice (and blank line before it) stripped."""
    tmp = Path(tempfile.mkdtemp())
    (tmp / "blind").mkdir()
    note = "\n\n" + judge.CLIP_NOTE.format(sp.max_chars) + "\n"
    for p in (base / "blind").glob("*.md"):
        t = p.read_text(encoding="utf-8")
        (tmp / "blind" / p.name).write_text(t[: -len(note)] + "\n" if t.endswith(note) else t, encoding="utf-8")
    return tmp


def check_prompts(base: Path) -> int:
    sp = judge.spec(base.name)
    problems = 0
    for raw_dir, work, what in (("judge-raw", base, ""), ("judge-raw-nonote", None, " (no-note control)")):
        if not (base / raw_dir).is_dir():
            continue
        work = work or nonote_view(base, sp)
        for j, label in (("opus", "Opus"), ("gpt", "GPT")):
            if not (base / raw_dir / j).is_dir():
                continue
            raw = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (base / raw_dir / j).glob("*.json")}
            ok = bad = 0
            for cid, rec in sorted(raw.items()):
                if cid == "cluster":
                    prompt = judge.cluster_prompt(judge.cluster_rows(base, sp.seed), sp)
                else:
                    _, track, a, b = cid.split(".")
                    prompt = judge.duel_prompt(work, track, a, b, sp)
                if hashlib.sha256(prompt.encode("utf-8")).hexdigest() == rec["prompt_sha256"]:
                    ok += 1
                else:
                    bad += 1
                    print(f"  Rebuilt prompt mismatch: {raw_dir} {j} {cid}")
            print(f"2. Judge prompts{what}: rebuilt {ok + bad} {label} calls, {ok} matched recorded fingerprints")
            problems += bad
    return problems


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("premise")
    ap.add_argument("--write", action="store_true", help="Regenerate MANIFEST.sha256")
    args = ap.parse_args()
    base = Path(__file__).resolve().parent / "runs" / args.premise
    if args.write:
        lines = [f"{sha(p)}  {p.relative_to(base)}" for p in files(base)]
        (base / MANIFEST).write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"Wrote {base / MANIFEST}: {len(lines)} files")
        return
    problems = check_manifest(base) + check_prompts(base)
    print("3. Recomputed statistics:")
    sys.argv = [sys.argv[0], args.premise]
    stats.main()
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
