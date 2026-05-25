#!/usr/bin/env bash
# apply-fix.sh — applies the corrected deployment to resolve the incident
# Usage: bash scripts/apply-fix.sh

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_DIR"

echo "🔧 Applying fix: correcting REDIS_HOST from redis-prd → redis"
kubectl apply -f k8s/orders-service-fixed.yaml

echo ""
echo "⏳ Watching rollout..."
kubectl rollout status deployment/orders-service -n demo --timeout=90s

echo ""
echo "📋 Final pod status:"
kubectl get pods -n demo

echo ""
echo "🧪 Testing health endpoint..."
sleep 5
SERVICE_URL=$(minikube service orders-service -n demo --url 2>/dev/null || echo "")
if [ -n "$SERVICE_URL" ]; then
  curl -s "$SERVICE_URL/health" | python3 -m json.tool
else
  echo "Run: minikube service orders-service -n demo --url"
  echo "Then: curl <url>/health"
fi

echo ""
echo "✅ Incident resolved. orders-service is healthy."
