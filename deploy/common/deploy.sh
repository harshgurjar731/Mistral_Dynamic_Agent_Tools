#!/usr/bin/env bash
# Build and (re)start the production stack on the VM: the part every cloud
# shares. Run it through the cloud's own script, after every `git pull`:
#
#   bash deploy/azure/deploy.sh      or      bash deploy/gcp/deploy.sh
#
# Containers restart automatically on reboot. The cloud's script passes:
#   VM_PUBLIC_IP          replaces <vm-public-ip> in deploy/.env (may be empty)
#   NEW_DEPLOYMENT_NAME   DEPLOYMENT_NAME for a newly created deploy/.env
#   VM_SETUP_SCRIPT       the setup script named in messages
set -euo pipefail

VM_PUBLIC_IP="${VM_PUBLIC_IP:-}"
NEW_DEPLOYMENT_NAME="${NEW_DEPLOYMENT_NAME:-}"
VM_SETUP_SCRIPT="${VM_SETUP_SCRIPT:-deploy/common/vm-setup.sh}"

cd "$(dirname "$0")/.."          # -> deploy/
ENV_FILE=.env

if [ ! -f "$ENV_FILE" ]; then
  cp .env.example "$ENV_FILE"
  if [ -n "$NEW_DEPLOYMENT_NAME" ]; then
    sed -i "s|^DEPLOYMENT_NAME=.*|DEPLOYMENT_NAME=$NEW_DEPLOYMENT_NAME|" "$ENV_FILE"
  fi
  echo "Created deploy/$ENV_FILE from the template."
fi

set_if_empty() {  # key value — fills an empty KEY= line, or adds the key when an older .env lacks it
  if grep -qE "^$1=\s*$" "$ENV_FILE"; then
    sed -i "s|^$1=.*|$1=$2|" "$ENV_FILE"
    echo "Generated $1"
  elif ! grep -qE "^$1=" "$ENV_FILE"; then
    printf '\n%s=%s\n' "$1" "$2" >> "$ENV_FILE"
    echo "Generated $1"
  fi
}

set_if_empty NEO4J_PASSWORD "$(openssl rand -hex 16)"
# A Fernet key is 32 random bytes, url-safe base64 encoded.
set_if_empty REMOTE_SERVER_SECRET_KEY "$(openssl rand -base64 32 | tr '+/' '-_')"
set_if_empty VAULT_MASTER_KEYS "$(openssl rand -base64 32 | tr '+/' '-_')"
# The runner and the gateway's run tokens (code steps), and the copy server's password.
set_if_empty RUNNER_TOKEN "$(openssl rand -hex 32)"
set_if_empty GATEWAY_TOKEN_KEY "$(openssl rand -hex 32)"
set_if_empty COPY_DB_PASSWORD "$(openssl rand -hex 16)"

if [ -n "$VM_PUBLIC_IP" ]; then
  sed -i "s|<vm-public-ip>|$VM_PUBLIC_IP|g" "$ENV_FILE"
fi

if ! grep -qE "^MISTRAL_API_KEY=.+" "$ENV_FILE"; then
  echo "MISTRAL_API_KEY is empty — edit deploy/$ENV_FILE and run this script again."
  exit 1
fi

# The backend container runs as a non-root user (uid 10001) and writes compiled
# workflows into the repo's mistral_workflows/ directory. Open up only what we
# own (the directory, files from git): files the container compiled belong to
# its user, who can already write them, and we are not allowed to chmod them.
mkdir -p ../mistral_workflows
find ../mistral_workflows -user "$(id -u)" -exec chmod a+rwX {} +

# Generated code runs in gVisor (runsc). Without it (vm-setup.sh not re-run since
# the runner was added), fall back to plain Docker containers and say so.
if ! grep -qE "^RUNNER_ISOLATION=" "$ENV_FILE"; then
  if docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q runsc; then
    printf '\nRUNNER_ISOLATION=gvisor\n' >> "$ENV_FILE"
  else
    printf '\nRUNNER_ISOLATION=docker\n' >> "$ENV_FILE"
    echo "WARNING: gVisor (runsc) is not installed: generated code runs in plain Docker containers."
    echo "         Run 'bash $VM_SETUP_SCRIPT', set RUNNER_ISOLATION=gvisor in deploy/.env, deploy again."
  fi
fi

# The runner's files go into the backend image too: deployment packages ship
# them, and the backend finds them at backend/runner (git-ignored copy).
rm -rf ../backend/runner
mkdir -p ../backend/runner
cp -r ../runner/entrypoint.py ../runner/ports ../runner/service ../backend/runner/
find ../backend/runner -name __pycache__ -prune -exec rm -rf {} +

# The image every code step runs in (runner/Dockerfile.base).
docker build -q -t runner-base:latest -f ../runner/Dockerfile.base ../runner >/dev/null
echo "Built the step image runner-base:latest"

docker compose up -d --build --remove-orphans
docker image prune -f >/dev/null

# Every activity runs in the runner: say now, not at the first build, when it
# cannot start code (no docker command in its image, gVisor missing, ...).
runner_health=""
for _ in $(seq 1 20); do
  runner_health=$(docker compose exec -T runner python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9100/v1/health', timeout=4).read().decode())" 2>/dev/null || true)
  case "$runner_health" in *'"status":"ok"'*|*'"status": "ok"'*) break ;; esac
  sleep 3
done
case "$runner_health" in
  *'"status":"ok"'*|*'"status": "ok"'*) echo "Runner: ready" ;;
  *) echo "WARNING: the runner cannot run code, so every activity will fail: ${runner_health:-no answer}"
     echo "         See: cd deploy && docker compose logs runner" ;;
esac

echo
docker compose ps
echo
echo "Deployed. Open: $(grep -E '^PUBLIC_URL=' "$ENV_FILE" | cut -d= -f2-)"
echo "Logs: cd deploy && docker compose logs -f backend"
