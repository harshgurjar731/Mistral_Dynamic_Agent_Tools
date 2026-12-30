# Deployment

The project runs in two ways from the same code:

| | Local development | Azure or Google Cloud VM (production) |
|---|---|---|
| Frontend | `npm run dev` (Vite dev server) | `frontend` container: Node SSR server |
| Backend | `uvicorn app.main:app --reload` in `backend/` | `backend` container |
| Tool service | `docker compose up` in `tool-service/` | `tool-service` container |
| Neo4j | `docker compose up -d neo4j` (repo root) | `neo4j` container |
| Routing `/api`, `/uploads`, `/health` | Vite dev proxy (`frontend/vite.config.ts`) | Caddy (`deploy/Caddyfile`) |
| Config | `backend/.env`, `tool-service/.env` | `deploy/.env` |

The frontend always calls relative URLs (`/api/...`). Locally the Vite proxy forwards them to the backend, and in production Caddy does the same, so no frontend code differs between the two. Nothing in the local workflow changed.

## Files

```
deploy/
  docker-compose.yml   full stack: proxy, frontend, backend, tool-service, runner, copydb, neo4j
  Caddyfile            reverse proxy; automatic HTTPS when SITE_ADDRESS is a domain
  .env.example         template for deploy/.env (git-ignored)
  azure/, gcp/         one folder per cloud, same three scripts in each
    create-vm.sh       creates the VM and opens ports 80/443 (Azure CLI / gcloud)
    vm-setup.sh        prepares the VM (runs common/vm-setup.sh)
    deploy.sh          looks up the VM's public IP, then runs common/deploy.sh
  common/
    vm-setup.sh        installs Docker, gVisor, swap and security updates on the VM
    deploy.sh          generates secrets, builds the step image, then builds and (re)starts the stack
backend/Dockerfile     backend + Mistral Workflows worker (Python 3.12)
frontend/Dockerfile  builds with NITRO_PRESET=node-server, runs on Node 22
```

