FROM python:3.11-slim

WORKDIR /app

ENV TZ=Asia/Taipei
# curl：compose 的 healthcheck 用。ffmpeg：母機收到長音檔要先切片再派給客體，沒有推論也需要。
# libgomp1：本機推論（faster-whisper）才用得到，體積很小就一併裝。
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    tzdata \
    ffmpeg \
    libgomp1 \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-local-inference.txt ./
# 預設只裝輕量依賴（母機只做調度）。母機自己也要跑語音推論時：
#   docker compose build --build-arg INSTALL_LOCAL_INFERENCE=true compute-center
ARG INSTALL_LOCAL_INFERENCE=false
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt \
    && if [ "$INSTALL_LOCAL_INFERENCE" = "true" ]; then \
         pip install --no-cache-dir -r requirements-local-inference.txt; \
       fi

COPY app/ ./app/

EXPOSE 8090
ENV PORT=8090

# --proxy-headers：Nginx 在前面時，才拿得到使用者真正的 scheme（組 OAuth redirect_uri）
# 與客體的來源 IP（客體自動報到要靠它推算位址）。
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips=*"]
