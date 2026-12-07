#!/usr/bin/env python3
"""Benchmark statistics: win-tie-loss records, judge diagnostics (swap consistency, position bias, length bias,
quote verification), inter-judge agreement, and story-cluster agreement.

Used by both the site generator and evals/verify.py so published numbers are always recomputed live from
evals/runs/<round>/. Can also be run directly to print all stats for a round:
  python evals/stats.py 001-open-brief

Uses Python standard library only.
"""
from __future__ import annotations

import json
import math
import re
import sys
import tomllib
from collections import Counter
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import judge  # noqa: E402

EVALS = Path(__file__).resolve().parent
JUDGES = {"opus": ("duels.jsonl", "clusters.json"), "gpt": ("duels-gpt.jsonl", "clusters-gpt.json")}
QUOTE = re.compile(r'\u201c([^\u201d]+)\u201d|"([^"]+)"')
ELLIPSIS = re.compile(r"\.{3}|…+")
SPACE = re.compile(r"\s+")


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score confidence interval for a binomial proportion; stays within [0, 1] even for tiny n."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    mid = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, mid - half), min(1.0, mid + half)


def kappa(a: list[str], b: list[str]) -> float:
    """Cohen's kappa: inter-judge agreement adjusted for chance (1 = perfect agreement, 0 = chance)."""
    n = len(a)
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in ca) / (n * n)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def ari(x: dict[str, int], y: dict[str, int]) -> float:
    """Adjusted Rand Index comparing two clusterings (1 = identical, 0 = random). x and y map code -> group_id."""
    items = sorted(x)
    pairs = lambda n: n * (n - 1) // 2  # noqa: E731
    table = Counter((x[i], y[i]) for i in items)
    sum_ij = sum(pairs(v) for v in table.values())
    sum_a = sum(pairs(v) for v in Counter(x[i] for i in items).values())
    sum_b = sum(pairs(v) for v in Counter(y[i] for i in items).values())
    expected = sum_a * sum_b / pairs(len(items))
    top = (sum_a + sum_b) / 2
    return 1.0 if top == expected else (sum_ij - expected) / (top - expected)


