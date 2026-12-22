# The runner service. It starts one step container per invocation through the
# host's Docker (mount /var/run/docker.sock), so it needs the docker CLI.
FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends docker.io \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /runner
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 9100
CMD ["uvicorn", "service.main:app", "--host", "0.0.0.0", "--port", "9100"]
