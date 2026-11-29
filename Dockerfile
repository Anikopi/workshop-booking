FROM python:3.12-slim
WORKDIR /srv/studio
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py *.sql *.html *.css *.js *.json *.webp ./
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --create-home studio && chown studio:studio /srv/studio
USER studio
EXPOSE 8000
CMD ["waitress-serve","--listen=0.0.0.0:8000","--call","application:create_app"]