class Round:
    """All benchmark data for a single round, loaded from evals/runs/<round>/."""

    def __init__(self, premise: str) -> None:
        self.premise = premise
        self.dir = EVALS / "runs" / premise
        self.key: dict[str, str] = json.loads((self.dir / "blind_key.json").read_text(encoding="utf-8"))
        self.code_of = {v: k for k, v in self.key.items()}
        self.sp = judge.spec(premise)
        self.roster = tomllib.loads((self.dir / "contestants.toml").read_text(encoding="utf-8"))
        self.runs_per = self.roster.get("runs", 1)
        cards = self.dir / "cards.jsonl"  # Round 3 shares one story, so no story cards are extracted
        self.cards = [json.loads(l) for l in cards.open(encoding="utf-8")] if cards.exists() else []
        self.duels: dict[str, list[dict]] = {}
        self.groups: dict[str, list[dict]] = {}
        for j, (duels, clusters) in JUDGES.items():
            if (self.dir / duels).exists():
                self.duels[j] = [json.loads(l) for l in (self.dir / duels).open(encoding="utf-8")]
            if (self.dir / clusters).exists():
                self.groups[j] = json.loads((self.dir / clusters).read_text(encoding="utf-8"))["groups"]
        self.slugs = [c["repo"].replace("/", "__") for c in self.roster["contestants"] if c["repo"] != "baseline"]
        self._packets: dict[tuple[str, str], str] = {}

    # ── Packets ──

    def packet(self, code: str, track: str) -> str:
        """Exact blind packet shown to judges, identical to what judge.py builds."""
        if (code, track) not in self._packets:
            self._packets[code, track] = judge.packet(self.dir, code, self.sp.tracks[track], self.sp.parts,
                                                       getattr(self.sp, "bare", False))
        return self._packets[code, track]

    def prompt(self, track: str, a: str, b: str) -> str:
        return judge.duel_prompt(self.dir, track, a, b, self.sp)

    # ── Outcomes ──

    @property
    def all_pairs(self) -> bool:
        """True if this round is full round-robin across all contestants; False if skill-vs-baseline only."""
        return self.sp.pairing == "all"

    def pairs(self, j: str) -> dict[tuple[str, str, str], list[tuple[dict, str]]]:
        """For each pair (track, first_run, second_run), return the two order-swapped duels converted to
        first_run's perspective ('W' / 'T' / 'L'). In baseline rounds, first_run is the skill and second_run is
        baseline; in round-robin rounds, runs are ordered lexicographically."""
        out: dict[tuple[str, str, str], list[tuple[dict, str]]] = {}
        for d in self.duels.get(j, []):
            a, b = d["a_run"], d["b_run"]
            if self.all_pairs:
                x, y = sorted((a, b))
            else:
                x, y = (a, b) if not a.startswith("baseline.") else (b, a)
            side = "A" if x == a else "B"
            v = "W" if d["winner"] == side else "T" if d["winner"] == "tie" else "L"
            out.setdefault((d["track"], x, y), []).append((d, v))
        return out

    def verdicts(self, j: str) -> dict[tuple[str, str], list[tuple[dict, str]]]:
        """Baseline rounds: for each (track, skill_run), return the two duels from the skill's perspective ('W'/'T'/'L')."""
        return {(t, x): v for (t, x, _), v in self.pairs(j).items()}

    def pair_outcomes(self, j: str) -> dict[tuple[str, str, str], str]:
        """First contestant wins only if both A/B orders award it the win; loses if both favor the opponent; else tie."""
        out = {}
        for k, pair in self.pairs(j).items():
            vs = [v for _, v in pair]
            out[k] = "W" if all(v == "W" for v in vs) else "L" if all(v == "L" for v in vs) else "T"
        return out

    def outcomes(self, j: str) -> dict[tuple[str, str], str]:
        """Baseline rounds: skill wins only if both orders pick it, loses if both pick baseline, else tie."""
        return {(t, x): o for (t, x, _), o in self.pair_outcomes(j).items()}

    def record(self, j: str) -> dict[tuple[str, str], list[int]]:
        """Win-tie-loss counts per contestant and track. Includes baseline in round-robin rounds."""
        out: dict[tuple[str, str], list[int]] = {}
        flip = {"W": "L", "L": "W", "T": "T"}
        for (track, x, y), o in self.pair_outcomes(j).items():
            for run, res in ((x, o), (y, flip[o])):
                if run.startswith("baseline.") and not self.all_pairs:
                    continue
                r = out.setdefault((run.rsplit(".", 1)[0], track), [0, 0, 0])
                r["WTL".index(res)] += 1
        return out

    def head_to_head(self, j: str, track: str) -> dict[tuple[str, str], list[int]]:
        """Round-robin rounds: win-tie-loss record between every pair of contestants in both directions."""
        out: dict[tuple[str, str], list[int]] = {}
        flip = {"W": "L", "L": "W", "T": "T"}
        for (t, x, y), o in self.pair_outcomes(j).items():
            if t != track:
                continue
            sx, sy = x.rsplit(".", 1)[0], y.rsplit(".", 1)[0]
            out.setdefault((sx, sy), [0, 0, 0])["WTL".index(o)] += 1
            out.setdefault((sy, sx), [0, 0, 0])["WTL".index(flip[o])] += 1
        return out

    def standings(self, j: str, track: str) -> list[tuple[str, list[int], float]]:
        """Round-robin leaderboard: 1 point per win, 0.5 per tie; sorted by points, then wins, then slug."""
        rec = self.record(j)
        rows = [(s, rec.get((s, track), [0, 0, 0])) for s in ["baseline"] + self.slugs]
        rows = [(s, r, r[0] + r[1] / 2) for s, r in rows]
        return sorted(rows, key=lambda x: (-x[2], -x[1][0], x[0]))

    def disputed(self) -> set[tuple]:
        """Pairs where the primary (opus) and secondary (gpt) judges reached different final outcomes."""
        if "gpt" not in self.duels:
            return set()
        f = self.pair_outcomes if self.all_pairs else self.outcomes
        a, b = f("opus"), f("gpt")
        return {k for k in a if k in b and a[k] != b[k]}

    # ── Judge diagnostics ──

    def consistency(self, j: str, track: str | None = None) -> dict:
        """Swap consistency: whether the judge's verdict holds when A and B are swapped."""
        c = Counter()
        for (t, _, _), pair in self.pairs(j).items():
            if track and t != track:
                continue
            vs = sorted(v for _, v in pair)
            c["same" if vs[0] == vs[1] else "flip" if vs == ["L", "W"] else "half"] += 1
        c["pairs"] = sum(c.values())
        return dict(c)

    def position(self, j: str, track: str | None = None) -> Counter:
        """Counts of A, B, and tie winners. An unbiased judge should split A and B roughly evenly."""
        return Counter(d["winner"] for d in self.duels.get(j, []) if not track or d["track"] == track)

    def dims(self, j: str, track: str) -> dict[str, dict[str, list[int]]]:
        """Per-dimension win-tie-loss counts for each contestant (each swapped order counted once)."""
        out: dict[str, dict[str, list[int]]] = {}
        for d in self.duels.get(j, []):
            if d["track"] != track:
                continue
            for side, run in (("A", d["a_run"]), ("B", d["b_run"])):
                for dim, v in d.get("dims", {}).items():
                    r = out.setdefault(run.rsplit(".", 1)[0], {}).setdefault(dim, [0, 0, 0])
                    r[0 if v == side else 1 if v == "tie" else 2] += 1
        return out

    def length(self, j: str, track: str | None = None) -> dict:
        """Among decisive duels, how often the longer packet won."""
        longer = total = 0
        for d in self.duels.get(j, []):
            if d["winner"] == "tie" or (track and d["track"] != track):
                continue
            la, lb = len(self.packet(d["a"], d["track"])), len(self.packet(d["b"], d["track"]))
            if la == lb:
                continue
            total += 1
            longer += (d["winner"] == "A") == (la > lb)
        return {"longer": longer, "decided": total}

    def quotes(self, j: str) -> dict:
        """Check whether quoted excerpts in judge rationales appear verbatim in either packet (ignoring whitespace,
        splitting around ellipses). Strict literal match: altered punctuation or table formatting counts as a miss,
        so this is a conservative lower bound."""
        found = total = 0
        misses = []
        for d in self.duels.get(j, []):
            text = SPACE.sub("", self.packet(d["a"], d["track"]) + self.packet(d["b"], d["track"]))
            for m in QUOTE.finditer(d["reason"]):
                q = SPACE.sub("", next(g for g in m.groups() if g))
                bits = [b for b in ELLIPSIS.split(q) if len(b) >= 2]
                if len(q) < 4 or not bits:
                    continue
                total += 1
                if all(b in text for b in bits):
                    found += 1
                else:
                    misses.append((d, q))
        return {"found": found, "total": total, "misses": misses}

    def agreement(self) -> dict:
        """Inter-judge agreement across individual calls, per dimension, and final pair outcomes."""
        if "gpt" not in self.duels:
            return {}
        g = {(d["track"], d["a"], d["b"]): d for d in self.duels["gpt"]}
        both = [(d, g[d["track"], d["a"], d["b"]]) for d in self.duels["opus"] if (d["track"], d["a"], d["b"]) in g]
        dims = Counter()
        dims_n = Counter()
        for o, p in both:
            for k, v in o.get("dims", {}).items():
                dims_n[k] += 1
                dims[k] += v == p.get("dims", {}).get(k)
        f = self.pair_outcomes if self.all_pairs else self.outcomes
        oa, ga = f("opus"), f("gpt")
        keys = [k for k in oa if k in ga]
        return {"calls": len(both), "same": sum(o["winner"] == p["winner"] for o, p in both),
                "kappa": kappa([o["winner"] for o, _ in both], [p["winner"] for _, p in both]),
                "dims": {k: (dims[k], dims_n[k]) for k in dims_n},
                "pairs": len(keys), "pairs_same": sum(oa[k] == ga[k] for k in keys),
                "pairs_kappa": kappa([oa[k] for k in keys], [ga[k] for k in keys]) if keys else 0.0}

    # ── Story clustering ──

    def group_of(self, j: str) -> dict[str, int]:
        return {c: i for i, g in enumerate(self.groups[j]) for c in g["codes"]}

    def same_type(self, j: str) -> dict:
        """Rate at which runs from the same contestant fall into the same story archetype vs. across contestants."""
        gid = self.group_of(j)
        within = between = within_n = between_n = 0
        for a, b in combinations(sorted(gid), 2):
            same = gid[a] == gid[b]
            if self.key[a].rsplit(".", 1)[0] == self.key[b].rsplit(".", 1)[0]:
                within_n += 1
                within += same
            else:
                between_n += 1
                between += same
        return {"groups": len(self.groups[j]), "within": within, "within_n": within_n,
                "between": between, "between_n": between_n}

    def collisions(self, j: str) -> dict[str, dict]:
        """Concept collisions: how many of a contestant's runs share a story archetype with another contestant
        (including baseline), and how many collide specifically with baseline."""
        gid = self.group_of(j)
        members: dict[int, set[str]] = {}
        for code, g in gid.items():
            members.setdefault(g, set()).add(self.key[code].rsplit(".", 1)[0])
        out: dict[str, dict] = {}
        for code, g in gid.items():
            s = self.key[code].rsplit(".", 1)[0]
            r = out.setdefault(s, {"runs": 0, "shared": 0, "with_baseline": 0})
            r["runs"] += 1
            others = members[g] - {s}
            r["shared"] += bool(others)
            r["with_baseline"] += "baseline" in others
        return out

    def cluster_agreement(self) -> float | None:
        if "gpt" not in self.groups:
            return None
        return ari(self.group_of("opus"), self.group_of("gpt"))

    # ── Model default tendencies in story cards ──

    def name_count(self, name: str) -> tuple[int, int]:
        """Number of runs whose story-card character list contains `name`, and number of distinct contestants."""
        codes = [c["code"] for c in self.cards if any(name in n for n in c["names"])]
        return len(codes), len({self.key[c].rsplit(".", 1)[0] for c in codes})

    def paywalls(self) -> Counter:
        return Counter(c["first_paywall_episode"] for c in self.cards)

    def mentions(self, word: str) -> tuple[int, int]:
        """Number of runs whose story card fields mention `word`, and number of distinct contestants."""
        codes = [c["code"] for c in self.cards
                 if any(word in str(v) for k, v in c.items() if k not in ("code", "code_run", "_cost_usd"))]
        return len(codes), len({self.key[c].rsplit(".", 1)[0] for c in codes})

    def surnames(self) -> Counter:
        """Leading name token from each story card's 'protagonist' field."""
        return Counter(c["protagonist"].strip().split()[0].rstrip(",.;:") for c in self.cards if c["protagonist"].strip())


