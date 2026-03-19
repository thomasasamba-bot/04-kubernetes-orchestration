# ☸️ Containerised Workloads & Kubernetes Orchestration

> **Production-grade EKS cluster with liveness/readiness probes, HPA, PDB, topology spread, and a zero-downtime rolling deployment script — eliminating manual intervention from the release pipeline.**

---

## Architecture

```
┌──────────────────────────────────────────────────────────────────────┐
│                    EKS Cluster  (us-east-1)                          │
│                                                                      │
│  ┌─────────────────────────────────────────────────────────────┐    │
│  │  Control Plane (AWS Managed)                                │    │
│  │  • API Server  • etcd (KMS-encrypted)  • Scheduler          │    │
│  │  • CloudWatch Logs: api, audit, auth, controller, scheduler  │    │
│  └─────────────────────────────────────────────────────────────┘    │
│                                                                      │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐              │
│  │  AZ 1        │  │  AZ 2        │  │  AZ 3        │              │
│  │              │  │              │  │              │              │
│  │  System Node │  │  System Node │  │  App Node    │              │
│  │  (ON_DEMAND) │  │  (ON_DEMAND) │  │  (SPOT)      │              │
│  │              │  │              │  │              │              │
│  │  App Node    │  │  App Node    │  │  App Node    │              │
│  │  (SPOT)      │  │  (SPOT)      │  │  (SPOT)      │              │
│  └──────┬───────┘  └──────┬───────┘  └──────┬───────┘              │
│         └─────────────────┴─────────────────┘                       │
│                             │                                        │
│  ┌──────────────────────────▼────────────────────────────────────┐  │
│  │  Namespace: app                                               │  │
│  │                                                               │  │
│  │  ┌──────────────────────────────────────────────────────┐    │  │
│  │  │  api Deployment (3 replicas, spread across AZs)      │    │  │
│  │  │                                                      │    │  │
│  │  │  Pod A (AZ1)    Pod B (AZ2)    Pod C (AZ3)           │    │  │
│  │  │  ┌─────────┐    ┌─────────┐    ┌─────────┐          │    │  │
│  │  │  │ api     │    │ api     │    │ api     │          │    │  │
│  │  │  │ ──────  │    │ ──────  │    │ ──────  │          │    │  │
│  │  │  │ /healthz│    │ /healthz│    │ /healthz│          │    │  │
│  │  │  │ /ready  │    │ /ready  │    │ /ready  │          │    │  │
│  │  │  └─────────┘    └─────────┘    └─────────┘          │    │  │
│  │  └──────────────────────────────────────────────────────┘    │  │
│  │                                                               │  │
│  │  HPA: 2–10 pods  │  PDB: minAvailable=2  │  NetworkPolicy    │  │
│  └───────────────────────────────────────────────────────────────┘  │
│                                                                      │
│  ┌──────────────┐  ┌──────────────┐  ┌────────────────────────┐    │
│  │  Cluster     │  │  NGINX       │  │  AWS Load Balancer      │    │
│  │  Autoscaler  │  │  Ingress     │  │  Controller             │    │
│  └──────────────┘  └──────────────┘  └────────────────────────┘    │
└──────────────────────────────────────────────────────────────────────┘
```

## Zero-Downtime Rolling Update Flow

```
New image available
        │
        ▼
zero_downtime_deploy.py
        │
        ├─► Pre-flight: cluster health, PDB, HPA check
        │
        ├─► [Optional] Canary: 1 pod with new image, validate 60s
        │
        ├─► kubectl set image → rolling update
        │       maxSurge: 1  maxUnavailable: 0
        │
        ├─► Watch rollout status (timeout configurable)
        │
        ├─► Smoke test: all replicas ready?
        │
        ├─► ✅ SUCCESS: deployment complete, zero downtime
        │
        └─► ❌ FAILURE: automatic rollback via kubectl rollout undo
```

---

## Key Reliability Patterns

