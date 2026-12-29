FROM python:3.13-slim
WORKDIR /app
RUN pip install --no-cache-dir cryptography==44.0.0
COPY server.py site.enc ./
CMD ["python","server.py"]
