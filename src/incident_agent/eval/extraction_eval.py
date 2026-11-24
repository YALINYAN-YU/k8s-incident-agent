"""Per-field precision / recall / F1 of extraction output against labels.jsonl.

Only log lines are scored (labels exist only for log lines; K8s events are structured and
converted deterministically). Only lines that were actually extracted are scored; `n_missing`
counts labelled lines that were never extracted (e.g. outside every window).

Slot-filling scoring with None meaning "absent":
  TP  predicted value is non-null and equals the truth
  FP  predicted non-null and not equal to the truth (wrong value, or truth is absent)
  FN  truth non-null and the prediction is null or different
A wrong value therefore counts as both an FP and an FN. For `event_type`, "noise" is the absent
value (labels `noise` and `noise_red_herring` are both "noise": telling them apart is not an
extraction task). `accuracy` is plain exact-match over all scored lines.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime

from pydantic import BaseModel

from incident_agent.mapping.taxonomy import Taxonomy
from incident_agent.schemas import ExtractedLine, LineLabel

FIELDS = (
    "timestamp", "level", "event_type", "failure_reason", "failure_category",
    "namespace", "pod", "autoscaler_id", "workflow_id",
)
TS_TOLERANCE_S = 1.0


class FieldScore(BaseModel):
    tp: int = 0
    fp: int = 0
    fn: int = 0
    correct: int = 0
    n: int = 0

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else float("nan")

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else float("nan")

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p == p and r == r and p + r else float("nan")

    @property
    def accuracy(self) -> float:
        return self.correct / self.n if self.n else float("nan")


class Mismatch(BaseModel):
    line_id: str
    field: str
    predicted: str | None
    truth: str | None
    raw: str
    extracted_event_type: str
    extracted_failure_reason: str | None


class ExtractionEval(BaseModel):
    scores: dict[str, FieldScore]
    n_scored: int
    n_missing: int  # labelled log lines with no extraction
    n_missing_incident: int  # ...of which belong to an incident (root/symptom/benign role)
    n_unmapped_event_type: int
    n_unmapped_failure_reason: int
    unmapped_event_types: dict[str, int]
    unmapped_failure_reasons: dict[str, int]
    mismatches: list[Mismatch]

    def summary(self) -> str:
        rows = [f"{'field':<17}{'P':>7}{'R':>7}{'F1':>7}{'acc':>7}{'n':>6}"]
        for f in FIELDS:
            s = self.scores[f]
            rows.append(
                f"{f:<17}{s.precision:>7.3f}{s.recall:>7.3f}{s.f1:>7.3f}{s.accuracy:>7.3f}{s.n:>6}"
            )
        rows.append(
            f"scored {self.n_scored} lines; {self.n_missing} labelled lines not extracted "
            f"({self.n_missing_incident} of them incident lines); "
            f"unmapped event types: {self.n_unmapped_event_type}, "
            f"unmapped failure reasons: {self.n_unmapped_failure_reason}"
        )
        return "\n".join(rows)


def _ts_equal(pred: str | None, truth: datetime) -> bool:
    if pred is None:
        return False
    p = datetime.fromisoformat(pred.replace("Z", "+00:00"))
    if p.tzinfo is None:
        return False
    return abs((p - truth).total_seconds()) < TS_TOLERANCE_S


def _truth_values(lb: LineLabel, tax: Taxonomy) -> dict[str, str | None]:
    et = None if lb.event_type.startswith("noise") else lb.event_type
    return {
        "level": lb.level, "event_type": et, "failure_reason": lb.failure_reason,
        "failure_category": tax.category(lb.failure_reason),
        "namespace": lb.resources.namespace, "pod": lb.resources.pod,
        "autoscaler_id": lb.resources.autoscaler_id, "workflow_id": lb.resources.workflow_id,
    }


def _pred_values(x: ExtractedLine, tax: Taxonomy) -> dict[str, str | None]:
    m = tax.map_line(x)
    return {
        "level": x.level, "event_type": None if m.event_type == "noise" else m.event_type,
        "failure_reason": m.failure_reason, "failure_category": m.failure_category,
        "namespace": x.namespace, "pod": x.pod,
        "autoscaler_id": x.autoscaler_id, "workflow_id": x.workflow_id,
    }


def _tally(s: FieldScore, pred: str | None, truth: str | None) -> bool:
    s.n += 1
    ok = pred == truth
    s.correct += ok
    if pred is not None and ok:
        s.tp += 1
    else:
        s.fp += pred is not None
        s.fn += truth is not None
    return ok


def evaluate_extraction(
    extracted: list[ExtractedLine],
    labels: list[LineLabel],
    raw_by_id: dict[str, str],
    taxonomy: Taxonomy,
) -> ExtractionEval:
    by_id = {lb.line_id: lb for lb in labels}
    scores = {f: FieldScore() for f in FIELDS}
    mismatches: list[Mismatch] = []
    n_scored, unmapped_et, unmapped_fr = 0, Counter(), Counter()
    seen: set[str] = set()
    for x in extracted:
        lb = by_id.get(x.line_id)
        if lb is None:
            continue  # K8s events and anything without a label
        seen.add(x.line_id)
        n_scored += 1
        mapped = taxonomy.map_line(x)
        if not mapped.event_type_matched:
            unmapped_et[x.event_type] += 1
        if not mapped.failure_reason_matched:
            unmapped_fr[x.failure_reason or ""] += 1
        pred, truth = _pred_values(x, taxonomy), _truth_values(lb, taxonomy)
        results = {"timestamp": _ts_equal(x.timestamp, lb.timestamp)}
        s = scores["timestamp"]
        s.n += 1
        s.correct += results["timestamp"]
        s.tp += results["timestamp"]
        s.fp += (x.timestamp is not None) and not results["timestamp"]
        s.fn += not results["timestamp"]
        for f in FIELDS[1:]:
            results[f] = _tally(scores[f], pred[f], truth[f])
        for f, ok in results.items():
            if not ok:
                mismatches.append(Mismatch(
                    line_id=x.line_id, field=f,
                    predicted=x.timestamp if f == "timestamp" else pred[f],
                    truth=lb.timestamp.isoformat() if f == "timestamp" else truth[f],
                    raw=raw_by_id.get(x.line_id, ""), extracted_event_type=x.event_type,
                    extracted_failure_reason=x.failure_reason,
                ))
    missing = [lb for i, lb in by_id.items() if i not in seen]
    n_missing = len(missing)
    return ExtractionEval(
        scores=scores, n_scored=n_scored, n_missing=n_missing,
        n_missing_incident=sum(lb.role != "noise" for lb in missing),
        n_unmapped_event_type=sum(unmapped_et.values()),
        n_unmapped_failure_reason=sum(unmapped_fr.values()),
        unmapped_event_types=dict(unmapped_et.most_common()),
        unmapped_failure_reasons=dict(unmapped_fr.most_common()),
        mismatches=mismatches,
    )
