FROM python:3.11-slim

WORKDIR /app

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

EXPOSE 8007

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8007", "--proxy-headers", "--forwarded-allow-ips=*"]
