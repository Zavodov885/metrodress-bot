# MetroDress

Telegram-бот: погода и советы, что надеть. Python, webhook на Vercel.

## Переменные окружения (Vercel → Settings → Environment Variables)
- TELEGRAM_BOT_TOKEN
- OPENWEATHER_API_KEY
- WEBHOOK_SECRET — любая строка из латинских букв и цифр
- KV_REST_API_URL, KV_REST_API_TOKEN — появятся сами после подключения Upstash Redis

## Подключение webhook (один раз, открыть в браузере)
https://api.telegram.org/bot<ТОКЕН>/setWebhook?url=https://<проект>.vercel.app/api/index&secret_token=<WEBHOOK_SECRET>
