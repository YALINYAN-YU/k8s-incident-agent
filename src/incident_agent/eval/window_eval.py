"""Check windows against ground-truth incidents."""

from __future__ import annotations

from collections import Counter

from pydantic import BaseModel

from incident_agent.schemas import GroundTruth, Window


class IncidentMatch(BaseModel):
    incident_id: str
    fault_type: str
    is_noise_only: bool
    n_records: int
    best_window: str | None
    coverage: float  # share of the incident's records inside its best window
    n_windows: int  # windows holding any of its records (1 = not fragmented)


class WindowEval(BaseModel):
    matches: list[IncidentMatch]
    n_windows: int
    merged_windows: list[str]  # windows holding records of 2+ incidents
    spurious_windows: list[str]  # windows with no incident records at all
    window_purity: dict[str, float]  # share of a window's records from its main incident
    unrelated_records_in_windows: int  # non-incident records that ended up inside windows

    def summary(self, coverage_threshold: float = 0.9) -> str:
        fault = [m for m in self.matches if not m.is_noise_only]
        noise = [m for m in self.matches if m.is_noise_only]

        def found(ms: list[IncidentMatch]) -> str:
            ok = sum(m.coverage >= coverage_threshold for m in ms)
            return f"{ok}/{len(ms)}"

        mean_cov = sum(m.coverage for m in fault) / len(fault) if fault else float("nan")
        fragmented = [m.incident_id for m in self.matches if m.n_windows > 1]
        lines = [
            f"windows: {self.n_windows}",
            f"fault incidents found (coverage >= {coverage_threshold:.0%}): {found(fault)}"
            f"  mean coverage {mean_cov:.1%}",
            f"noise-only incidents found: {found(noise)}",
            f"fragmented incidents: {fragmented or 'none'}",
            f"merged windows: {self.merged_windows or 'none'}",
            f"spurious windows (no incident records): {self.spurious_windows or 'none'}",
            f"unrelated records inside windows: {self.unrelated_records_in_windows}",
        ]
        return "\n".join(lines)


def evaluate_windows(windows: list[Window], truth: GroundTruth) -> WindowEval:
    owner: dict[str, str] = {}
    members: dict[str, set[str]] = {}
    for inc in truth.incidents:
        ids = set(inc.evidence_ids) | set(inc.symptom_ids)
        members[inc.incident_id] = ids
        owner.update({rid: inc.incident_id for rid in ids})

    per_window: dict[str, Counter] = {}
    for w in windows:
        per_window[w.window_id] = Counter(owner.get(r.rec_id) for r in w.records)

    matches: list[IncidentMatch] = []
    for inc in truth.incidents:
        counts = {wid: c[inc.incident_id] for wid, c in per_window.items() if c[inc.incident_id]}
        best = max(counts, key=lambda k: counts[k]) if counts else None
        total = len(members[inc.incident_id])
        matches.append(IncidentMatch(
            incident_id=inc.incident_id, fault_type=inc.fault_type,
            is_noise_only=inc.is_noise_only, n_records=total, best_window=best,
            coverage=counts[best] / total if best else 0.0, n_windows=len(counts),
        ))

    merged, spurious, purity, unrelated = [], [], {}, 0
    for wid, c in per_window.items():
        incident_counts = {k: v for k, v in c.items() if k is not None}
        unrelated += c.get(None, 0)
        if len(incident_counts) >= 2:
            merged.append(wid)
        if not incident_counts:
            spurious.append(wid)
            purity[wid] = 0.0
        else:
            purity[wid] = max(incident_counts.values()) / sum(c.values())
    return WindowEval(
        matches=matches, n_windows=len(windows), merged_windows=merged,
        spurious_windows=spurious, window_purity=purity, unrelated_records_in_windows=unrelated,
    )
