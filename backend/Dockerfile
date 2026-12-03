FROM python:3.12-slim
WORKDIR /srv
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./backend/app
COPY frontend ./frontend
ENV FRONTEND_DIR=/srv/frontend PYTHONUNBUFFERED=1
RUN useradd -m vg && chown -R vg /srv
USER vg
WORKDIR /srv/backend
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
