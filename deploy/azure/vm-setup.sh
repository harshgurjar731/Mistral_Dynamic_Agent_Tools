#!/usr/bin/env bash
# One-time preparation of a fresh Ubuntu VM on Azure. Safe to re-run.
# The work is in deploy/common/vm-setup.sh.
#
#   bash deploy/azure/vm-setup.sh
#   newgrp docker          # or log out and back in
set -euo pipefail

bash "$(dirname "$0")/../common/vm-setup.sh"

echo "Docker installed. Run 'newgrp docker' (or re-login), then bash deploy/azure/deploy.sh"
