#!/usr/bin/env bash
# Creates the fallinbrain production secrets and prints them sealed (safe to commit). Run on the
# VPS, as the user with kubectl access, after the Sealed Secrets controller is up:
#
#   bash seal-secrets.sh /tmp/sealed
#
# The database password is generated here. Plain values only pass through pipes: nothing is
# written to disk unencrypted. Running it again creates a NEW password: only do that together
# with the rotation steps in docs/runbook.md.
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"

out="${1:?usage: seal-secrets.sh <output-dir>}"
mkdir -p "$out"
umask 077

seal() { kubeseal --controller-namespace kube-system --format yaml; }
postgres_password="$(openssl rand -hex 24)"

kubectl create secret generic postgres-secrets --namespace fallinbrain --dry-run=client -o yaml \
  --from-literal=POSTGRES_PASSWORD="$postgres_password" | seal > "$out/postgres-secrets.yaml"

kubectl create secret generic api-secrets --namespace fallinbrain --dry-run=client -o yaml \
  --from-literal=FALLINBRAIN_DATABASE_URL="postgresql+psycopg://fallinbrain:${postgres_password}@postgres:5432/fallinbrain" \
  | seal > "$out/api-secrets.yaml"

unset postgres_password
echo "Sealed secrets written to $out:"
ls -1 "$out"
