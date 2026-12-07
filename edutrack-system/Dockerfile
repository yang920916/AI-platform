# ---------------------------------------------------------------------------
# Stage 1：建置前端 SPA（edutrack-system/frontend，Vite + React）。跟後端
# 放進同一個 Dockerfile 打包成一個映像檔，部署時不用另外跑一套前端建置
# 流程；這個 stage 的產物只留 dist/，node_modules／原始碼不會進到最終的
# Python 執行環境（見下面 Stage 2 只 COPY --from 這裡的 /frontend/dist）。
# 本機單獨跑後端開發/測試（backend/main.py 用 uvicorn 直接啟動）不會經過
# 這個 stage，main.py 已經處理 frontend_dist 目錄不存在時照常啟動。
# ---------------------------------------------------------------------------
FROM node:20-slim AS frontend-builder
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---------------------------------------------------------------------------
# Stage 2：Python 後端。
# ---------------------------------------------------------------------------
FROM python:3.11-slim

WORKDIR /app

# 容器預設是 UTC，不會自動跟著主機時區走，明確裝 tzdata 並設定 TZ，
# 讓 datetime.now().astimezone() 能正確抓到本地時區（台灣，UTC+8）。
#
# fonts-noto-cjk：backend/pdf_merge.py 產生彙總 PDF 封面頁時要畫繁體中文
# 字（工號/姓名/訓練活動名稱…），Pillow 沒有內建 CJK 字型，需要系統上
# 裝一套涵蓋中文的字型才畫得出來，不是方塊字。這裡沒有安裝 LibreOffice
# 或任何 docx→PDF 轉檔工具——那個功能（原本 apps-script/Convert.gs 的
# docx 自動轉 PDF）已經跟使用者確認要整個拿掉，不在這次移植範圍內；
# docx/doc 附件只會被原封不動複製進紀錄的附件資料夾，不會被轉檔或
# 合併進彙總 PDF。
ENV TZ=Asia/Taipei
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    tzdata \
    fonts-noto-cjk \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY . .
COPY --from=frontend-builder /frontend/dist ./frontend_dist

EXPOSE 8003

# --proxy-headers／--forwarded-allow-ips="*"：同 central-iam/pii-system
# 的理由，讓 uvicorn 信任反向代理送來的來源 IP／協定標頭；8003 只綁在
# 127.0.0.1（見根目錄 compose.yaml 的 port 映射慣例），只有同一台主機上
# 的 Nginx 或本機使用者連得到。
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8003", "--proxy-headers", "--forwarded-allow-ips=*"]
