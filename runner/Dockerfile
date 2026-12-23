# The runner service. It starts one step container per invocation through the
# host's Docker (mount /var/run/docker.sock), so it needs the docker CLI.
#
# The CLI is copied from Docker's own image: a static binary for this
# platform. Debian's docker.io package, installed without recommends, no
# longer contains the docker command (it moved to docker-cli), and a runner
# without it fails every step with "Docker is not installed or not on PATH".
# The CLI negotiates the API version with the host's daemon.
FROM docker:27-cli AS docker-cli

FROM python:3.11-slim
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
RUN docker --version
WORKDIR /runner
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 9100
CMD ["uvicorn", "service.main:app", "--host", "0.0.0.0", "--port", "9100"]
