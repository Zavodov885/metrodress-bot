"""Webhook для Vercel: Telegram присылает сюда каждое сообщение."""
import asyncio
import json
import logging
import os
from http.server import BaseHTTPRequestHandler

import requests
from telegram import Update

from MetroDress.main import build_application

logger = logging.getLogger(__name__)

# Настройки пользователей (город, единицы) храним в Upstash Redis,
# потому что между запросами память на Vercel не сохраняется.
REDIS_URL = os.getenv("KV_REST_API_URL") or os.getenv("UPSTASH_REDIS_REST_URL")
REDIS_TOKEN = os.getenv("KV_REST_API_TOKEN") or os.getenv("UPSTASH_REDIS_REST_TOKEN")


def redis(*command):
    if not (REDIS_URL and REDIS_TOKEN):
        return None
    try:
        r = requests.post(REDIS_URL, json=list(command),
                          headers={"Authorization": f"Bearer {REDIS_TOKEN}"}, timeout=5)
        r.raise_for_status()
        return r.json().get("result")
    except Exception as e:
        logger.warning("Redis недоступен: %s", type(e).__name__)
        return None


async def process(data: dict):
    application = build_application(os.environ["TELEGRAM_BOT_TOKEN"].strip())
    async with application:
        update = Update.de_json(data, application.bot)
        user = update.effective_user
        if user:
            saved = redis("GET", f"user:{user.id}")
            if saved:
                application.user_data[user.id].update(json.loads(saved))
        await application.process_update(update)
        if user:
            settings = dict(application.user_data[user.id])
            redis("SET", f"user:{user.id}", json.dumps(settings, ensure_ascii=False))


class handler(BaseHTTPRequestHandler):
    def reply(self, code: int, text: str):
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(text.encode("utf-8"))

    def do_GET(self):
        self.reply(200, "MetroDress bot работает")

    def do_POST(self):
        secret = os.getenv("WEBHOOK_SECRET")
        if not secret or self.headers.get("X-Telegram-Bot-Api-Secret-Token") != secret:
            self.reply(403, "forbidden")
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            asyncio.run(process(json.loads(self.rfile.read(length))))
        except Exception:
            logger.exception("Ошибка обработки сообщения")
        # Всегда 200, иначе Telegram будет слать одно и то же по кругу
        self.reply(200, "ok")
