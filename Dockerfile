FROM python:3.15-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DJANGO_SETTINGS_MODULE=config.settings.production
WORKDIR /app
RUN groupadd --system versity && useradd --system --gid versity versity
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
COPY --chown=versity:versity apps apps
COPY --chown=versity:versity config config
COPY --chown=versity:versity manage.py pyproject.toml ./
RUN mkdir -p /app/private-media /app/staticfiles && chown versity:versity /app/private-media /app/staticfiles
USER versity
EXPOSE 8000
CMD ["sh", "-c", "python manage.py migrate --noinput && exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 1 --timeout 60 --access-logfile -"]