| Pattern | Implementation | Effect |
|---|---|---|
| Liveness probe | `GET /healthz` every 15s | Restarts stuck containers automatically |
| Readiness probe | `GET /ready` every 10s | Gates traffic — pod only receives requests when truly ready |
| Startup probe | 30 × 10s = 5 min window | Allows slow-starting apps without false liveness failures |
| Rolling update | maxSurge=1, maxUnavailable=0 | Always at least N healthy pods during update |
| PDB | minAvailable=2 | Blocks node drains that would violate minimum availability |
| HPA | CPU 70%, Mem 80%, RPS 100 | Scales 2–10 pods based on real load |
| Topology spread | maxSkew=1 across AZs | Pods spread evenly — single AZ loss < 34% impact |
| Anti-affinity | Preferred same-node avoidance | No two pods on the same node where possible |
| Graceful shutdown | preStop sleep 5s | In-flight requests drain before pod terminates |
| Resource limits | CPU/memory requests+limits | Prevents noisy-neighbour resource starvation |
| Network policy | Default deny, explicit allow | Pods can only communicate as explicitly permitted |

---

## Project Structure

```
04-kubernetes-orchestration/
├── terraform/
│   ├── main.tf                       # EKS cluster, node groups, OIDC, autoscaler IAM
│   └── variables.tf
├── k8s/
│   ├── base/
│   │   └── namespace.yaml            # Namespaces, RBAC, NetworkPolicies
│   └── apps/api/
│       ├── deployment.yaml           # Full deployment with all probes and security context
│       └── service-hpa-pdb.yaml      # Service, HPA, PDB, ConfigMap, Ingress
├── helm/charts/app/
│   └── cluster-autoscaler-values.yaml
├── scripts/
│   └── zero_downtime_deploy.py       # Pre-flight → canary → rolling → smoke test → rollback
└── README.md
```

---

## Quick Start

### Deploy EKS Cluster

```bash
cd terraform
terraform init
terraform apply -var="cluster_name=eks-demo"

# Configure kubectl
aws eks update-kubeconfig --region us-east-1 --name eks-demo
kubectl get nodes
```

### Deploy Application

```bash
# Apply base manifests
kubectl apply -f k8s/base/
kubectl apply -f k8s/apps/api/

# Check deployment
kubectl get pods -n app
kubectl get hpa -n app
kubectl get pdb -n app
```

### Zero-Downtime Deploy

```bash
pip install kubernetes

# Dry run first
python scripts/zero_downtime_deploy.py \
  --deployment api \
  --namespace app \
  --image myapp:v2.0.0 \
  --dry-run

# Real deploy with canary
python scripts/zero_downtime_deploy.py \
  --deployment api \
  --namespace app \
  --image myapp:v2.0.0 \
  --canary \
  --timeout 300
```

### Install Cluster Autoscaler

```bash
helm repo add autoscaler https://kubernetes.github.io/autoscaler
helm upgrade --install cluster-autoscaler autoscaler/cluster-autoscaler \
  -n kube-system \
  -f helm/charts/app/cluster-autoscaler-values.yaml
```

---

## Local Development (Minikube)

```bash
# Start Minikube
minikube start --cpus=4 --memory=8g --driver=docker

# Enable addons
minikube addons enable ingress
minikube addons enable metrics-server

# Deploy
kubectl apply -f k8s/base/
kubectl apply -f k8s/apps/api/

# Access service
minikube service api -n app
```

---

## Teardown

```bash
kubectl delete -f k8s/apps/api/
kubectl delete -f k8s/base/
cd terraform && terraform destroy
```

---

## Related Projects

- [01-self-healing-infrastructure](../01-self-healing-infrastructure) — AIOps self-healing
- [02-observability-ml-alerting](../02-observability-ml-alerting) — Prometheus + Grafana stack
- [03-secure-aws-infrastructure](../03-secure-aws-infrastructure) — KMS + IAM hardening
- [05-devsecops-pipeline](../05-devsecops-pipeline) — CI/CD with SonarQube and Trivy

---

*Built by [Thomas Asamba](https://linkedin.com/in/thomasasamba) | [github.com/thomasasamba-bot](https://github.com/thomasasamba-bot)*
