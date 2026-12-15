"""Fit the routing policy from tournament data — the project's actual output.

SPEC 7 is explicit that the deliverable is **not** "recipe N wins". It is a
policy: the decision boundary at which each architecture becomes optimal. Every
threshold in it is fitted from measured cells, never hand-tuned, because a
hand-tuned threshold is an opinion wearing a number's clothes.

The fit is SUPERVISED and it can only be done afterwards. Once every arm has run
every task we know, for each task, which arm actually solved it most cheaply --
the ORACLE choice. Routing quality then becomes a measurement (how often does the
policy pick the oracle's arm?) instead of an assertion.

Two properties the policy must have, both of which cost accuracy and are worth it:

  * It may only use features knowable BEFORE the task runs -- domain, prompt
    length, whether the workspace has a test suite. Fitting on outcome features
    would produce a policy that cannot be executed.
  * It must degrade to a named default when no arm succeeded on a task type.
    A policy that silently routes an unsolvable class to its cheapest arm looks
    efficient and is useless.
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from farm import config  # noqa: E402

#: Cost of an arm on a task, for choosing between arms that BOTH succeeded.
#: Wall-clock and VRAM in one number, weighted so a 2x slower arm and a 2x
#: fatter arm are penalised equally -- neither dominates the routing decision.
def cost_of(row: dict) -> float:
    wall = float(row.get("wall_s") or 0.0)
    vram_gib = float(row.get("vram_peak_mib") or 0) / 1024.0
    toks = float(row.get("output_tokens") or 0) / 1000.0
    return wall + 10.0 * vram_gib + 2.0 * toks


@dataclass
class DomainRule:
    domain: str
    arm: str | None
    n_tasks: int
    solved_tasks: int
    mean_cost: float | None
    runners_up: list[str] = field(default_factory=list)
    confidence: str = ""
    reason: str = ""


@dataclass
class Policy:
    rules: list[DomainRule]
    default_arm: str | None
    escalate_when: dict
    oracle_accuracy: float | None
    n_tasks_with_a_winner: int
    n_tasks_unsolved: int
    unsolved_tasks: list[str]
    provenance: dict


def _canonical(rows: list[dict]) -> list[dict]:
    from farm.bench.report import reclassify_context, select_canonical
    reclassify_context(rows)
    canon, _ = select_canonical(rows)
    return [r for r in canon if r.get("status") == "done"]


def oracle_per_task(rows: list[dict]) -> dict[str, dict]:
    """For each task: the cheapest arm that actually SOLVED it.

    Successes only -- an arm with high partial credit did not do the job, and a
    policy trained on partial credit routes work to arms that nearly finish."""
    # NEWEST BUILD PER (task, arm), like `fit_default_plus_exceptions`. Without
    # it this function credits a task to whichever build happened to solve it,
    # which is a MAXIMUM OVER NOISE against §0's 31% cross-build flip rate --
    # SPEC 173 established that the resulting 28/30 must not be quoted. It was
    # nevertheless being written, uncaveated, into `results/routing_policy.json`
    # as `n_tasks_unsolved: 2` (against the deployed fit's 6), and `li ask` read
    # that artifact and told the operator there were two unsolved tasks.
    #
    # Two functions computing "the oracle" and disagreeing is the one-fact-two-
    # implementations defect (§147).
    #
    # SPEC 443: AND THE COMMENT THAT USED TO SIT HERE SAID "They now resolve
    # identically" -- true when written, false the moment §424 replaced the
    # last-row-by-timestamp rule with build-then-common-depth resolution in
    # `resolve_by_task`. §424 fixed one caller, §425 fixed the selector beside
    # it, and this THIRD implementation was left behind: the audit caught it as
    # the per-domain oracle reading 28 against the DPE's 29, and the unsolved
    # count 2 against 1. A hand-maintained promise of sameness, for the fourth
    # time. It CALLS the shared resolution now, so the promise is structural.
    by_task, _bc, _rc, _cd = resolve_by_task(rows, deployed_only=True)
    rows = [r for _t, _arms in by_task.items() for r in _arms.values()]

    best: dict[str, dict] = {}
    for r in rows:
        if not r.get("success"):
            continue
        t = r["task"]
        c = cost_of(r)
        if t not in best or c < best[t]["cost"]:
            best[t] = {"arm": str(r["arm"]), "cost": c, "domain": r.get("domain"),
                       "wall_s": r.get("wall_s"), "vram": r.get("vram_peak_mib")}
    return best


@dataclass
class DefaultPlusExceptions:
    """The policy shape the data actually supports (SPEC 70.2).

    Per-domain rules assume a domain is homogeneous. It is not: on `operations`,
    one task is solved only by `5-TDR` and another only by the default. Measured
    headroom for perfect routing over the best constant policy is **2 of 12
    tasks**, so a router that dispatches everything is doing 12 decisions' work
    to change 2 outcomes.

    Default plus exceptions encodes the same information with far less machinery:
    one strong arm handles everything, and named cases route away from it. It is
    also honest about its own reach -- an exception list states exactly which
    tasks it covers, where a domain rule implies coverage it has not earned.
    """
    default_arm: str | None
    default_solves: int
    n_tasks: int
    exceptions: list[dict] = field(default_factory=list)
    unsolved: list[str] = field(default_factory=list)
    oracle_solves: int = 0

    @property
    def headroom(self) -> int:
        return self.oracle_solves - self.default_solves


def resolve_by_task(rows: list[dict], deployed_only: bool = True):
    """One row per (task, arm), resolved across builds AND repeats.

    SPEC 424: this used to exist TWICE -- here, and hand-copied into
    `scripts/route_cv.py` under a docstring promising it was "the same
    resolution `fit_default_plus_exceptions` uses, so CV and the published
    policy are scored on identical inputs". A promise of sameness, maintained by
    hand. The moment this side changed, the CV kept the old rule and its
    "default-only" arm was fitted by a different definition of solved than the
    "default + exceptions" arm it was being compared against -- so the published
    **+3 exception lift** was the gap between two copies of one function, on a
    comparison whose own explanatory sentence says exceptions can never fire on
    a held-out task. Extracted so the promise is structural.

    Returns (by_task, build_conflicts, repeat_conflicts, common_depth).
    """
    rows = _canonical(rows)
    if deployed_only:
        legacy = {"coder-7b", "qwen3-4b"}
        rows = [r for r in rows if not (set(r.get("models") or ()) & legacy)]
    competitors = [r for r in rows if not str(r.get("arm", "")).startswith("base-")]
    by_task: dict[str, dict[str, dict]] = defaultdict(dict)
    build_conflicts: list[dict] = []
    repeat_conflicts: list[dict] = []
    _seen: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in competitors:
        _seen[(r["task"], str(r["arm"]))].append(r)
    # BUILDS   -- a changed harness is a changed experiment (SPEC 30.1): the
    #             newest build wins outright, older builds do not vote.
    # REPEATS  -- repeats of one cell at one build are SAMPLES of one quantity,
    #             so they are aggregated by strict majority. A tie is not a
    #             solve: an arm that works half the time has solved nothing a
    #             router could rely on.
    # `by_task[task][arm] = rs[-1]` was written for the first axis and silently
    # became the rule for the second, because `select_canonical` keys on
    # `repeat` too. Once §421's depth run began appending repeats, "newest row"
    # meant "LAST REPEAT" -- on a suite where repeated cells disagree 12% of the
    # time, each extra repeat REPLACED an arm's verdict instead of accumulating
    # it, and the fitted default moved 25 -> 5-TDR on data added to make the
    # answer more reliable.
    _depth: dict[tuple[str, str], int] = {}
    for (task, a), rs in _seen.items():
        _nb0 = str(max(rs, key=lambda x: str(x.get("ts") or "")).get(
            "harness_git_sha_or_hash"))
        _depth[(task, a)] = sum(
            1 for x in rs if str(x.get("harness_git_sha_or_hash")) == _nb0)
    # AND MAJORITY ALONE IS NOT ENOUGH, because the depths are UNEQUAL. A strict
    # majority sets a different bar at every n -- 1 of 1, 2 of 2, 2 of 3 -- so a
    # fit over whatever repeats each arm happens to own compares SCHEDULES, not
    # arms. Measured: arm 25 (mostly n=2, n=3) fell to 15 task-solves while
    # `5-TDR` (mostly n=1) read 17, and every one of arm 25's losses was a cell
    # it had won once and lost once. So the fit runs at the COMMON DEPTH -- the
    # repeats EVERY competitor has for that task. k=1 reproduces the pre-depth
    # fit exactly, so a half-finished pass cannot move the default by ORDERING,
    # which is what §421 staged the depth run in passes to guarantee.
    common: dict[str, int] = {}
    for (task, a), d in _depth.items():
        common[task] = min(common.get(task, d), d)
    for (task, a), rs in _seen.items():
        rs.sort(key=lambda x: str(x.get("ts") or ""))
        _nb = str(rs[-1].get("harness_git_sha_or_hash"))
        cur = [x for x in rs if str(x.get("harness_git_sha_or_hash")) == _nb]
        old_rows = [x for x in rs if str(x.get("harness_git_sha_or_hash")) != _nb]
        # OBSERVED instability is measured on EVERY repeat, before the fit
        # truncates to the common depth -- otherwise k=1 would report a
        # perfectly stable field simply because nothing was compared twice.
        if len({bool(x.get("success")) for x in cur}) > 1:
            repeat_conflicts.append({
                "task": task, "arm": a, "repeats": len(cur),
                "successes": sum(1 for x in cur if x.get("success")),
            })
        _k = max(1, min(common.get(task, 1), len(cur)))
        cur = cur[:_k]
        _ok = sum(1 for x in cur if x.get("success"))
        _solved = _ok * 2 > len(cur)
        rep = dict(cur[-1])
        rep["success"] = _solved
        rep["repeats_at_build"] = len(cur)
        rep["repeat_successes"] = _ok
        rep["repeats_available"] = _depth.get((task, a), len(cur))
        by_task[task][a] = rep
        if old_rows and bool(any(x.get("success") for x in old_rows)) != _solved:
            build_conflicts.append({
                "task": task, "arm": a,
                "builds": len({str(x.get("harness_git_sha_or_hash")) for x in rs}),
                "successes": sum(1 for x in rs if x.get("success")),
                "resolved_to": _solved,
            })
    return by_task, build_conflicts, repeat_conflicts, common


#: The share of the suite an arm must have run before it may be the default.
#: An arm that ran three tasks and won them is not a default, it is a small
#: sample. Exported because `scripts/route_cv.py` used to carry its own copy
#: under the comment "same coverage bar as the fit" (SPEC 425).
COVERAGE_BAR = 0.7


def best_constant_arm(by_task: dict, tasks: list):
    """The best single arm over `tasks`, with its solves, coverage and ties.

    SPEC 425: this loop existed twice -- here and in `scripts/route_cv.py`, whose
    copy carried the comment "# same coverage bar as the fit". §424 had just
    finished extracting the RESOLUTION those two files each kept a copy of; the
    SELECTION beside it was left behind, which is the shape of defect this
    project keeps meeting: the fix applied to the instance that failed and not
    to its sibling.

    AND THE TIE-BREAK WAS THE ARM'S NAME. `if s > best` over `sorted(arms)`
    keeps the first name alphabetically, so "the best constant arm" could be
    decided by an arm id whenever two arms solved the same count -- silently,
    with no mark in the output. The order is stated now (solves, then breadth of
    coverage, then arm id) and the tie is REPORTED, because a default resting on
    a coin flip between two arms is a different claim from one that leads.

    Returns (arm, solves, ran, ties) -- `ties` lists every arm at the top score.
    """
    arms = sorted({a for t in tasks for a in by_task[t]})
    scored = []
    for a in arms:
        ran = [t for t in tasks if a in by_task[t]]
        if len(ran) < len(tasks) * COVERAGE_BAR:
            continue
        s = sum(1 for t in ran if by_task[t][a].get("success"))
        scored.append((s, len(ran), a))
    if not scored:
        return None, -1, 0, []
    top = max(s for s, _, _ in scored)
    ties = sorted(a for s, _, a in scored if s == top)
    s, ran, arm = max(scored, key=lambda kv: (kv[0], kv[1], kv[2]))
    return arm, s, ran, ties


def fit_default_plus_exceptions(rows: list[dict], deployed_only: bool = True
                                ) -> DefaultPlusExceptions:
    """Fit the policy on the DEPLOYED slate only.

    A routing policy chooses among arms you will actually run. Fitting it across
    both slates is not merely noisy, it is incoherent: legacy and new rows share
    arm ids, so `by_task[task][arm]` collapses them and whichever was appended
    last wins. That is how the oracle fell from 10 to 9 as data was ADDED --
    legacy rows overwriting new-slate ones and turning solved tasks unsolved.

    The legacy slate is a CONTROL (SPEC 25.2). It answers "how much of this arm's
    score is the fill?"; it is not a deployment candidate, and routing to it would
    mean shipping the models the tournament showed score 0 in 32 paired cells.
    """
    by_task, build_conflicts, repeat_conflicts, _common = resolve_by_task(
        rows, deployed_only=deployed_only)
    tasks = sorted(by_task)
    if not tasks:
        return DefaultPlusExceptions(None, 0, 0)

    best_arm, best, best_ran, _ties = best_constant_arm(by_task, tasks)

    exceptions, unsolved = [], []
    for t in tasks:
        solvers = [a for a, r in by_task[t].items() if r.get("success")]
        if not solvers:
            unsolved.append(t)
            continue
        if best_arm in by_task[t] and by_task[t][best_arm].get("success"):
            continue
        # Cheapest solver, so an exception does not cost more than it saves.
        pick = min((a for a in solvers), key=lambda a: cost_of(by_task[t][a]))
        exceptions.append({
            "task": t, "domain": by_task[t][pick].get("domain"),
            "route_to": pick, "all_solvers": sorted(solvers),
            "default_partial": (by_task[t].get(best_arm) or {}).get("partial"),
            "n": 1,
            "confidence": "SINGLE-TASK -- may be noise" if len(solvers) == 1 else "corroborated",
        })

    oracle = sum(1 for t in tasks if any(r.get("success") for r in by_task[t].values()))
    pol = DefaultPlusExceptions(best_arm, best, len(tasks), exceptions, unsolved, oracle)
    # Attached, not returned in the tuple, so existing callers keep working while
    # the instability is still visible to anyone reporting the policy.
    pol.build_conflicts = build_conflicts  # type: ignore[attr-defined]
    # §424: reported separately, because they are different facts about the arm.
    # A build conflict says the harness changed the answer; a repeat conflict
    # says the arm is unreliable at ONE harness, which is the thing a router has
    # to live with. Pooling them under one name hid the second entirely.
    pol.repeat_conflicts = repeat_conflicts  # type: ignore[attr-defined]
    pol.instability = build_conflicts + repeat_conflicts  # type: ignore[attr-defined]
    # The depth the fit actually ran at, per task, so a reader never has to infer
    # it from the row count -- and so "the default moved" can be separated from
    # "the depth moved".
    pol.common_depth = dict(_common)  # type: ignore[attr-defined]
    # §425: a default that ties is a different claim from one that leads.
    pol.default_ties = list(_ties)  # type: ignore[attr-defined]
    return pol


def fit(rows: list[dict]) -> Policy:
    rows = _canonical(rows)
    by_domain_tasks: dict[str, set] = defaultdict(set)
    for r in rows:
        by_domain_tasks[str(r.get("domain"))].add(r["task"])

    oracle = oracle_per_task(rows)
    rules: list[DomainRule] = []

    for domain, tasks in sorted(by_domain_tasks.items()):
        solved = {t: oracle[t] for t in tasks if t in oracle}
        if not solved:
            rules.append(DomainRule(
                domain=domain, arm=None, n_tasks=len(tasks), solved_tasks=0,
                mean_cost=None, confidence="NONE",
                reason=("no arm solved any task in this domain -- routing here is a guess, "
                        "so the policy escalates instead of pretending")))
            continue
        # Which arm wins this domain most often?  Ties broken by mean cost, so a
        # cheap arm that ties on wins is preferred -- that IS the routing gain.
        wins: dict[str, list[float]] = defaultdict(list)
        for t, o in solved.items():
            wins[o["arm"]].append(o["cost"])
        ranked = sorted(wins.items(), key=lambda kv: (-len(kv[1]), st.mean(kv[1])))
        top, top_costs = ranked[0]
        share = len(top_costs) / len(solved)
        conf = ("STRONG" if share >= 0.6 and len(solved) >= 3 else
                "WEAK" if len(solved) >= 2 else "SINGLE-TASK")
        rules.append(DomainRule(
            domain=domain, arm=top, n_tasks=len(tasks), solved_tasks=len(solved),
            mean_cost=round(st.mean(top_costs), 1),
            runners_up=[a for a, _ in ranked[1:4]],
            confidence=conf,
            reason=(f"wins {len(top_costs)}/{len(solved)} solved tasks in this domain "
                    f"({share:.0%}); ties broken by cost")))

    # Global default: the arm that wins the most tasks overall.
    overall: dict[str, int] = defaultdict(int)
    for o in oracle.values():
        overall[o["arm"]] += 1
    default_arm = max(overall, key=lambda a: overall[a]) if overall else None

    # Supervised accuracy: how often does the fitted policy pick the oracle's arm?
    rule_by_domain = {r.domain: r.arm for r in rules}
    hits = sum(1 for t, o in oracle.items()
               if (rule_by_domain.get(str(o.get("domain"))) or default_arm) == o["arm"])
    acc = round(hits / len(oracle), 4) if oracle else None

    all_tasks = {t for ts in by_domain_tasks.values() for t in ts}
    unsolved = sorted(all_tasks - set(oracle))

    return Policy(
        rules=rules, default_arm=default_arm,
        escalate_when={
            "no_arm_solved_this_domain": True,
            "local_confidence_below": 0.5,
            "after_local_attempts": 2,
            "note": ("Escalation is explicit (SPEC 8.1) and its CAR is only meaningful while the "
                     "cloud is reachable (SPEC 19.2)."),
        },
        oracle_accuracy=acc,
        n_tasks_with_a_winner=len(oracle),
        n_tasks_unsolved=len(unsolved),
        unsolved_tasks=unsolved,
        provenance={
            "cost_function": "wall_s + 10*VRAM_GiB + 2*output_ktok",
            "fitted_on_successes_only": True,
            "features_used": ["domain"],
            "features_deliberately_excluded": [
                "any outcome feature -- a policy fitted on results cannot be executed before the run"
            ],
            "n_rows": len(rows),
        },
    )


def render(p: Policy) -> str:
    L = ["# Fitted routing policy", "",
         "Fitted from measured cells, not hand-tuned (SPEC 7). Every rule states how many tasks it "
         "was fitted on and how confident that makes it.", "",
         f"- tasks with a winning arm: **{p.n_tasks_with_a_winner}**",
         f"- tasks no arm solved: **{p.n_tasks_unsolved}**"
         + (f" — `{'`, `'.join(p.unsolved_tasks)}`" if p.unsolved_tasks else ""),
         f"- default arm: **{p.default_arm or '— (nothing succeeded)'}**",
         f"- oracle agreement: **{f'{p.oracle_accuracy:.0%}' if p.oracle_accuracy is not None else '—'}**"
         "  _(how often the policy picks the arm that actually won)_", "",
         "| domain | route to | confidence | solved | fitted on | runners-up |",
         "|---|---|---|---|---|---|"]
    for r in p.rules:
        L.append(f"| `{r.domain}` | **{r.arm or 'ESCALATE'}** | {r.confidence} | "
                 f"{r.solved_tasks}/{r.n_tasks} | {r.reason} | "
                 f"{', '.join(r.runners_up) or '—'} |")
    L += ["", "## Escalation", "",
          "```", json.dumps(p.escalate_when, indent=2), "```", "",
          "## Honest limits", "",
          "- `SINGLE-TASK` and `WEAK` rules are fitted on 1-2 tasks. They are placeholders that "
          "name a candidate, not decisions.",
          "- A domain no arm solved routes to **ESCALATE**, never to the cheapest local arm — "
          "silently routing an unsolvable class to a cheap arm looks efficient and is useless.",
          "- Only `domain` is used as a feature. Prompt length and test-suite presence are "
          "available and unused until there are enough solved tasks to fit them without overfitting."]
    return "\n".join(L) + "\n"


def render_dpe(p: DefaultPlusExceptions) -> str:
    acc = (p.default_solves + len(p.exceptions)) / p.n_tasks if p.n_tasks else 0.0
    L = ["# Routing policy — default plus exceptions", "",
         "The shape the data supports (SPEC 70.2). Per-domain rules assume a domain is homogeneous; "
         "it is not — on `operations` one task is solved only by `5-TDR` and another only by the "
         "default.", "",
         f"- **default: `{p.default_arm}`** — solves **{p.default_solves}/{p.n_tasks}** unaided",
         f"- oracle (perfect routing): **{p.oracle_solves}/{p.n_tasks}**",
         f"- **headroom: {p.headroom} task(s)** — everything routing can add over the default",
         f"- **oracle agreement: {acc:.0%}**", ""]
    if p.exceptions:
        L += ["## Route away from the default for these", "",
              "| task | domain | route to | confidence | default scored | all solvers |",
              "|---|---|---|---|---|---|"]
        for e in p.exceptions:
            L.append(f"| `{e['task']}` | {e['domain']} | **{e['route_to']}** | {e['confidence']} | "
                     f"{e['default_partial']} | {', '.join(e['all_solvers'])} |")
        L += [""]
    if p.unsolved:
        L += ["## Escalate — no arm solved these", "",
              "\n".join(f"- `{t}`" for t in p.unsolved), "",
              "_Routing these anywhere local is a guess. They go to the cloud ladder, or they are "
              "reported unsolved._", ""]
    L += ["## Honest limits", "",
          "- An exception list states exactly which tasks it covers. A domain rule implies coverage "
          "it has not earned — that is the whole reason for this shape.",
          "- `SINGLE-TASK` exceptions rest on one solver on one task and may be noise.",
          "- Arms with no data cannot appear here, so **headroom is a lower bound** and grows with "
          "coverage.",
          f"- The default was measured on the fill chosen because it wins. The same topology on the "
          "legacy fill scores 0/11 — so this is *default to the simplest topology on a capable "
          "model*, not *default to this arm regardless*."]
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src", nargs="*",
                    default=["results/tournament.jsonl", "results/baselines.jsonl"])
    ap.add_argument("--md", default="results/ROUTING_POLICY.md")
    ap.add_argument("--json", default="results/routing_policy.json")
    args = ap.parse_args()

    rows: list[dict] = []
    for src in args.src:
        p = Path(src)
        if p.exists():
            rows += [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
    if not rows:
        print("no rows", file=sys.stderr)
        return 2

    pol = fit(rows)
    dpe = fit_default_plus_exceptions(rows)
    Path("results/ROUTING_POLICY_DPE.md").write_text(render_dpe(dpe))
    # SPEC 426: `asdict` writes the DATACLASS FIELDS only, so `common_depth`,
    # `default_ties` and `repeat_conflicts` -- attached alongside because they
    # are properties OF the fit rather than parts of the policy -- were dropped
    # on the way to disk. `server/gateway.py` routes off this file: it was being
    # handed a default with no way to tell whether it rested on a tie or on what
    # repeat depth it was fitted. The caveats travel with the artifact now.
    _dpe_j = asdict(dpe)
    _cd = getattr(dpe, "common_depth", {}) or {}
    _dpe_j["fit_common_depth_min"] = min(_cd.values()) if _cd else None
    _dpe_j["fit_common_depth_max"] = max(_cd.values()) if _cd else None
    _dpe_j["default_ties"] = list(getattr(dpe, "default_ties", []) or [])
    _dpe_j["repeat_conflicts"] = len(getattr(dpe, "repeat_conflicts", []) or [])
    Path("results/routing_policy_dpe.json").write_text(json.dumps(_dpe_j, indent=2))
    Path(args.md).write_text(render(pol))
    Path(args.json).write_text(json.dumps(asdict(pol), indent=2))
    print(render(pol))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
