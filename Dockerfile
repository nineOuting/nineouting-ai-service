# syntax=docker/dockerfile:1.7
FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS native
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends build-essential ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN python - <<'FETCH'
import hashlib,urllib.request
url='https://www.sqlite.org/2026/sqlite-autoconf-3540100.tar.gz'
data=urllib.request.urlopen(url).read()
assert hashlib.sha3_256(data).hexdigest()=='b6ced585c750916b1052667239a12c25a7ff34e7f06e1e6e01ecb0427657d9c4'
open('/tmp/sqlite.tar.gz','wb').write(data)
FETCH
RUN mkdir /tmp/sqlite && tar -xzf /tmp/sqlite.tar.gz -C /tmp/sqlite --strip-components=1
WORKDIR /tmp/sqlite
RUN ./configure --prefix=/usr/local --enable-fts5 --enable-session \
 && make -j4 && make install && ldconfig
WORKDIR /
RUN rm -rf /tmp/sqlite /tmp/sqlite.tar.gz
ENV LD_LIBRARY_PATH=/usr/local/lib

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Apply available Debian security updates while keeping the Python/runtime constraints unchanged.
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 층 순서는 잘 안 바뀌는 것부터. 코드만 고치면 의존성과 모델을 다시 받지 않는다

# 1) 요약 서버 의존성
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 2) RAG 의존성. torch 는 CPU 전용 색인에서 먼저 받는다 (기본 색인은 GPU 용 파일까지 받아 이미지가 크게 늘어남)
COPY rag/requirements.txt rag/requirements.txt
RUN pip install --no-cache-dir torch==2.14.1 --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir -r rag/requirements.txt

# 2-1) 회의록 초안 의존성. 지금은 RAG 와 같은 패키지라 새로 받는 것은 없다
COPY minutes/requirements.txt minutes/requirements.txt
RUN pip install --no-cache-dir -r minutes/requirements.txt

# 2-2) RAG·회의록 초안 공용 코드(shared/) 의존성. AI 호출용 openai
COPY shared/requirements.txt shared/requirements.txt
RUN pip install --no-cache-dir -r shared/requirements.txt

# Patch packaging tools retained by Python dependencies; model/runtime versions stay unchanged.
RUN python -m pip install --no-cache-dir --upgrade \
    setuptools==84.2.1 wheel==0.48.0 jaraco.context==6.1.2

# 3) 임베딩 모델. revision 고정으로 받고 sha256 을 확인한다. 실행 사용자가 바뀌어도 같은 곳을 찾도록 /models 로 고정
ENV HF_HUB_CACHE=/models
COPY rag/__init__.py rag/config.py rag/embedding.py rag/fetch_model.py rag/
RUN python -m rag.fetch_model && chmod -R a+rX /models
ENV HF_HUB_OFFLINE=1

# 4) 코드 (커밋마다 바뀌는 부분이라 맨 뒤)
COPY summary/ summary/
COPY server/ server/
COPY shared/ shared/
COPY rag/ rag/
COPY minutes/ minutes/



FROM ubuntu:24.04@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b AS runtime-builder
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends ca-certificates tzdata libc6 \
    libssl3t64 libbz2-1.0 libffi8 libgcc-s1 libgomp1 libstdc++6 zlib1g liblzma5 \
    libdb5.3t64 libgdbm6t64 libgdbm-compat4t64 libcrypt1 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=native /usr/local/ /usr/local/
ENV PATH=/usr/local/bin:$PATH LD_LIBRARY_PATH=/usr/local/lib
# Package installation belongs to the build stage, not the service runtime.
RUN python -m pip uninstall --yes pip \
 && python -c "import pathlib, shutil, sysconfig; shutil.rmtree(pathlib.Path(sysconfig.get_path('stdlib')) / 'ensurepip')"
COPY collect_runtime.py /tmp/collect_runtime.py
RUN python /tmp/collect_runtime.py

FROM scratch
COPY --from=runtime-builder /runtime/ /
COPY --from=runtime-builder /usr/local/ /usr/local/
COPY --from=native /app/ /app/
ENV PATH=/usr/local/bin:/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    LD_LIBRARY_PATH=/usr/local/lib HOME=/tmp SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
WORKDIR /app
USER 10001:10001
COPY --from=native /models/ /models/
ENV HF_HUB_CACHE=/models HF_HUB_OFFLINE=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=60s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=2)"]
CMD ["uvicorn", "server.main:app", "--host", "0.0.0.0", "--port", "8000"]
