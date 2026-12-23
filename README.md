# Task Board: a practice target for Datadog on EKS

A small but complete three-tier app, deliberately **not instrumented**, so you can add Datadog yourself.

```
browser -> frontend (nginx + static JS) -> backend (Flask/gunicorn) -> postgres
             /          serves the UI          /api/*  REST API          tasks table
             /api/*     proxied to backend
```

| Tier | Dir | Image | What it does |
|---|---|---|---|
| frontend | `frontend/` | `nginxinc/nginx-unprivileged` | Task board UI (add / complete / delete / filter) and a "Chaos panel"; proxies `/api/` to the backend |
| backend | `backend/` | `python:3.12-slim` + gunicorn | REST API for tasks, health probes, JSON logs to stdout |
| postgres | `k8s/postgres.yaml` | `postgres:16-alpine` | Stores tasks (emptyDir, so data is lost on reschedule) |
| loadgen | `k8s/loadgen.yaml` | `curlimages/curl` | Simulated users: CRUD cycles plus occasional errors/slow calls |

**API:** `GET/POST /api/tasks`, `GET/PATCH/DELETE /api/tasks/<id>`, `GET /api/stats`, `GET /api/info`
**Chaos:** `/api/debug/slow`, `/api/debug/slow-query`, `/api/debug/cpu`, `/api/debug/error` (each is a button in the UI)
**Probes:** backend `/healthz` (liveness, no DB), `/readyz` (readiness, checks Postgres); frontend `/healthz`

## Run locally

```bash
docker compose up --build
```

Open http://localhost:8080. Stop with `docker compose down -v`.

## Build and push to ECR

EKS nodes are usually amd64, so build for that platform (important on Apple Silicon). Set your own values first:

```bash
export AWS_REGION=us-east-1
export ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export REGISTRY=$ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com
```

```bash
aws ecr create-repository --repository-name tasks-backend --region $AWS_REGION
aws ecr create-repository --repository-name tasks-frontend --region $AWS_REGION
```

```bash
aws ecr get-login-password --region $AWS_REGION | docker login --username AWS --password-stdin $REGISTRY
```

```bash
docker buildx build --platform linux/amd64 -t $REGISTRY/tasks-backend:0.1.0 --push backend/
docker buildx build --platform linux/amd64 -t $REGISTRY/tasks-frontend:0.1.0 --push frontend/
```

## Deploy to EKS

```bash
aws eks update-kubeconfig --name <your-cluster> --region $AWS_REGION
sed -i '' "s#REPLACE_WITH_BACKEND_IMAGE#$REGISTRY/tasks-backend:0.1.0#" k8s/backend.yaml     # macOS sed
sed -i '' "s#REPLACE_WITH_FRONTEND_IMAGE#$REGISTRY/tasks-frontend:0.1.0#" k8s/frontend.yaml
```

```bash
kubectl apply -f k8s/postgres.yaml
kubectl apply -f k8s/backend.yaml -f k8s/frontend.yaml -f k8s/loadgen.yaml
kubectl -n demo get pods
kubectl -n demo port-forward svc/frontend 8080:80
```

Then open http://localhost:8080. To get a public URL instead, change the `frontend` Service to `type: LoadBalancer` (it creates an AWS load balancer that costs money until deleted).

Clean up with `kubectl delete namespace demo`.

## Instrumenting later (what you'll practice)

1. **Agent + infra:** install the Datadog Agent and Cluster Agent (Datadog Operator or Helm, API key in a Secret). You should see nodes, pods, and the orchestrator view.
2. **Logs:** enable container log collection. Backend logs are already JSON; nginx logs are plain access logs, which is good practice for log pipelines.
3. **APM:** instrument the backend (`ddtrace-run gunicorn ...` or Single Step Instrumentation / admission-controller injection with no image change). Postgres calls should show up as DB spans.
4. **Postgres:** try the Postgres integration via Autodiscovery annotations on the `postgres` pod, then Database Monitoring.
5. **Frontend:** nginx integration (status endpoint), and optionally RUM in `frontend/index.html`.
6. **Tags:** set Unified Service Tags (`DD_ENV`, `DD_SERVICE`, `DD_VERSION`) as labels/env on each Deployment.
7. **Monitors and dashboards:** alert on `/api/debug/error` error rate and `/api/debug/slow` latency; build a service map across frontend -> backend -> postgres.

Note: `k8s/postgres.yaml` contains a demo-only password in a Secret. Don't reuse it for anything real.
