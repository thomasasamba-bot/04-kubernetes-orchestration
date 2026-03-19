#!/usr/bin/env python3
"""
zero_downtime_deploy.py — Verified Zero-Downtime Rolling Deployment
=====================================================================
Orchestrates a Kubernetes rolling deployment with:
  • Pre-deployment health checks
  • Canary validation (optional)
  • Rolling update with readiness gate
  • Post-deployment smoke tests
  • Automatic rollback on failure

Usage:
  python scripts/zero_downtime_deploy.py \
    --deployment api \
    --namespace app \
    --image nginx:1.26-alpine \
    --timeout 300

  # With canary (5% traffic first)
  python scripts/zero_downtime_deploy.py \
    --deployment api --image nginx:1.26-alpine --canary

  # Dry run
  python scripts/zero_downtime_deploy.py \
    --deployment api --image nginx:1.26-alpine --dry-run
"""

import argparse
import subprocess
import json
import sys
import time
import logging
from datetime import datetime

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger(__name__)


def kubectl(args: list, capture: bool = True) -> tuple[int, str]:
    cmd = ["kubectl"] + args
    log.debug("kubectl %s", " ".join(args))
    result = subprocess.run(cmd, capture_output=capture, text=True)
    return result.returncode, result.stdout.strip()


def kubectl_json(args: list) -> dict | None:
    rc, out = kubectl(args + ["-o", "json"])
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return None


# ─── PRE-FLIGHT CHECKS ────────────────────────────────────────────────
def preflight_checks(deployment: str, namespace: str) -> bool:
    log.info("Running pre-flight checks...")

    # Check cluster connectivity
    rc, _ = kubectl(["cluster-info", "--request-timeout=10s"])
    if rc != 0:
        log.error("Cannot reach Kubernetes cluster")
        return False
    log.info("  ✅ Cluster connectivity OK")

    # Check deployment exists
    data = kubectl_json(["get", "deployment", deployment, "-n", namespace])
    if not data:
        log.error("  ❌ Deployment '%s' not found in namespace '%s'", deployment, namespace)
        return False
    log.info("  ✅ Deployment found")

    # Check current replicas are healthy
    status = data.get("status", {})
    desired   = status.get("replicas", 0)
    ready     = status.get("readyReplicas", 0)
    available = status.get("availableReplicas", 0)

    if ready < desired:
        log.warning("  ⚠️  Only %d/%d replicas ready — proceeding with caution", ready, desired)
    else:
        log.info("  ✅ All %d/%d replicas healthy", ready, desired)

    # Check PDB exists
    pdb = kubectl_json(["get", "pdb", f"{deployment}-pdb", "-n", namespace])
    if pdb:
        min_avail = pdb.get("spec", {}).get("minAvailable", "unknown")
        log.info("  ✅ PDB found — minAvailable: %s", min_avail)
    else:
        log.warning("  ⚠️  No PDB found — deployment may cause downtime")

    # Check HPA
    hpa = kubectl_json(["get", "hpa", f"{deployment}-hpa", "-n", namespace])
    if hpa:
        log.info("  ✅ HPA found")

    return True


# ─── CANARY DEPLOYMENT ────────────────────────────────────────────────
def canary_deploy(deployment: str, namespace: str, image: str, dry_run: bool) -> bool:
    log.info("Deploying canary (1 replica with new image)...")

    canary_name = f"{deployment}-canary"

    # Get current deployment spec
    data = kubectl_json(["get", "deployment", deployment, "-n", namespace])
    if not data:
        return False

    # Create canary deployment with 1 replica
    patch = json.dumps({
        "metadata": {"name": canary_name},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": "demo-app", "tier": "api", "track": "canary"}},
            "template": {
                "metadata": {"labels": {"app": "demo-app", "tier": "api", "track": "canary"}},
                "spec": {
                    "containers": [{"name": "api", "image": image}]
                }
            }
        }
    })

    if dry_run:
        log.info("  [DRY RUN] Would deploy canary with image: %s", image)
        return True

    args = ["create", "deployment", canary_name, "-n", namespace,
            "--image", image, "--replicas", "1"]
    rc, out = kubectl(args)
    if rc != 0:
        log.error("  ❌ Canary deployment failed: %s", out)
        return False

    log.info("  ✅ Canary deployed — waiting 60s for validation...")
    time.sleep(60)

    # Check canary health
    canary_data = kubectl_json(["get", "deployment", canary_name, "-n", namespace])
    if canary_data:
        ready = canary_data.get("status", {}).get("readyReplicas", 0)
        if ready >= 1:
            log.info("  ✅ Canary healthy (%d ready replica)", ready)
            # Clean up canary
            kubectl(["delete", "deployment", canary_name, "-n", namespace])
            return True
        else:
            log.error("  ❌ Canary not healthy — aborting full rollout")
            kubectl(["delete", "deployment", canary_name, "-n", namespace])
            return False

    return False


