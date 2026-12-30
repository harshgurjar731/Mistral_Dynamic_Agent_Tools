#!/usr/bin/env bash
# Build and (re)start the production stack on an Azure VM. Run from the repo
# root after every `git pull`. The work is in deploy/common/deploy.sh; this only
# looks up the VM's public IP the Azure way.
#
#   bash deploy/azure/deploy.sh
set -euo pipefail

VM_PUBLIC_IP=$(curl -fs --max-time 3 -H Metadata:true \
  "http://169.254.169.254/metadata/instance/network/interface/0/ipv4/ipAddress/0/publicIpAddress?api-version=2021-02-01&format=text" || true)
export VM_PUBLIC_IP
export VM_SETUP_SCRIPT=deploy/azure/vm-setup.sh

exec bash "$(dirname "$0")/../common/deploy.sh"
