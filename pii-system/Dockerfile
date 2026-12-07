FROM python:3.11-slim

WORKDIR /app

# 容器預設是 UTC，不會自動跟著主機時區走，明確裝 tzdata 並設定 TZ，
# 讓 datetime.now().astimezone() 能正確抓到本地時區（台灣，UTC+8）。
ENV TZ=Asia/Taipei
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    tzdata \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8002

# --proxy-headers／--forwarded-allow-ips="*"：同 central-iam/Dockerfile 的
# 理由，讓 uvicorn 信任反向代理送來的來源 IP／協定標頭；8002 同樣只綁在
# 127.0.0.1，只有同一台主機上的 Nginx 或本機使用者連得到。
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8002", "--proxy-headers", "--forwarded-allow-ips=*"]
