#!/usr/bin/env bash
# Create an Ubuntu VM on Google Cloud with a fixed IP and ports 80/443 open.
# Run from Cloud Shell, or any machine where `gcloud auth login` has been done.
# The project needs billing turned on.
#
#   PROJECT_ID=my-project ZONE=asia-south1-a bash deploy/gcp/create-vm.sh
#
# Every setting below can be overridden with an environment variable.
# Safe to re-run: what already exists is kept, and a firewall rule changes only
# when its *_SOURCE_RANGES variable is given.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
if [ -z "$PROJECT_ID" ] || [ "$PROJECT_ID" = "(unset)" ]; then
  echo "Set the project: PROJECT_ID=<your-project-id> bash deploy/gcp/create-vm.sh" >&2
  exit 1
fi
ZONE="${ZONE:-asia-south1-a}"
REGION="${ZONE%-*}"
VM_NAME="${VM_NAME:-mistral-agent-tools}"
# 4 vCPU / 16 GiB: Neo4j + two Python services + the frontend build fit comfortably.
MACHINE_TYPE="${MACHINE_TYPE:-e2-standard-4}"
DISK_GB="${DISK_GB:-64}"
DISK_TYPE="${DISK_TYPE:-pd-balanced}"
IMAGE_FAMILY="${IMAGE_FAMILY:-ubuntu-2404-lts-amd64}"
IMAGE_PROJECT="${IMAGE_PROJECT:-ubuntu-os-cloud}"
# The VM gets its own network: the project's default network, where there is one,
# usually lets the whole internet reach SSH.
NETWORK="${NETWORK:-$VM_NAME-net}"
SUBNET="${SUBNET:-$VM_NAME-subnet}"
SUBNET_RANGE="${SUBNET_RANGE:-10.10.0.0/24}"
ADDRESS_NAME="${ADDRESS_NAME:-$VM_NAME-ip}"
# Who may open the app, and who may reach SSH, as comma-separated ranges.
# SSH defaults to Google's Identity-Aware Proxy, which checks the Google account.
WEB_SOURCE_RANGES="${WEB_SOURCE_RANGES:-}"      # new rule: 0.0.0.0/0 (everyone)
SSH_SOURCE_RANGES="${SSH_SOURCE_RANGES:-}"      # new rule: 35.235.240.0/20 (IAP)

# The app needs no Google account to run. To use Gemini models without an API key
# (Settings -> AI models -> Google Cloud), give the email of a service account that
# has the role roles/aiplatform.user and no other: code the app generates can use it.
SERVICE_ACCOUNT="${SERVICE_ACCOUNT:-}"

gc() { gcloud --project "$PROJECT_ID" --quiet "$@"; }
exists() { gc compute "$@" >/dev/null 2>&1; }

allow() {  # rule-name ports ranges-given ranges-for-a-new-rule
  if ! exists firewall-rules describe "$1"; then
    gc compute firewall-rules create "$1" --network "$NETWORK" --direction INGRESS \
      --action allow --rules "$2" --source-ranges "${3:-$4}" --target-tags "$VM_NAME"
  elif [ -n "$3" ]; then
    gc compute firewall-rules update "$1" --source-ranges "$3"
  fi
}

gc services enable compute.googleapis.com iap.googleapis.com
if [ -n "$SERVICE_ACCOUNT" ]; then
  gc services enable aiplatform.googleapis.com
  IDENTITY=(--service-account "$SERVICE_ACCOUNT" --scopes cloud-platform)
else
  IDENTITY=(--no-service-account --no-scopes)
fi

exists networks describe "$NETWORK" \
  || gc compute networks create "$NETWORK" --subnet-mode custom
exists networks subnets describe "$SUBNET" --region "$REGION" \
  || gc compute networks subnets create "$SUBNET" --network "$NETWORK" \
       --region "$REGION" --range "$SUBNET_RANGE"

allow "$VM_NAME-web" tcp:80,tcp:443 "$WEB_SOURCE_RANGES" 0.0.0.0/0
allow "$VM_NAME-ssh" tcp:22 "$SSH_SOURCE_RANGES" 35.235.240.0/20

# A reserved address: the default one changes when the VM is stopped and started.
exists addresses describe "$ADDRESS_NAME" --region "$REGION" \
  || gc compute addresses create "$ADDRESS_NAME" --region "$REGION"
IP=$(gc compute addresses describe "$ADDRESS_NAME" --region "$REGION" --format 'value(address)')

# Without SERVICE_ACCOUNT the VM has none, so the code the app generates finds no
# Google credentials on the VM's metadata address.
exists instances describe "$VM_NAME" --zone "$ZONE" \
  || gc compute instances create "$VM_NAME" \
       --zone "$ZONE" \
       --machine-type "$MACHINE_TYPE" \
       --image-family "$IMAGE_FAMILY" --image-project "$IMAGE_PROJECT" \
       --boot-disk-size "${DISK_GB}GB" --boot-disk-type "$DISK_TYPE" \
       --network "$NETWORK" --subnet "$SUBNET" --address "$IP" \
       --tags "$VM_NAME" \
       "${IDENTITY[@]}"

echo
echo "VM ready: $VM_NAME ($IP)"
echo "Next:"
echo "  gcloud compute ssh $VM_NAME --project $PROJECT_ID --zone $ZONE --tunnel-through-iap"
echo "  git clone <your-repo-url> mistral-agent-tools && cd mistral-agent-tools"
echo "  bash deploy/gcp/vm-setup.sh && newgrp docker"
echo "  bash deploy/gcp/deploy.sh"
