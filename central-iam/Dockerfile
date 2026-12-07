FROM python:3.11-slim

WORKDIR /app

# 容器預設是 UTC，不會自動跟著主機時區走，導致畫面上的時間戳記（例如工作
# 佇列的加入時間）跟使用者實際所在時區（台灣，UTC+8）對不上。明確裝
# tzdata 並設定 TZ，讓 datetime.now().astimezone() 能正確抓到本地時區。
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

EXPOSE 8000

# --proxy-headers 讓 uvicorn 讀取反向代理傳來的 X-Forwarded-For/-Proto，把
# request.client.host 換成使用者真實 IP，登入稽核紀錄（iam.audit_logs.
# source_ip）才不會全部變成代理自己的 IP。--forwarded-allow-ips="*" 在這裡
# 是安全的：8000 只綁在 127.0.0.1（見 compose.yaml 與根目錄 .env 的
# PLATFORM_BIND_ADDRESS），外部網路連不到這個 port，能送標頭進來的只有
# 同一台主機上的 Nginx（見 deploy/nginx/）或本機使用者。
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
