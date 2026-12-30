#!/usr/bin/env bash
# Build and (re)start the production stack on a Google Cloud VM. Run from the
# repo root after every `git pull`. The work is in deploy/common/deploy.sh; this
# only looks up the VM's external IP the Google way and names the worker.
#
#   bash deploy/gcp/deploy.sh
set -euo pipefail

VM_PUBLIC_IP=$(curl -fs --max-time 3 -H "Metadata-Flavor: Google" \
  "http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip" || true)
export VM_PUBLIC_IP
export NEW_DEPLOYMENT_NAME=gcp-vm
export VM_SETUP_SCRIPT=deploy/gcp/vm-setup.sh

# A deploy/.env copied from the Azure VM keeps its worker name.
if grep -qE '^DEPLOYMENT_NAME=azure-vm\s*$' "$(dirname "$0")/../.env" 2>/dev/null; then
  echo "WARNING: DEPLOYMENT_NAME is azure-vm in deploy/.env. If the Azure VM still runs with the same"
  echo "         Mistral key, both VMs pick up each other's workflow runs. Use another name, e.g. gcp-vm."
fi

exec bash "$(dirname "$0")/../common/deploy.sh"