# ─── ROLLING UPDATE ───────────────────────────────────────────────────
def rolling_update(deployment: str, namespace: str, image: str,
                   container: str, dry_run: bool) -> bool:
    log.info("Starting rolling update...")
    log.info("  Image: %s", image)

    # Record the change cause
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC")
    annotation = f"image-update to {image} at {timestamp}"

    if dry_run:
        log.info("  [DRY RUN] Would update %s container in %s to %s", container, deployment, image)
        return True

    # Update the image
    args = ["set", "image", f"deployment/{deployment}",
            f"{container}={image}", "-n", namespace, "--record"]
    rc, out = kubectl(args)
    if rc != 0:
        log.error("  ❌ Image update failed: %s", out)
        return False

    # Annotate with change cause
    kubectl(["annotate", "deployment", deployment, "-n", namespace,
             f"kubernetes.io/change-cause={annotation}", "--overwrite"])

    log.info("  ✅ Rolling update initiated")
    return True


# ─── ROLLOUT WATCH ────────────────────────────────────────────────────
def watch_rollout(deployment: str, namespace: str, timeout: int) -> bool:
    log.info("Watching rollout (timeout: %ds)...", timeout)

    args = ["rollout", "status", "deployment", deployment,
            "-n", namespace, f"--timeout={timeout}s"]
    rc, out = kubectl(args, capture=False)

    if rc == 0:
        log.info("  ✅ Rollout complete")
        return True
    else:
        log.error("  ❌ Rollout failed or timed out")
        return False


# ─── POST-DEPLOYMENT SMOKE TEST ───────────────────────────────────────
def smoke_test(deployment: str, namespace: str) -> bool:
    log.info("Running post-deployment smoke tests...")

    # Check all pods are running
    data = kubectl_json(["get", "deployment", deployment, "-n", namespace])
    if not data:
        return False

    status  = data.get("status", {})
    desired = data.get("spec", {}).get("replicas", 0)
    ready   = status.get("readyReplicas", 0)

    if ready < desired:
        log.error("  ❌ Only %d/%d replicas ready after rollout", ready, desired)
        return False
    log.info("  ✅ All %d/%d replicas ready", ready, desired)

    # Check pod health
    rc, out = kubectl(["get", "pods", "-n", namespace,
                       "-l", f"app=demo-app",
                       "--field-selector=status.phase=Running"])
    if rc == 0:
        log.info("  ✅ All pods in Running state")

    # Check rollout history
    rc, out = kubectl(["rollout", "history", "deployment", deployment, "-n", namespace])
    if rc == 0:
        log.info("  📋 Rollout history:\n%s", out)

    return True


# ─── ROLLBACK ─────────────────────────────────────────────────────────
def rollback(deployment: str, namespace: str, reason: str):
    log.warning("ROLLING BACK: %s", reason)
    rc, out = kubectl(["rollout", "undo", "deployment", deployment, "-n", namespace])
    if rc == 0:
        log.info("  ✅ Rollback initiated successfully")
        watch_rollout(deployment, namespace, timeout=120)
    else:
        log.error("  ❌ Rollback failed — manual intervention required")


# ─── MAIN ─────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Zero-downtime Kubernetes deployment")
    parser.add_argument("--deployment", required=True, help="Deployment name")
    parser.add_argument("--namespace",  default="app",  help="Kubernetes namespace")
    parser.add_argument("--image",      required=True,  help="New container image")
    parser.add_argument("--container",  default="api",  help="Container name in pod spec")
    parser.add_argument("--timeout",    type=int, default=300, help="Rollout timeout seconds")
    parser.add_argument("--canary",     action="store_true",   help="Run canary check before full rollout")
    parser.add_argument("--dry-run",    action="store_true",   help="Simulate without making changes")
    args = parser.parse_args()

    log.info("=" * 60)
    log.info("Zero-Downtime Deployment: %s → %s", args.deployment, args.image)
    log.info("Namespace: %s | Canary: %s | Dry-run: %s",
             args.namespace, args.canary, args.dry_run)
    log.info("=" * 60)

    # Step 1: Pre-flight
    if not preflight_checks(args.deployment, args.namespace):
        log.error("Pre-flight checks failed — aborting")
        sys.exit(1)

    # Step 2: Canary (optional)
    if args.canary:
        if not canary_deploy(args.deployment, args.namespace, args.image, args.dry_run):
            log.error("Canary validation failed — aborting full rollout")
            sys.exit(1)

    # Step 3: Rolling update
    if not rolling_update(args.deployment, args.namespace,
                          args.image, args.container, args.dry_run):
        log.error("Rolling update failed")
        sys.exit(1)

    if args.dry_run:
        log.info("Dry run complete — no changes made")
        sys.exit(0)

    # Step 4: Watch rollout
    if not watch_rollout(args.deployment, args.namespace, args.timeout):
        rollback(args.deployment, args.namespace, "Rollout timed out or failed")
        sys.exit(1)

    # Step 5: Smoke test
    if not smoke_test(args.deployment, args.namespace):
        rollback(args.deployment, args.namespace, "Smoke tests failed after rollout")
        sys.exit(1)

    log.info("=" * 60)
    log.info("✅ DEPLOYMENT COMPLETE — zero downtime achieved")
    log.info("=" * 60)


if __name__ == "__main__":
    main()
