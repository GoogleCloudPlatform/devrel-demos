FROM python:3.13-slim

ARG ATE_VERSION=v1.1.0

RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && curl -fsSL "https://dl.k8s.io/release/$(curl -fsSL https://dl.k8s.io/release/stable.txt)/bin/linux/amd64/kubectl" -o /usr/local/bin/kubectl \
    && curl -fsSL "https://github.com/agent-substrate/substrate/releases/download/${ATE_VERSION}/kubectl-ate-linux-amd64" -o /usr/local/bin/kubectl-ate \
    && chmod +x /usr/local/bin/kubectl /usr/local/bin/kubectl-ate \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir httpx

WORKDIR /bench
COPY bench_runner.py cluster_metrics.py generate_report.py /bench/

ENTRYPOINT ["python3", "/bench/bench_runner.py"]
