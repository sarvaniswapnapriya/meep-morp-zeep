#!/usr/bin/env bash
# setup-repo.sh
# Run once after creating your GitHub repo.
# Creates a realistic 3-commit history:
#   1. Initial working deployment (REDIS_HOST=redis)
#   2. A non-related app update
#   3. The broken deployment commit (REDIS_HOST=redis-prd)
#
# Usage: bash scripts/setup-repo.sh

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_DIR"

echo "📁 Initialising git repo at $REPO_DIR"

git init
git branch -M main

# ── Commit 1: initial working deployment ──────────────────────────────────────
cat > k8s/orders-service.yaml << 'YAML'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-service
  namespace: demo
  labels:
    app: orders-service
    version: "1.0.0"
spec:
  replicas: 2
  selector:
    matchLabels:
      app: orders-service
  template:
    metadata:
      labels:
        app: orders-service
    spec:
      containers:
        - name: orders-service
          image: orders-service:latest
          imagePullPolicy: Never
          ports:
            - containerPort: 3000
          env:
            - name: PORT
              value: "3000"
            - name: REDIS_HOST
              value: "redis"
            - name: REDIS_PORT
              value: "6379"
          readinessProbe:
            httpGet:
              path: /ready
              port: 3000
            initialDelaySeconds: 5
            periodSeconds: 5
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /health
              port: 3000
            initialDelaySeconds: 10
            periodSeconds: 10
            failureThreshold: 5
          resources:
            requests:
              memory: "64Mi"
              cpu: "50m"
            limits:
              memory: "128Mi"
              cpu: "200m"
---
apiVersion: v1
kind: Service
metadata:
  name: orders-service
  namespace: demo
spec:
  type: NodePort
  selector:
    app: orders-service
  ports:
    - port: 80
      targetPort: 3000
      nodePort: 30080
YAML

git add -A
git commit -m "feat: initial orders-service deployment (v1.0.0)"

# ── Commit 2: unrelated change (README) ───────────────────────────────────────
cat > README.md << 'MD'
# k8s-incident-demo

Demo microservices stack for AI-powered incident response.

## Services
- **orders-service** — Express.js order management API backed by Redis
- **redis** — Ephemeral cache for order state

## Namespace
All resources live in the `demo` namespace.
MD

git add README.md
git commit -m "docs: add README"

# ── Commit 3: broken deployment (the incident commit) ─────────────────────────
cat > k8s/orders-service.yaml << 'YAML'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-service
  namespace: demo
  labels:
    app: orders-service
    version: "1.0.1"
  annotations:
    change-cause: "feat: switch to production Redis endpoint"
spec:
  replicas: 2
  selector:
    matchLabels:
      app: orders-service
  template:
    metadata:
      labels:
        app: orders-service
    spec:
      containers:
        - name: orders-service
          image: orders-service:latest
          imagePullPolicy: Never
          ports:
            - containerPort: 3000
          env:
            - name: PORT
              value: "3000"
            - name: REDIS_HOST
              value: "redis-prd"
            - name: REDIS_PORT
              value: "6379"
          readinessProbe:
            httpGet:
              path: /ready
              port: 3000
            initialDelaySeconds: 5
            periodSeconds: 5
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /health
              port: 3000
            initialDelaySeconds: 10
            periodSeconds: 10
            failureThreshold: 5
          resources:
            requests:
              memory: "64Mi"
              cpu: "50m"
            limits:
              memory: "128Mi"
              cpu: "200m"
---
apiVersion: v1
kind: Service
metadata:
  name: orders-service
  namespace: demo
spec:
  type: NodePort
  selector:
    app: orders-service
  ports:
    - port: 80
      targetPort: 3000
      nodePort: 30080
YAML

git add k8s/orders-service.yaml
git commit -m "feat: switch to production Redis endpoint (redis-prd)"

echo ""
echo "✅ Git history created — 3 commits"
echo ""
echo "Now push to GitHub:"
echo "  git remote add origin https://github.com/YOUR_USERNAME/k8s-incident-demo.git"
echo "  git push -u origin main"
