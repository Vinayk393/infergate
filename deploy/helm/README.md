# InferGate Local Kubernetes (`kind`) Deployment

## 1. Create `kind` Cluster & Load Images
```bash
kind create cluster --name infergate
docker compose build upstream-mock gateway-cpp worker-py
kind load docker-image infergate-upstream-mock:latest infergate-gateway-cpp:latest infergate-worker-py:latest --name infergate
```

## 2. Install & Verify Helm Release
```bash
helm lint deploy/helm/infergate
helm upgrade --install infergate deploy/helm/infergate --set apiKey=infergate-local-key
kubectl get pods -w
```

## 3. Rolling Update & Rollback Drill
```bash
# Trigger rolling update
helm upgrade infergate deploy/helm/infergate --set gateway.workerThreads=32 --set apiKey=infergate-local-key
kubectl rollout status deployment/infergate-gateway

# Rollback to previous revision
helm rollback infergate 1
kubectl rollout status deployment/infergate-gateway
```
