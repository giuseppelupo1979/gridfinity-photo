FROM node:22-slim AS frontend
WORKDIR /app/frontend
COPY frontend/package*.json ./
RUN npm install
COPY frontend .
RUN npm run build

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend backend
# le coordinate del tappetino servono a ogni stima di posa, e il PDF è scaricabile
# dall'interfaccia: senza assets/ la scansione non parte nemmeno
COPY assets assets
COPY --from=frontend /app/frontend/dist frontend/dist
RUN mkdir jobs
EXPOSE 8000
# --proxy-headers: dietro Caddy lo schema reale è https, e senza questo l'URL del
# QR uscirebbe in http
CMD ["uvicorn","backend.app.main:app","--host","0.0.0.0","--port","8000", \
     "--proxy-headers","--forwarded-allow-ips","*"]

