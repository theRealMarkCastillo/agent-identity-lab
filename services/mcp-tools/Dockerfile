FROM python:3.12-slim
RUN pip install --no-cache-dir 'mcp==1.22.0'
COPY server.py /app/server.py
USER 10001
CMD ["python", "-u", "/app/server.py"]