def pct(k: int, n: int) -> str:
    """Format percentage; keep one decimal place below 10%."""
    if not n:
        return "—"
    return f"{k / n:.1%}" if 0 < k / n < 0.1 else f"{k / n:.0%}"


def main() -> None:
    r = Round(sys.argv[1] if len(sys.argv) > 1 else "001-open-brief")
    if r.all_pairs:
        return main_all_pairs(r)
    for j in r.duels:
        print(f"== Judge {j}")
        rec = r.record(j)
        for s in r.slugs:
            print(f"  {s:55} script {'-'.join(map(str, rec.get((s, 'script'), [0, 0, 0])))}"
                  f"  outline {'-'.join(map(str, rec.get((s, 'outline'), [0, 0, 0])))}")
        for t in r.sp.tracks:
            c, p, ln = r.consistency(j, t), r.position(j, t), r.length(j, t)
            print(f"  {t}: swap-consistent {c.get('same', 0)}/{c['pairs']}, A {p['A']} B {p['B']} tie {p['tie']}, "
                  f"longer won {ln['longer']}/{ln['decided']}")
        q = r.quotes(j)
        print(f"  Quotes verified {q['found']}/{q['total']} ({pct(q['found'], q['total'])})")
    a = r.agreement()
    if a:
        print(f"== Inter-judge: call agreement {a['same']}/{a['calls']}, kappa {a['kappa']:.2f}; "
              f"pair agreement {a['pairs_same']}/{a['pairs']}, kappa {a['pairs_kappa']:.2f}; disputed {len(r.disputed())} pairs")
    for j in r.groups:
        s = r.same_type(j)
        print(f"== Story clusters {j}: {s['groups']} groups; within-contestant {s['within']}/{s['within_n']}, "
              f"between-contestant {s['between']}/{s['between_n']}")
    if r.cluster_agreement() is not None:
        print(f"   Cluster Adjusted Rand Index: {r.cluster_agreement():.2f}")
    top_names = Counter(n for c in r.cards for n in c["names"]).most_common(5)
    print(f"== Top character names {top_names}, first paywall episode {dict(r.paywalls())}")


