FROM python:3.11-slim

WORKDIR /app

ENV TZ=Asia/Taipei
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    git \
    tzdata \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY . .

# 以非 root 帳號執行：就算服務被攻破，也不能改動容器內的程式與系統檔案（程式檔案屬於 root、唯讀）。
# 服務執行時不寫任何檔案，所以也不產生 .pyc。
ENV PYTHONDONTWRITEBYTECODE=1
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER app

EXPOSE 8009

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8009", "--proxy-headers", "--forwarded-allow-ips=*"]
