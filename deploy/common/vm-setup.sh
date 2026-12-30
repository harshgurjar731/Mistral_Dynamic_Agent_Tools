#!/usr/bin/env bash
# One-time preparation of a fresh Ubuntu VM: Docker Engine + Compose plugin,
# gVisor for the code runner, a swap file, and unattended security updates.
# Safe to re-run (run it again on a VM set up before the runner was added).
# The part every cloud shares; run it through the cloud's own script:
#
#   bash deploy/azure/vm-setup.sh      or      bash deploy/gcp/vm-setup.sh
#   newgrp docker          # or log out and back in
set -euo pipefail

if ! command -v docker >/dev/null 2>&1; then
  sudo apt-get update
  sudo apt-get install -y ca-certificates curl git
  sudo install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  sudo chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi

sudo systemctl enable --now docker
# usermod only knows accounts in /etc/passwd; Google's OS Login accounts are not
# there, and gpasswd accepts them.
sudo usermod -aG docker "$USER" 2>/dev/null || sudo gpasswd -a "$USER" docker

# gVisor (runsc): the runner runs every piece of generated code in its own
# gVisor container (design §5.2). Registered as a Docker runtime named runsc.
if ! command -v runsc >/dev/null 2>&1; then
  curl -fsSL https://gvisor.dev/archive.key | sudo gpg --dearmor --yes -o /usr/share/keyrings/gvisor-archive-keyring.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/gvisor-archive-keyring.gpg] https://storage.googleapis.com/gvisor/releases release main" \
    | sudo tee /etc/apt/sources.list.d/gvisor.list >/dev/null
  sudo apt-get update
  sudo apt-get install -y runsc
fi
if ! sudo docker info --format '{{json .Runtimes}}' | grep -q runsc; then
  sudo runsc install
  sudo systemctl restart docker
fi

# The frontend build is memory-hungry; swap keeps smaller VM sizes from OOM-ing.
if ! swapon --show | grep -q /swapfile; then
  sudo fallocate -l 4G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile
  sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

sudo apt-get install -y unattended-upgrades
sudo dpkg-reconfigure -f noninteractive unattended-upgrades
