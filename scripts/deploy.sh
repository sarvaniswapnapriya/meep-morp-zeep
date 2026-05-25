#!/usr/bin/env bash
# deploy.sh — builds the Docker image inside minikube and deploys everything
# Usage: bash scripts/deploy.sh

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_DIR"

echo "🔍 Checking minikube status..."
if ! minikube status | grep -q "Running"; then
  echo "Starting minikube..."
  minikube start --driver=docker --cpus=2 --memory=2048
fi

echo "🐳 Pointing Docker daemon to minikube..."
eval "$(minikube docker-env)"

echo "🏗️  Building orders-service image..."
docker build -t orders-service:latest orders-service/

echo "📦 Applying Kubernetes manifests..."
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/redis.yaml
kubectl apply -f k8s/orders-service.yaml

echo ""
echo "⏳ Waiting for Redis to be ready..."
kubectl wait --for=condition=available deployment/redis \
  -n demo --timeout=60s

echo ""
echo "⏳ Waiting 15s for orders-service pods to start (they will likely fail)..."
sleep 15

echo ""
echo "📋 Pod status:"
kubectl get pods -n demo

echo ""
echo "📜 orders-service logs (showing Redis connection failures):"
kubectl logs deployment/orders-service -n demo --tail=20 2>/dev/null || \
  kubectl logs -n demo -l app=orders-service --tail=20

echo ""
echo "✅ Demo environment deployed."
echo "   Redis is running at hostname: redis"
echo "   orders-service is trying to connect to: redis-prd (typo — it will fail)"
echo ""
echo "Run the agent:"
echo "  cd agent && python agent.py"
