#!/usr/bin/env bash
# One-time preparation of a fresh Ubuntu VM on Google Cloud. Safe to re-run.
# Runs deploy/common/vm-setup.sh, then matches Docker's packet size to the
# network's.
#
#   bash deploy/gcp/vm-setup.sh
#   newgrp docker          # or log out and back in
set -euo pipefail

bash "$(dirname "$0")/../common/vm-setup.sh"

# Google networks carry packets of up to 1460 bytes by default; Docker assumes
# 1500, which can make HTTPS calls and downloads from containers hang. "mtu"
# covers the default bridge (image builds), "default-network-opts" the networks
# docker compose creates. Existing networks keep their size, so run this before
# the first deploy.
DEV=$(ip -o route get 8.8.8.8 | sed -n 's/.* dev \([^ ]*\).*/\1/p')
MTU=$(cat "/sys/class/net/$DEV/mtu")
if [ "$MTU" -lt 1500 ]; then
  CHANGED=$(sudo python3 - "$MTU" "${DOCKER_DAEMON_JSON:-/etc/docker/daemon.json}" <<'PY'
import json, os, sys

mtu, path = int(sys.argv[1]), sys.argv[2]
text = open(path).read() if os.path.exists(path) else ""
config = json.loads(text) if text.strip() else {}
before = json.dumps(config, sort_keys=True)
config["mtu"] = mtu
bridge = config.setdefault("default-network-opts", {}).setdefault("bridge", {})
bridge["com.docker.network.driver.mtu"] = str(mtu)
if json.dumps(config, sort_keys=True) != before:
    with open(path, "w") as f:
        json.dump(config, f, indent=2)
        f.write("\n")
    print("yes")
PY
)
  if [ "$CHANGED" = "yes" ]; then
    sudo systemctl restart docker
    echo "Docker now uses the network's packet size ($MTU)."
  fi
fi

echo "Docker installed. Run 'newgrp docker' (or re-login), then bash deploy/gcp/deploy.sh"
