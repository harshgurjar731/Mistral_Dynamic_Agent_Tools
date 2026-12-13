# Deployment image for a packaged workflow's worker.
#
# Context is the package's backend/ directory: the backend source plus the
# bundled tool code (app/bundled_tools/), bootstrap_deploy.py and its manifest.
# 3.12+: mistralai-workflows publishes no release for 3.11.
FROM python:3.12-slim
WORKDIR /app

# constraints.tx[t]: the file is optional (PACKAGE_PIN_VERSIONS); the pattern
# lets COPY succeed without it.
COPY requirements.txt requirements-workflows.txt requirements-tools.txt constraints.tx[t] ./
# Every Mistral package is pinned (requirements*.txt): an unpinned install
# would pick up a new major SDK and break the compiled workflow module.
# constraints.txt holds the exact versions the platform runs; when that set
# cannot be installed here, the newest compatible versions are used instead.
RUN set -e; REQS="-r requirements.txt -r requirements-workflows.txt -r requirements-tools.txt"; \
    if [ -f constraints.txt ]; then \
      pip install --no-cache-dir -c constraints.txt $REQS \
      || { echo "WARNING: the platform's pinned versions could not be installed; installing the newest compatible versions"; \
           pip install --no-cache-dir $REQS; }; \
    else \
      pip install --no-cache-dir $REQS; \
    fi

COPY . .

ENV WORKFLOWS_DIR=/mistral_workflows
VOLUME ["/mistral_workflows"]

# Agents first (reused by name, so every restart is cheap), then the worker.
CMD ["sh", "-c", "python bootstrap_deploy.py && exec python -m app.services.mistral_worker"]
