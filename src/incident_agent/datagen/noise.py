"""Unrelated background lines. Red herrings contain scary keywords (error, timeout,
failure, mismatch) but are benign, so keyword rules over-fire on them."""

from __future__ import annotations

# source -> ((level, template), ...)
BACKGROUND: dict[str, tuple[tuple[str, str], ...]] = {
    "autoscaler": (
        ("INFO", "reconcile loop completed in {ms}ms, {n} autoscalers in sync"),
        ("DEBUG", "heartbeat ok"),
        ("INFO", "metrics scrape succeeded"),
        ("DEBUG", "evaluating scale policy[[ for {asid}]]: no change"),
    ),
    "job_template": (
        ("INFO", "job template {tmpl} validated"),
        ("INFO", "reconciled {n} job pods, 0 failures"),
        ("INFO", "pod[[ {pod}]] phase=Running ready=true"),
        ("DEBUG", "template cache refreshed ({n} entries)"),
    ),
    "temporal": (
        ("INFO", "Workflow task completed[[ for {wf}]]"),
        ("DEBUG", "Activity heartbeat recorded"),
        ("INFO", "Started workflow CreateAutoscaler"),
        ("DEBUG", "poller healthy, queue depth {n}"),
    ),
    "status_sync": (
        ("INFO", "sync check passed for {n} resources"),
        ("INFO", "status in sync[[ for {asid}]]"),
        ("DEBUG", "poll cycle finished in {ms}ms"),
    ),
}

RED_HERRINGS: dict[str, tuple[tuple[str, str], ...]] = {
    "autoscaler": (
        ("WARN", "error budget at 99.{n}% for SLO, no action required"),
        ("WARN", "slow reconcile detected ({ms}ms), threshold 500ms"),
        ("WARN", "deprecated field spec.legacyTimeout (timeout=30s) will be removed in v2"),
    ),
    "job_template": (
        ("WARN", "retrying metrics push after timeout (1/3), succeeded"),
        ("INFO", "pod[[ {pod}]] restarted by user request, restart count reset"),
        ("WARN", "error-handling path exercised in dry-run mode, no impact"),
    ),
    "temporal": (
        ("WARN", "Workflow[[ {wf}]] completed with 0 retries, failure injection disabled"),
        ("INFO", "activity timeout configured: start_to_close=60s"),
        ("WARN", "gRPC deadline exceeded on health ping, ignoring (peer restarting)"),
    ),
    "status_sync": (
        ("WARN", "stale cache entry evicted (error count 0)"),
        ("INFO", "mismatch counter reset to 0"),
        ("WARN", "poll interval timeout reduced to 20s"),
    ),
}

# Normal Kubernetes events: (reason, template)
K8S_BACKGROUND: tuple[tuple[str, str], ...] = (
    ("Scheduled", "Successfully assigned {ns}/{pod} to {node}"),
    ("Pulled", "Container image already present on machine"),
    ("Created", "Created container main"),
    ("Started", "Started container main"),
)

# Hard variant only: warnings on an incident's own resource that have nothing to do with it.
# source -> ((template, fault it could be mistaken for or None), ...). Never used on an
# incident of that same fault. The plausible ones say they are within limits or recovered.
DISTRACTORS: dict[str, tuple[tuple[str, str | None], ...]] = {
    "job_template": (
        ("image tag for pod {pod} is not pinned to a digest", None),
        ("pod {pod} is missing a recommended label, using the default", None),
        ("memory use of pod {pod} reached 82% of limit, back to 45% after GC", "oom_kill"),
        ("volume stats scrape for pod {pod} was slow, succeeded on retry", "mount_failure"),
    ),
    "autoscaler": (
        ("deprecated annotation on autoscaler spec, ignoring", None),
        ("node utilisation briefly above target, within tolerance", "insufficient_capacity"),
        ("unknown optional config field ignored, previous value kept", "bad_config_rollout"),
    ),
    "temporal": (
        ("worker SDK version is older than recommended", None),
        ("sticky workflow cache evicted, replaying history", None),
        ("one activity heartbeat arrived late, still within its timeout", "workflow_timeout"),
    ),
}
