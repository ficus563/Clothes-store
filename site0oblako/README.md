# облако

Личное облако на трёх человек: файлы, вход через Telegram и генератор
проектов на DeepSeek. Без тяжёлых сборок — Python, SQLite, Caddy.

## Что внутри

- загрузка файлов до 400 МБ потоком на диск (без чтения в память);
- квоты на пользователя и общий лимит хранилища;
- вход через Telegram Login Widget (HMAC-SHA256) и локальный dev-вход;
- свой API-ключ DeepSeek в зашифрованном виде (Fernet) или общий из `.env`;
- учёт токенов: всего, сегодня, остаток, стоимость в USD;
- генератор: Markdown → безопасная запись файлов → zip → ссылка на 24 часа;
- защита от path traversal в ответе модели (8 слоёв, см. `app/services/markdown_files.py`);
- автоочистка: systemd-таймер каждые 5 минут, watermark 85%;
- интерфейс без npm: обычные HTML/CSS/JS, светлая и тёмная темы.

## Локальный запуск

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env
# в .env уже можно оставить DEEPSEEK_MOCK=true и DEV_AUTH=true

./scripts/dev.sh
```

Открыть <http://localhost:8080>, войти через блок «локальный вход».
Генератор в режиме `DEEPSEEK_MOCK=true` не тратит токены и создаёт
демонстрационный архив — этого достаточно, чтобы проверить парсер и zip.

Caddy берётся из `.bin/caddy` (статический бинарник) или из `PATH`.
Если Caddy нет:

```bash
# Ubuntu
sudo apt install caddy
# или положить бинарник в .bin/caddy
```

Без Caddy можно запустить только API и статику силами FastAPI:

```bash
SERVE_STATIC=true .venv/bin/uvicorn app.main:app --port 8000
```

## Переключение на настоящий DeepSeek

1. Получите ключ на <https://platform.deepseek.com>.
2. В `.env` поставьте `DEEPSEEK_MOCK=false`.
3. Ключ можно добавить двумя способами:
   - общий: `DEEPSEEK_API_KEY=sk-...` в `.env`;
   - личный: кнопка «ключ» в интерфейсе → сохранить (шифруется в БД).

Цены за 1M токенов задаются в `.env` (`AI_PRICE_*`) — сверяйте с
актуальным прайсом DeepSeek.

## Продакшен на VPS

### Caddy вместо Nginx

`/etc/caddy/Caddyfile`:

```caddy
cloud.distrohub.space {
    encode zstd gzip

    handle /api/* {
        request_body { max_size 420MB }
        reverse_proxy 127.0.0.1:8000
    }

    handle /healthz {
        reverse_proxy 127.0.0.1:8000
    }

    handle {
        root * /srv/cloud/static
        try_files {path} /index.html
        file_server

        header {
            X-Content-Type-Options nosniff
            Referrer-Policy strict-origin-when-cross-origin
            X-Frame-Options DENY
            Content-Security-Policy "default-src 'self'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; connect-src 'self'; frame-src https://oauth.telegram.org; base-uri 'none'; form-action 'self'"
        }
    }
}
```

Caddy сам получит TLS-сертификат. Убедитесь, что 80/443 свободны
(3x-ui/Xray не должен слушать те же порты).

### systemd

`/etc/systemd/system/cloud.service`:

```ini
[Unit]
Description=cloud
After=network-online.target
Wants=network-online.target

[Service]
User=cloud
Group=cloud
WorkingDirectory=/srv/cloud
EnvironmentFile=/srv/cloud/.env
ExecStart=/srv/cloud/.venv/bin/uvicorn app.main:app \
  --host 127.0.0.1 --port 8000 --workers 1 \
  --limit-concurrency 64 --proxy-headers --forwarded-allow-ips 127.0.0.1
Restart=always
RestartSec=2
MemoryMax=600M
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=/srv/cloud/data

[Install]
WantedBy=multi-user.target
```

Очистка — `cloud-cleanup.service` + `cloud-cleanup.timer` (см. `scripts/cleanup.py`):

```ini
[Timer]
OnBootSec=2min
OnCalendar=*:0/5
Persistent=true
```

`systemctl enable --now cloud.service cloud-cleanup.timer`.

### Telegram

1. BotFather → `/setdomain` → `cloud.distrohub.space`.
2. В `.env`: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME`, `ADMIN_TG_ID`.
3. `DEV_AUTH=false`, `COOKIE_SECURE=true`, `APP_ENV=production`.
4. Перезапустить сервис.

## Данные

```
data/
├─ app.db                 SQLite (WAL)
├─ .fernet_key            ключ шифрования (0600), если не задан в .env
├─ files/{user_id}/       пользовательские файлы
├─ uploads/               незавершённые .part
└─ temp_projects/         {uuid}/ и {uuid}.zip, живут 24 часа
```

Бэкап БД:

```bash
sqlite3 data/app.db ".backup 'backup-$(date +%F).db'"
```

## Проверка очистки вручную

```bash
.venv/bin/python scripts/cleanup.py --dry-run
.venv/bin/python scripts/cleanup.py
```

Скрипт использует только stdlib и может запускаться системным Python.

## Основные эндпоинты

| Метод | Путь | Назначение |
|-------|------|-----------|
| GET | `/api/config` | публичные настройки |
| POST | `/api/auth/telegram` | вход по виджету |
| POST | `/api/auth/dev` | локальный вход (только dev) |
| GET | `/api/me` | профиль, квоты, статистика ИИ |
| PUT | `/api/me/api-key` | сохранить ключ DeepSeek |
| GET/POST | `/api/files` | список / загрузка |
| GET | `/api/files/{id}/download` | скачать |
| GET | `/api/files/{id}/preview` | предпросмотр |
| DELETE | `/api/files/{id}` | удалить |
| POST | `/api/projects` | создать проект |
| GET | `/api/projects` | список проектов |
| GET | `/api/projects/{id}/download` | скачать zip |
| POST | `/api/projects/{id}/retry` | повторить генерацию |

## Ограничения

- 1 vCPU: генерация выполняется по одной задаче (`MAX_CONCURRENT_GENERATIONS=1`).
- 15 ГБ диска: квота 5 ГБ на пользователя и общий cap 6 ГБ — при двух
  активных пользователях места впритык. Для реальной эксплуатации
  разумнее 2–3 ГБ на человека.
- Код из архива не исполняется на сервере. Всегда проверяйте его локально.