The rest of this guide shows the Azure commands. On Google Cloud, follow [First deployment on Google Cloud](#first-deployment-on-google-cloud) and use `deploy/gcp/` wherever a later section says `deploy/azure/`.

## First deployment on Azure

**1. Create the VM.** Run this from Azure Cloud Shell, or from any shell where `az login` has been done:

```bash
RESOURCE_GROUP=mistral-agent-tools-rg LOCATION=centralindia bash deploy/azure/create-vm.sh
```

The default size is `Standard_D4s_v5` (4 vCPU, 16 GiB) running Ubuntu 24.04. You can override it with `VM_SIZE=...`. Don't go below 8 GiB of RAM, because the frontend build and Neo4j both need memory. If you create the VM in the Portal instead, open inbound ports 22, 80 and 443.

**2. Prepare the VM** (run once):

```bash
ssh azureuser@<vm-ip>
git clone <repo-url> mistral-agent-tools && cd mistral-agent-tools
bash deploy/azure/vm-setup.sh
newgrp docker
```

**3. Configure and start:**

```bash
bash deploy/azure/deploy.sh        # creates deploy/.env, then stops at MISTRAL_API_KEY
nano deploy/.env                   # set MISTRAL_API_KEY, ADMIN_EMAIL and ADMIN_INITIAL_PASSWORD
bash deploy/azure/deploy.sh        # builds and starts everything
```

On first run, `deploy.sh` fills in `NEO4J_PASSWORD`, `REMOTE_SERVER_SECRET_KEY` and `VAULT_MASTER_KEYS` with random values and puts the VM's public IP into `PUBLIC_URL` / `CORS_ORIGINS`. Back up `deploy/.env`: if you lose `REMOTE_SERVER_SECRET_KEY`, stored remote-server credentials can no longer be read, and if you lose `VAULT_MASTER_KEYS`, every value in the vault (Settings → Vault) must be entered again. Set `VAULT_ADMIN_TOKEN` too if anyone who can reach the app should not be able to change or reveal vault entries.

Open `http://<vm-ip>`.

## First deployment on Google Cloud

You need a Google Cloud project with billing turned on, and permission to create networks and VMs in it (Owner is enough).

**1. Create the VM.** Run this from Cloud Shell, or from any shell where `gcloud auth login` has been done:

```bash
PROJECT_ID=<your-project-id> ZONE=asia-south1-a bash deploy/gcp/create-vm.sh
```

It creates an `e2-standard-4` VM (4 vCPU, 16 GiB) running Ubuntu 24.04, with a 64 GB disk, a reserved IP address, and its own network. These are billed until you delete them. Common overrides:

| Variable | Default | Use |
|---|---|---|
| `MACHINE_TYPE` | `e2-standard-4` | Don't go below 8 GiB of RAM |
| `DISK_GB` | `64` | Boot disk size; all data is on this disk |
| `WEB_SOURCE_RANGES` | everyone | Who can open the app, e.g. `203.0.113.0/24` for your office |
| `SSH_SOURCE_RANGES` | Google's sign-in proxy (IAP) only | Who can reach SSH directly |

To change who has access later, run the script again with the variable set. It keeps everything that already exists.

**2. Prepare the VM** (run once):

```bash
gcloud compute ssh mistral-agent-tools --project <your-project-id> --zone asia-south1-a --tunnel-through-iap
git clone <repo-url> mistral-agent-tools && cd mistral-agent-tools
bash deploy/gcp/vm-setup.sh
newgrp docker
```

SSH goes through Google's Identity-Aware Proxy. Anyone who is not a project owner needs the roles `roles/iap.tunnelResourceAccessor` and `roles/compute.instanceAdmin.v1`. Run `vm-setup.sh` before the first deploy: it also matches Docker's packet size to Google's network, which networks created earlier don't pick up.

**3. Configure and start:**

```bash
bash deploy/gcp/deploy.sh          # creates deploy/.env, then stops at MISTRAL_API_KEY
nano deploy/.env                   # set MISTRAL_API_KEY, ADMIN_EMAIL and ADMIN_INITIAL_PASSWORD
bash deploy/gcp/deploy.sh          # builds and starts everything
```

`ADMIN_EMAIL` and `ADMIN_INITIAL_PASSWORD` create the first admin, who signs in at `/admin/login` and must then choose a new password. The secrets are generated as on Azure, so back up `deploy/.env`.

Open `http://<vm-ip>`. Set up [HTTPS](#https-with-a-domain) before real users sign in, because plain HTTP sends passwords unencrypted.

**Differences from Azure:**

- **Worker name.** A new `deploy/.env` gets `DEPLOYMENT_NAME=gcp-vm`. If you copy `deploy/.env` from an Azure VM that is still running, change this value. Two VMs with the same name and Mistral key pick up each other's workflow runs.
- **No Google credentials on the VM, unless you add them.** The script attaches no service account, so generated code cannot find any. The app needs one only for [Gemini models without an API key](#gemini-models-without-an-api-key).
- **Email.** Google blocks outgoing port 25. Use port 587 or 465 for SMTP connections.

## Gemini models without an API key

On a Google Cloud VM the app can call Gemini models on Vertex AI as the VM's own service account. No key is created, entered or stored.

**1. Create a service account for the app** with permission to call models and nothing else:

```bash
PROJECT_ID=<your-project-id>
gcloud services enable aiplatform.googleapis.com --project $PROJECT_ID
gcloud iam service-accounts create agent-tools-vm --project $PROJECT_ID
gcloud projects add-iam-policy-binding $PROJECT_ID \
  --member serviceAccount:agent-tools-vm@$PROJECT_ID.iam.gserviceaccount.com \
  --role roles/aiplatform.user
```

**Don't use the Compute Engine default service account for this.** A VM made in the Console gets it automatically, and in many projects it has the Editor role. Code the app generates runs on this VM and can use whatever the service account can.

**2. Attach it to the VM** with the `cloud-platform` access scope. The scopes a VM gets by default don't cover Vertex AI, and changing them needs a stop:

```bash
gcloud compute instances stop <vm-name> --project $PROJECT_ID --zone <zone>
gcloud compute instances set-service-account <vm-name> --project $PROJECT_ID --zone <zone> \
  --service-account agent-tools-vm@$PROJECT_ID.iam.gserviceaccount.com --scopes cloud-platform
gcloud compute instances start <vm-name> --project $PROJECT_ID --zone <zone>
```

For a new VM, pass `SERVICE_ACCOUNT=<email>` to `create-vm.sh` instead.

**3. Connect it in the app.** As a platform admin, open Settings → AI models → Models from other providers → Add models, and choose **Google Cloud**. The form shows the service account it found. Click **Get models**, tick the ones you want, test one, and choose the workspaces.

The models are then in every model list as `google-cloud:google/<model>`. Choose them in Settings in place of the Mistral models, per workspace or for all.

- **Location.** `global` is the default. Enter a region such as `europe-west4` if data must stay there; not every model is offered in every region.
- **Still on Mistral.** Reading documents (OCR), transcription, embeddings, moderation, guardrails, Mistral's built-in tools and connectors, and published Mistral Workflows need a Mistral key, so `MISTRAL_API_KEY` stays required.
- **Exported workflows** that use these models run as the service account of the VM they are deployed to. That must also be a Google Cloud VM, with access to the same project.

## HTTPS with a domain

1. Point an A record at the VM's public IP.
2. In `deploy/.env`, set:
   ```
   SITE_ADDRESS=agents.example.com
   PUBLIC_URL=https://agents.example.com
   CORS_ORIGINS=https://agents.example.com
   ```
3. Run `bash deploy/azure/deploy.sh`. Caddy gets and renews the Let's Encrypt certificate on its own. Let's Encrypt must be able to reach the VM, so the firewall has to allow everyone on port 80 or 443.

## Updating

```bash
cd mistral-agent-tools && git pull && bash deploy/azure/deploy.sh
```

After an update that adds a system requirement, such as gVisor for the code runner, run `bash deploy/azure/vm-setup.sh` first. It is safe to re-run.

Data lives in Docker volumes and survives rebuilds: the SQLite DB, Settings page values (the platform's and each workspace's own), saved defaults and versions, uploads, tools, generated documents and the Neo4j graph. Compiled workflows are written to the repo's `mistral_workflows/` directory, the same as in local development.

## Code runner and test copies

The stack also runs:

- **`runner`**: runs generated code, one container per call from the `runner-base` image, under gVisor. `deploy.sh` builds `runner-base` and copies the runner's files into the backend image, which deployment packages ship. Step containers join `runner-net`, an internal network with no internet access, where the backend's gateway is the only other service.
- **`copydb`**: a PostgreSQL server for test copies of PostgreSQL databases, used for verification on copies.

On a VM set up before the runner was added, run `bash deploy/azure/vm-setup.sh` once more; it installs gVisor (`runsc`) and registers it with Docker. If `runsc` is missing, `deploy.sh` sets `RUNNER_ISOLATION=docker` and warns: generated code then runs in plain Docker containers. After installing gVisor, change that line to `gvisor` and deploy again.

`deploy.sh` generates `RUNNER_TOKEN`, `GATEWAY_TOKEN_KEY` and `COPY_DB_PASSWORD` when they are missing, including in an existing `deploy/.env`.

Check it:

```bash
docker compose exec runner python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9100/v1/health').read().decode())"
```

The reply should show `"status": "ok"` and the isolation in use.

## Operations

```bash
cd deploy
docker compose ps                      # status and health
docker compose logs -f backend         # also: frontend, tool-service, neo4j, proxy
docker compose restart backend
docker compose down                    # stop (keeps data)
```

- **Neo4j browser.** It is only reachable through an SSH tunnel: `ssh -L 7474:localhost:7474 -L 7687:localhost:7687 azureuser@<vm-ip>`, then open `http://localhost:7474`. On Google Cloud, use the `gcloud compute ssh` command above and add `-- -L 7474:localhost:7474 -L 7687:localhost:7687`. The user is `neo4j` and the password is `NEO4J_PASSWORD` from `deploy/.env`.
- **Backups.** Snapshot the VM's OS disk in Azure, or give the Google VM's disk a daily snapshot schedule:
  ```bash
  gcloud compute resource-policies create snapshot-schedule mistral-agent-tools-daily \
    --region asia-south1 --start-time 20:00 --daily-schedule --max-retention-days 14
  gcloud compute disks add-resource-policies mistral-agent-tools \
    --zone asia-south1-a --resource-policies mistral-agent-tools-daily
  ```
  Or archive the volumes:
  `docker run --rm -v mistral-agent-tools_backend-data:/d -v $PWD:/b alpine tar czf /b/backend-data.tgz -C /d .`
  Do the same for `neo4j-data`, `tool-db`, `tool-data`, `backend-uploads` and `tool-docs`.
- **No Temporal worker.** Set `WITH_MISTRAL_WORKFLOWS=false` and `MISTRAL_WORKER_ENABLED=false` in `deploy/.env` to build a smaller backend that only runs the local DAG engine.

## Security notes

- Only ports 80 and 443 are published. The backend, tool service and Neo4j are reachable only inside the Docker network, and Neo4j is also on the VM's loopback.
- People sign in with accounts an admin creates (`/admin`). For an internal tool, also limit who can reach the VM: allow only your office/VPN IP ranges on 80/443, in the NSG on Azure or with `WEB_SOURCE_RANGES` on Google Cloud.
