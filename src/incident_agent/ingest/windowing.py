"""Group records into incident windows by time and resource.

1. Seeds are WARN/ERROR records (including Warning events). Quiet INFO traffic never
   starts or extends a window.
2. Seeds are linked when they are close in time AND related: a shared strong id
   (pod / autoscaler id / workflow id) links them over a longer gap; a shared namespace alone
   links them over a shorter gap. Conflicting strong ids never link. Connected seeds form
   a cluster.
   Different components log different ids (pod vs autoscaler vs workflow), so one incident
   can split into fragments; overlapping/adjacent multi-seed clusters with compatible
   namespaces and no conflicting ids are merged.
3. A cluster becomes a window if it has `min_seeds` seeds and is corroborated (a strong-id
   link or a K8s event), or has `min_seeds_weak` seeds (namespace-only evidence is cheap to
   hit by chance: two unrelated warnings in one namespace).
4. Remaining records (INFO, level-less, unlinked seeds) join a window if they fall within
   `context_pad_seconds` of its span and do not name a different resource than the window.
   The window span is never extended by context, so noise cannot chain windows together.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from incident_agent.config import WindowConfig
from incident_agent.schemas import Record, Window

_STRONG = ("pod", "autoscaler_id", "workflow_id")


def _is_seed(r: Record) -> bool:
    return r.level in ("WARN", "ERROR")


def _strong(r: Record) -> dict[str, str]:
    return {k: v for k in _STRONG if (v := getattr(r.resources, k))}


def _shares_strong(a: Record, b: Record) -> bool:
    sb = _strong(b)
    return any(sb.get(k) == v for k, v in _strong(a).items())


def _related(a: Record, b: Record, cfg: WindowConfig) -> bool:
    dt = abs((a.timestamp - b.timestamp).total_seconds())
    sa, sb = _strong(a), _strong(b)
    if _shares_strong(a, b):
        return dt <= cfg.gap_strong_seconds
    if any(k in sb and sb[k] != v for k, v in sa.items()):
        return False  # conflicting ids: different resources
    ns = a.resources.namespace
    return ns is not None and ns == b.resources.namespace and dt <= cfg.gap_close_seconds


class _UnionFind:
    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, i: int, j: int) -> None:
        self.parent[self.find(i)] = self.find(j)


def _key_sets(records: list[Record]) -> dict[str, set[str]]:
    keys: dict[str, set[str]] = {"namespace": set(), **{k: set() for k in _STRONG}}
    for r in records:
        if r.resources.namespace:
            keys["namespace"].add(r.resources.namespace)
        for k, v in _strong(r).items():
            keys[k].add(v)
    return keys


def _context_score(r: Record, keys: dict[str, set[str]]) -> int:
    """0 = names a different resource, 1 = no conflict, 2 = shares namespace, 3 = shares an id."""
    strong = _strong(r)
    if any(keys[k] and v not in keys[k] for k, v in strong.items()):
        return 0
    ns = r.resources.namespace
    if ns is not None and keys["namespace"] and ns not in keys["namespace"]:
        return 0
    if any(v in keys[k] for k, v in strong.items()):
        return 3
    return 2 if ns is not None else 1


@dataclass
class _Cluster:
    seeds: list[Record]
    strong: bool  # joined by at least one shared strong id

    @property
    def start(self):
        return min(r.timestamp for r in self.seeds)

    @property
    def end(self):
        return max(r.timestamp for r in self.seeds)

    @property
    def has_event(self) -> bool:
        return any(r.kind == "event" for r in self.seeds)


def _mergeable(a: _Cluster, b: _Cluster, cfg: WindowConfig) -> bool:
    gap = max(
        (b.start - a.end).total_seconds(), (a.start - b.end).total_seconds(), 0
    )
    if gap > cfg.gap_close_seconds:
        return False
    ka, kb = _key_sets(a.seeds), _key_sets(b.seeds)
    # A fragment with no namespace (e.g. status-sync lines that only carry an autoscaler id)
    # cannot contradict the other side; two fragments that both name namespaces must overlap.
    if ka["namespace"] and kb["namespace"] and not ka["namespace"] & kb["namespace"]:
        return False
    return not any(ka[k] and kb[k] and not ka[k] & kb[k] for k in _STRONG)


def _merge_clusters(clusters: list[_Cluster], cfg: WindowConfig) -> list[_Cluster]:
    pool = [c for c in clusters if len(c.seeds) >= 2]
    rest = [c for c in clusters if len(c.seeds) < 2]
    changed = True
    while changed:
        changed = False
        for i in range(len(pool)):
            for j in range(i + 1, len(pool)):
                if _mergeable(pool[i], pool[j], cfg):
                    a, b = pool[i], pool.pop(j)
                    pool[i] = _Cluster(a.seeds + b.seeds, a.strong or b.strong)
                    changed = True
                    break
            if changed:
                break
    return pool + rest


def build_windows(records: list[Record], cfg: WindowConfig | None = None) -> list[Window]:
    cfg = cfg or WindowConfig()
    recs = sorted(records, key=lambda r: (r.timestamp, r.rec_id))

    # -- 1/2: cluster linkable seeds
    core = [r for r in recs if _is_seed(r) and (_strong(r) or r.resources.namespace)]
    uf = _UnionFind(len(core))
    strong_edges: list[int] = []
    horizon = timedelta(seconds=max(cfg.gap_close_seconds, cfg.gap_strong_seconds))
    for i, r in enumerate(core):
        j = i - 1
        while j >= 0 and r.timestamp - core[j].timestamp <= horizon:
            if _related(r, core[j], cfg):
                uf.union(i, j)
                if _shares_strong(r, core[j]):
                    strong_edges.append(i)
            j -= 1
    groups: dict[int, list[Record]] = {}
    for i, r in enumerate(core):
        groups.setdefault(uf.find(i), []).append(r)
    strong_roots = {uf.find(i) for i in strong_edges}
    clusters = _merge_clusters(
        [_Cluster(g, root in strong_roots) for root, g in groups.items()], cfg
    )

    # -- 3: keep corroborated (or large enough) clusters
    kept = sorted(
        (
            c for c in clusters
            if len(c.seeds) >= cfg.min_seeds_weak
            or (len(c.seeds) >= cfg.min_seeds and (c.strong or c.has_event))
        ),
        key=lambda c: c.start,
    )

    # -- 4: attach context
    pad = timedelta(seconds=cfg.context_pad_seconds)
    members: list[list[Record]] = [list(c.seeds) for c in kept]
    keysets = [_key_sets(c.seeds) for c in kept]
    spans = [(c.start - pad, c.end + pad) for c in kept]
    centres = [c.start + (c.end - c.start) / 2 for c in kept]
    in_core = {r.rec_id for c in kept for r in c.seeds}
    for r in recs:
        if r.rec_id in in_core:
            continue
        best: tuple[int, float, int] | None = None
        for idx, (lo, hi) in enumerate(spans):
            if not lo <= r.timestamp <= hi:
                continue
            score = _context_score(r, keysets[idx])
            if score == 0:
                continue
            cand = (score, -abs((r.timestamp - centres[idx]).total_seconds()), idx)
            if best is None or cand[:2] > best[:2]:
                best = cand
        if best is not None:
            members[best[2]].append(r)

    windows: list[Window] = []
    for n, recs_in in enumerate(members, start=1):
        recs_in.sort(key=lambda r: (r.timestamp, r.rec_id))
        ks = _key_sets(recs_in)
        windows.append(Window(
            window_id=f"W-{n:03d}",
            start=recs_in[0].timestamp,
            end=recs_in[-1].timestamp,
            n_seeds=sum(_is_seed(r) for r in recs_in),
            keys={k: sorted(v) for k, v in ks.items()},
            records=recs_in,
        ))
    return windows
