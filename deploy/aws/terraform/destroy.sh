#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
echo "==> Destroying all InferGate AWS demo resources to prevent ongoing charges..."
terraform destroy -auto-approve
