FROM nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04

WORKDIR /app

# 容器預設是 UTC，不會自動跟著主機時區走，導致畫面上顯示的時間（開始時間、
# 工作佇列加入時間等）跟使用者實際所在時區（台灣，UTC+8）對不上。Ubuntu 的
# tzdata 安裝過程預設會跳互動式選單，DEBIAN_FRONTEND=noninteractive 避免
# build 卡住；明確設定 TZ 讓 datetime.now().astimezone() 能正確抓到本地時區。
ENV TZ=Asia/Taipei
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-venv \
    ffmpeg \
    curl \
    tzdata \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

ENV LD_LIBRARY_PATH=/usr/local/cuda/lib64:/usr/local/cuda/targets/x86_64-linux/lib:$LD_LIBRARY_PATH
# Ubuntu 基礎映像預設是 POSIX/C locale（非 UTF-8），中文檔名/輸出容易在這裡
# 出問題（ffprobe、Breeze ASR 子行程的輸出解碼）——明確指定 UTF-8 locale。
ENV LANG=C.UTF-8
ENV LC_ALL=C.UTF-8

COPY requirements.txt ./

RUN python3 -m pip install --upgrade pip \
    && python3 -m pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8001

# 透過 IAM Gateway 啟動（gateway.py 掛載 /meeting/user 與 /meeting/admin 的頁面與 API）。
# 不可改回直接執行 app.py 對外提供服務，那個入口沒有中央 IAM 保護。
#
# --proxy-headers／--forwarded-allow-ips="*"：同 central-iam/Dockerfile 的
# 理由，讓 uvicorn 信任反向代理送來的來源 IP／協定標頭；8001 同樣只綁在
# 127.0.0.1，只有同一台主機上的 Nginx 或本機使用者連得到。
CMD ["python3", "-m", "uvicorn", "gateway:gateway", "--host", "0.0.0.0", "--port", "8001", "--proxy-headers", "--forwarded-allow-ips=*"]
