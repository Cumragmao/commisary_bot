FROM python:3.11-slim

# configure python
ENV PYTHONUTF8=1
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

RUN apt-get update && apt-get install -y \
    gcc \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p /app/data

RUN groupadd -r botuser && useradd -r -g botuser botuser

RUN chown -R botuser:botuser /app

USER botuser

EXPOSE 8080

# run the bot
CMD ["python", "bot.py"]
