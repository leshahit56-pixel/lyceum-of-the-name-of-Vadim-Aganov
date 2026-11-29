FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Сервер работает не от root: тогда ограничение на число процессов в
# sandbox_runner.py реально мешает коду учеников запускать программы.
RUN useradd --create-home liva && chown -R liva /app
USER liva

# Раньше приложение слушало 127.0.0.1:8000 — внутри контейнера до него было не достучаться.
# HOST=0.0.0.0 заодно выключает отладчик Werkzeug (см. конец main.py).
# PYTHONUNBUFFERED: сообщения print (ошибки почты, GigaChat) сразу попадают в логи хостинга
ENV HOST=0.0.0.0 \
    PORT=8080 \
    PYTHONUNBUFFERED=1
EXPOSE 8080

CMD ["python", "main.py"]