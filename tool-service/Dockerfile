# 3.12: the same Python as the backend and the workflow workers; the Mistral
# Workflows and Agents SDKs publish no release for 3.11.
FROM python:3.12-slim
WORKDIR /app

# Install service dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install sandbox-safe libraries separately
COPY sandbox_requirements.txt .
RUN pip install --no-cache-dir -r sandbox_requirements.txt

# ruff for static analysis; mypy for the generated code's type check (verifier V2b,
# VERIFY_TYPES=auto uses pyright, else mypy, and skips the check without either).
RUN pip install --no-cache-dir ruff "mypy>=1.10"

# Non-root user for sandbox subprocess isolation
RUN useradd -m sandboxuser

COPY . .

# Create persistent directories (volume mount targets)
RUN mkdir -p dynamic_tools db documents \
    && chown sandboxuser:sandboxuser dynamic_tools db documents

EXPOSE 9000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "9000"]
