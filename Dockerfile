FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    FLASK_APP=app.py

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --create-home campus \
    && mkdir -p /app/uploads \
    && chown -R campus:campus /app/uploads

COPY --chown=campus:campus . ./

USER campus
EXPOSE 5000
CMD ["flask", "run", "--host=0.0.0.0", "--port=5000"]
