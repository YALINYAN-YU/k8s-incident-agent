"""Fault catalog: each fault is a root cause plus a cascade of noisy downstream symptoms.

Template syntax (see generate.render):
  {name}      substituted from the incident context
  [[ ... ]]   optional segment, removed when any resource id inside it is "missing"
Temporal lines are JSON, so temporal templates must not contain double quotes.
Several symptoms deliberately reuse wording from other faults' root causes
(e.g. activity timeouts) so keyword rules get confused.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    source: str  # a LogSource, or "k8s" for a Kubernetes Event
    role: str  # root | symptom | benign
    event_type: str
    failure_reason: str | None
    templates: tuple[str, ...]  # alternative phrasings; one is picked per line
    level: str = "ERROR"
    offset: tuple[float, float] = (0, 5)  # seconds after incident start (first occurrence)
    repeat: tuple[int, int] = (1, 1)
    interval: tuple[float, float] = (5, 30)  # gap between repeats
    k8s_reason: str | None = None
    k8s_type: str = "Warning"


@dataclass(frozen=True)
class FaultSpec:
    name: str
    root_component: str | None  # None for noise-only incidents
    root_category: str | None
    steps: tuple[Step, ...]


OOM_KILL = FaultSpec(
    name="oom_kill",
    root_component="job_template",
    root_category="resource_exhaustion",
    steps=(
        Step("job_template", "root", "oom_killed", "memory_limit_exceeded", (
            "container terminated reason=OOMKilled exit_code=137[[ pod={pod}]]",
            "main container killed by kernel OOM killer (limit {mem})[[ for pod {pod}]]",
            "job pod[[ {pod}]] exited with code 137: out of memory",
        ), offset=(0, 3)),
        Step("k8s", "root", "oom_killed", "memory_limit_exceeded", (
            "Container main in pod {pod} exceeded its memory limit of {mem} and was killed",
            "Memory cgroup out of memory: Killed process 4121 (java) in container main"
            " (limit {mem})",
            "OOMKilled: container main terminated, memory limit {mem}",
        ), offset=(0, 3), k8s_reason="OOMKilled"),
        Step("k8s", "symptom", "pod_backoff", "container_restart_backoff", (
            "Back-off restarting failed container main in pod {pod}",
            "Back-off 40s restarting failed container=main[[ in namespace {ns}]]",
            "BackOff: restart delayed for container main (restart count {attempt})",
        ), offset=(10, 25), repeat=(3, 6), interval=(15, 45), k8s_reason="BackOff"),
        Step("temporal", "symptom", "workflow_activity_failed", "pod_terminated", (
            "Activity task failed: RunJobPod terminated unexpectedly (attempt {attempt})",
            "ActivityTaskFailed activity=RunJobPod error='pod exited non-zero' attempt={attempt}",
            "workflow task retry: RunJobPod activity failure, retrying in {backoff}s",
        ), offset=(20, 40), repeat=(2, 4), interval=(20, 60)),
        Step("status_sync", "symptom", "sync_mismatch", "pod_crash_loop", (
            "status mismatch: desired=Running observed=CrashLoopBackOff",
            "sync check failed: job state diverged from cluster state (observed CrashLoopBackOff)",
            "reconcile drift detected for job[[ in {ns}]]: expected Running, got Error",
        ), level="WARN", offset=(30, 60), repeat=(2, 5), interval=(15, 40)),
        Step("autoscaler", "symptom", "autoscaler_scaleup_delayed", "job_pod_unhealthy", (
            "delaying scale-up: dependent job pod unhealthy",
            "scale-up deferred, workload not ready[[ (pod {pod})]]",
            "skipping scale decision, unhealthy pods present",
        ), level="WARN", offset=(45, 90), repeat=(1, 2), interval=(20, 50)),
    ),
)

INSUFFICIENT_CAPACITY = FaultSpec(
    name="insufficient_capacity",
    root_component="autoscaler",
    root_category="capacity_exhaustion",
    steps=(
        Step("k8s", "root", "scheduling_failed", "insufficient_capacity", (
            "0/{nodes} nodes are available: {nodes} Insufficient cpu.",
            "0/{nodes} nodes are available: {nodes} Insufficient cpu, {nodes} node(s) didn't"
            " match Pod's node affinity/selector.",
            "pod {pod} failed to schedule: insufficient cpu (requested {cpu})",
        ), offset=(0, 3), repeat=(1, 2), interval=(20, 40), k8s_reason="FailedScheduling"),
        Step("autoscaler", "root", "autoscaler_scaleup_failed", "insufficient_capacity", (
            "scale-up failed: node pool has reached max size ({nodes}/{nodes})",
            "unable to provision capacity: max nodes {nodes} reached, pending pods=3",
            "create node group blocked by quota: cpu limit exceeded",
        ), offset=(2, 8)),
        Step("temporal", "symptom", "workflow_retry", "waiting_for_capacity", (
            "CreateAutoscaler workflow retrying: activity WaitForNodesReady not complete"
            " (attempt {attempt})",
            "activity heartbeat timeout activity=WaitForNodesReady attempt={attempt}",
            "retrying step 'wait-ready' after {backoff}s",
        ), level="WARN", offset=(20, 40), repeat=(3, 6), interval=(30, 60)),
        Step("job_template", "symptom", "pod_pending", "pod_unschedulable", (
            "pod pending for {pending}s, not scheduled[[: {pod}]]",
            "job pod[[ {pod}]] stuck in Pending phase ({pending}s)",
            "waiting for pod to be scheduled, elapsed {pending}s",
        ), level="WARN", offset=(30, 60), repeat=(2, 4), interval=(30, 60)),
        Step("status_sync", "symptom", "sync_stuck", "resource_pending", (
            "autoscaler status stuck: desired=Ready observed=Provisioning for {pending}s",
            "sync check: no progress on[[ autoscaler {asid}]] since last poll",
            "status drift: Provisioning > threshold",
        ), level="WARN", offset=(40, 80), repeat=(2, 4), interval=(30, 60)),
    ),
)

MOUNT_FAILURE = FaultSpec(
    name="mount_failure",
    root_component="job_template",
    root_category="storage_failure",
    steps=(
        Step("k8s", "root", "mount_failed", "volume_attach_failed", (
            "Unable to attach or mount volumes: unmounted volumes=[{pvc}], timed out waiting"
            " for the condition",
            "MountVolume.SetUp failed for volume {pvc}: rpc error: code = DeadlineExceeded",
            "AttachVolume.Attach failed for volume {pvc}: volume is already attached to node"
            " {node}",
        ), offset=(0, 3), repeat=(2, 3), interval=(20, 40), k8s_reason="FailedMount"),
        Step("job_template", "root", "mount_failed", "volume_attach_failed", (
            "volume mount failed pvc={pvc}[[ pod={pod}]]",
            "unable to attach persistent volume {pvc} to node {node}",
            "pod[[ {pod}]] blocked: volume {pvc} not ready after {pending}s",
        ), offset=(2, 10), repeat=(1, 2), interval=(20, 40)),
        Step("temporal", "symptom", "workflow_activity_timeout", "activity_timeout", (
            "Activity StartToClose timeout activity=RunJobPod attempt={attempt}",
            "activity RunJobPod timed out after {pending}s (attempt {attempt})",
            "ActivityTimeout: start-to-close exceeded for RunJobPod",
        ), offset=(60, 100), repeat=(1, 3), interval=(30, 60)),
        Step("status_sync", "symptom", "sync_stuck", "job_not_started", (
            "status mismatch: desired=Running observed=ContainerCreating",
            "sync check: job not started after {pending}s[[ in {ns}]]",
            "state drift: ContainerCreating > threshold",
        ), level="WARN", offset=(50, 90), repeat=(2, 4), interval=(25, 50)),
    ),
)

WORKFLOW_TIMEOUT = FaultSpec(
    name="workflow_timeout",
    root_component="temporal",
    root_category="timeout",
    steps=(
        Step("temporal", "root", "workflow_activity_timeout", "activity_start_to_close_timeout", (
            "Activity StartToClose timeout activity=ProvisionNodeGroup attempt={attempt}",
            "activity ProvisionNodeGroup timed out after {pending}s (attempt {attempt})",
            "ActivityTimeout: start-to-close exceeded for ProvisionNodeGroup",
        ), offset=(0, 5), repeat=(2, 4), interval=(30, 60)),
        Step("autoscaler", "symptom", "autoscaler_upgrade_stalled", "upgrade_step_timeout", (
            "upgrade stalled: step provision-nodes did not complete",
            "upgrade of autoscaler exceeded deadline",
            "rolling upgrade paused, waiting on workflow",
        ), offset=(40, 80), repeat=(1, 3), interval=(30, 60)),
        Step("status_sync", "symptom", "sync_mismatch", "version_drift", (
            "status mismatch: desired version v1.{minor} observed v1.{minor_old}",
            "version drift detected[[ on autoscaler {asid}]]",
            "sync check failed: upgrade not converged",
        ), level="WARN", offset=(60, 120), repeat=(2, 4), interval=(30, 60)),
        Step("k8s", "symptom", "probe_failed", "liveness_probe_failed", (
            "Liveness probe failed: context deadline exceeded (Client.Timeout exceeded while"
            " awaiting headers)",
            "Liveness probe failed: Get http://{podip}:8080/healthz: net/http: request canceled",
            "Unhealthy: liveness check timed out for container main",
        ), offset=(70, 130), repeat=(1, 2), interval=(30, 60), k8s_reason="Unhealthy"),
    ),
)

BAD_CONFIG = FaultSpec(
    name="bad_config_rollout",
    root_component="autoscaler",
    root_category="config_error",
    steps=(
        Step("autoscaler", "root", "config_invalid", "invalid_configuration", (
            "config validation failed: invalid value for {cfgkey}",
            "rejected autoscaler spec: {cfgkey} out of range",
            "failed to apply config revision {rev}: schema violation on {cfgkey}",
        ), offset=(0, 3)),
        Step("k8s", "symptom", "probe_failed", "readiness_probe_failed", (
            "Readiness probe failed: HTTP probe failed with statuscode: 503",
            "Readiness probe failed: Get http://{podip}:8080/ready: dial tcp: connection refused",
            "Unhealthy: readiness check returning 503 after config reload",
        ), offset=(10, 25), repeat=(3, 6), interval=(10, 30), k8s_reason="Unhealthy"),
        Step("k8s", "symptom", "pod_backoff", "container_restart_backoff", (
            "Back-off restarting failed container main in pod {pod}",
            "Back-off 20s restarting failed container=main[[ in namespace {ns}]]",
            "BackOff: restart delayed for container main (restart count {attempt})",
        ), offset=(40, 70), repeat=(2, 4), interval=(15, 40), k8s_reason="BackOff"),
        Step("temporal", "symptom", "workflow_failed", "update_workflow_failed", (
            "UpdateAutoscaler workflow failed: activity ApplyConfig error='invalid config'",
            "workflow execution failed activity=ApplyConfig attempt={attempt} error='rejected'",
            "UpdateAutoscaler failed, no more retries (config revision {rev})",
        ), offset=(50, 90), repeat=(1, 2), interval=(20, 50)),
        Step("status_sync", "symptom", "sync_mismatch", "config_revision_mismatch", (
            "status mismatch: desired revision {rev} observed revision {rev}-1",
            "sync check failed: config not converged[[ for {asid}]]",
            "drift detected: running config differs from spec",
        ), level="WARN", offset=(60, 110), repeat=(2, 4), interval=(25, 50)),
    ),
)

FAULTS: tuple[FaultSpec, ...] = (
    OOM_KILL,
    INSUFFICIENT_CAPACITY,
    MOUNT_FAILURE,
    WORKFLOW_TIMEOUT,
    BAD_CONFIG,
)

# Noise-only incidents: scary-looking but self-resolving. No root cause to find.
TRANSIENT_RETRY = FaultSpec(
    name="noise_transient_retry",
    root_component=None,
    root_category=None,
    steps=(
        Step("temporal", "benign", "benign_retry", "transient_error", (
            "Activity RunJobPod failed transiently (attempt 1), retrying",
            "ActivityTaskFailed activity=RunJobPod error='connection reset' attempt=1",
            "workflow task retry: transient failure, retrying in 5s",
        ), level="WARN", offset=(0, 5), repeat=(2, 3), interval=(8, 20)),
        Step("temporal", "benign", "benign_recovered", None, (
            "Activity RunJobPod completed after retry",
            "ActivityTaskCompleted activity=RunJobPod attempt=2",
            "workflow task recovered, continuing",
        ), level="INFO", offset=(15, 40)),
    ),
)

PROBE_FLAP = FaultSpec(
    name="noise_probe_flap",
    root_component=None,
    root_category=None,
    steps=(
        Step("k8s", "benign", "probe_failed", "readiness_probe_failed", (
            "Readiness probe failed: HTTP probe failed with statuscode: 503",
            "Readiness probe failed: Get http://{podip}:8080/ready: context deadline exceeded",
            "Unhealthy: readiness check returned 503 once",
        ), offset=(0, 3), k8s_reason="Unhealthy"),
        Step("status_sync", "benign", "sync_mismatch", "pod_not_ready", (
            "status mismatch: desired=Ready observed=NotReady",
            "sync check: pod transiently not ready[[ in {ns}]]",
            "drift detected: readiness flapped",
        ), level="WARN", offset=(5, 15)),
        Step("k8s", "benign", "pod_started", None, (
            "Started container main",
            "Container main became ready",
            "Readiness restored for pod {pod}",
        ), offset=(20, 35), k8s_reason="Started", k8s_type="Normal"),
        Step("status_sync", "benign", "sync_ok", None, (
            "status converged: desired=Ready observed=Ready",
            "sync check passed after retry",
            "no drift detected",
        ), level="INFO", offset=(40, 60)),
    ),
)

IMAGE_PULL_BLIP = FaultSpec(
    name="noise_image_pull_blip",
    root_component=None,
    root_category=None,
    steps=(
        Step("k8s", "benign", "image_pull_failed", "registry_unavailable", (
            "Failed to pull image registry.internal/jobs/runner:1.4: rpc error: code = Unavailable",
            "Error: ErrImagePull (registry.internal/jobs/runner:1.4)",
            "Failed to pull image: net/http: TLS handshake timeout",
        ), offset=(0, 3), k8s_reason="Failed"),
        Step("job_template", "benign", "image_pull_slow", "registry_unavailable", (
            "image pull slow, retrying[[ pod={pod}]]",
            "pull of runner image failed, will retry in {backoff}s",
            "image pull error (transient), retry scheduled",
        ), level="WARN", offset=(3, 10)),
        Step("k8s", "benign", "image_pulled", None, (
            "Successfully pulled image registry.internal/jobs/runner:1.4 in {backoff}s",
            "Pulled image registry.internal/jobs/runner:1.4",
            "Container image already present on machine",
        ), offset=(20, 40), k8s_reason="Pulled", k8s_type="Normal"),
        Step("job_template", "benign", "image_pulled", None, (
            "image pulled, container starting[[ pod={pod}]]",
            "runner image ready",
            "pod[[ {pod}]] phase=Running",
        ), level="INFO", offset=(25, 50)),
    ),
)

NOISE_FAULTS: tuple[FaultSpec, ...] = (TRANSIENT_RETRY, PROBE_FLAP, IMAGE_PULL_BLIP)