def main_all_pairs(r: Round) -> None:
    """Round-robin stats: leaderboard, judge diagnostics, inter-judge agreement, clustering, and collisions."""
    for j in r.duels:
        print(f"== Judge {j}")
        for t in r.sp.tracks:
            for s, rec, pts in r.standings(j, t):
                print(f"  {s:55} {t} {'-'.join(map(str, rec))}  pts {pts:g}")
            c, p, ln = r.consistency(j, t), r.position(j, t), r.length(j, t)
            print(f"  {t}: swap-consistent {c.get('same', 0)}/{c['pairs']}, A {p['A']} B {p['B']} tie {p['tie']}, "
                  f"longer won {ln['longer']}/{ln['decided']}")
        q = r.quotes(j)
        print(f"  Quotes verified {q['found']}/{q['total']} ({pct(q['found'], q['total'])})")
        for t in r.sp.tracks:
            print("  Per-dimension (W-T-L, counting each swapped order):")
            for s, row in sorted(r.dims(j, t).items()):
                print(f"   {s:55} " + "  ".join(f"{k} {'-'.join(map(str, v))}" for k, v in row.items()))
    a = r.agreement()
    if a:
        print(f"== Inter-judge: call agreement {a['same']}/{a['calls']}, kappa {a['kappa']:.2f}; "
              f"pair agreement {a['pairs_same']}/{a['pairs']}, kappa {a['pairs_kappa']:.2f}; disputed {len(r.disputed())} pairs")
    for j in r.groups:
        s = r.same_type(j)
        print(f"== Story clusters {j}: {s['groups']} groups; within-contestant {s['within']}/{s['within_n']}, "
              f"between-contestant {s['between']}/{s['between_n']}")
        for slug, c in sorted(r.collisions(j).items()):
            print(f"   {slug:55} collisions {c['shared']}/{c['runs']}, with baseline {c['with_baseline']}")
    if r.cluster_agreement() is not None:
        print(f"   Cluster Adjusted Rand Index: {r.cluster_agreement():.2f}")
    if not r.cards:
        return
    print("== Top protagonist names: " + ", ".join(f"{k} ({v})" for k, v in r.surnames().most_common(5))
          + f" (total {len(r.cards)})")
    for n in ("Yan", "Zhou Yan", "He"):
        k, who = r.name_count(n)
        print(f"   Name contains '{n}': {k} entries across {who} contestants (incl. baseline)")
    k, who = r.mentions("ledger")
    print(f"== Story cards mentioning 'ledger': {k} entries across {who} contestants (incl. baseline)")


if __name__ == "__main__":
    main()
