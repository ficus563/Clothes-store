"""Клиент DeepSeek: запрос, парсинг usage, расчёт стоимости."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx

from ..config import settings


class DeepSeekError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cache_hit_tokens: int
    cost_usd_micros: int


SYSTEM_PROMPT = """Ты — генератор проектов. Отвечай ТОЛЬКО файлами в Markdown.

Правила:
1. Каждый файл — отдельный fenced-блок, в info-string обязательно укажи
   filename="относительный/путь.ext" (только прямые слэши).
2. Никаких абсолютных путей, '..', '~' и дисков Windows.
3. Только текстовые UTF-8 файлы. Никаких бинарников и base64.
4. Максимум 100 файлов, каждый до 100 КБ.
5. Обязательно добавь README.md с инструкцией запуска.
6. Не добавляй пояснений вне блоков кода.
7. Не вкладывай fenced-блоки друг в друга: внутри README команды
   оформляй отступом в 4 пробела, а не тройными обратными кавычками.

Пример:
```python filename="bot.py"
print("hello")
```
"""


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_usage(raw: dict[str, Any] | None) -> Usage:
    """Считает токены и стоимость.

    DeepSeek отдаёт prompt_tokens, completion_tokens, total_tokens,
    prompt_cache_hit_tokens и prompt_cache_miss_tokens.
    Цена указана в USD за 1M токенов, поэтому token * price = микро-USD.
    """
    raw = raw or {}
    prompt = _as_int(raw.get("prompt_tokens"))
    completion = _as_int(raw.get("completion_tokens"))
    total = _as_int(raw.get("total_tokens")) or (prompt + completion)
    hit = _as_int(raw.get("prompt_cache_hit_tokens"))
    miss = _as_int(raw.get("prompt_cache_miss_tokens")) or max(prompt - hit, 0)

    micros = round(
        miss * settings.ai_price_input_miss
        + hit * settings.ai_price_input_hit
        + completion * settings.ai_price_output
    )
    return Usage(prompt, completion, total, hit, int(micros))


async def generate_project(api_key: str, prompt: str) -> tuple[str, Usage, dict]:
    payload = {
        "model": settings.deepseek_model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
        "max_tokens": settings.deepseek_max_tokens,
        "stream": False,
    }
    timeout = httpx.Timeout(
        connect=10.0,
        read=settings.deepseek_timeout,
        write=30.0,
        pool=10.0,
    )
    started = time.perf_counter()
    url = settings.deepseek_base_url.rstrip("/") + "/chat/completions"

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                url,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
    except httpx.TimeoutException as exc:
        raise DeepSeekError("DeepSeek не ответил вовремя", code="timeout") from exc
    except httpx.HTTPError as exc:
        raise DeepSeekError(f"Сетевая ошибка: {exc}", code="network") from exc

    latency_ms = int((time.perf_counter() - started) * 1000)

    if response.status_code == 401:
        raise DeepSeekError(
            "DeepSeek отклонил API-ключ", status=401, code="invalid_key"
        )
    if response.status_code == 402:
        raise DeepSeekError(
            "На балансе DeepSeek недостаточно средств",
            status=402,
            code="insufficient_balance",
        )
    if response.status_code == 429:
        raise DeepSeekError(
            "Слишком много запросов к DeepSeek", status=429, code="rate_limited"
        )
    if response.status_code >= 400:
        raise DeepSeekError(
            f"DeepSeek HTTP {response.status_code}: {response.text[:300]}",
            status=response.status_code,
            code="upstream_error",
        )

    try:
        data = response.json()
        text = data["choices"][0]["message"].get("content") or ""
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise DeepSeekError(
            "Неожиданный формат ответа DeepSeek", code="bad_response"
        ) from exc

    usage = parse_usage(data.get("usage"))
    meta = {"latency_ms": latency_ms, "request_id": data.get("id")}
    return text, usage, meta


# ---------------------------------------------------------------- mock
def mock_project(prompt: str) -> tuple[str, Usage, dict]:
    """Локальная заглушка: позволяет проверить парсер и zip без API-ключа."""
    title = " ".join(prompt.split())[:70] or "Демо-проект"
    safe_prompt = prompt.replace("```", "'''")[:2000]

    markdown = f'''```markdown filename="README.md"
# {title}

Демонстрационный проект, созданный локальным генератором.

## Запуск

    python app.py

Исходный запрос:

{safe_prompt}
```

```python filename="app.py"
from http.server import HTTPServer, SimpleHTTPRequestHandler


def main() -> None:
    server = HTTPServer(("127.0.0.1", 8080), SimpleHTTPRequestHandler)
    print("http://127.0.0.1:8080")
    server.serve_forever()


if __name__ == "__main__":
    main()
```

```html filename="static/index.html"
<!doctype html>
<html lang="ru">
  <head>
    <meta charset="utf-8">
    <title>{title}</title>
    <link rel="stylesheet" href="style.css">
  </head>
  <body>
    <main>
      <h1>{title}</h1>
      <p>Это локальная демонстрация генератора.</p>
    </main>
  </body>
</html>
```

```css filename="static/style.css"
:root {{ color-scheme: light dark; }}
body {{ font: 16px/1.6 system-ui, sans-serif; margin: 3rem auto; max-width: 40rem; }}
```

```text filename=".env.example"
APP_ENV=development
PORT=8080
```

```bash filename="run.sh"
#!/usr/bin/env bash
set -euo pipefail
python app.py
```
'''

    prompt_tokens = max(1, len(prompt) // 3 + len(SYSTEM_PROMPT) // 3)
    completion_tokens = max(1, len(markdown) // 4)
    usage = Usage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        cache_hit_tokens=0,
        cost_usd_micros=0,
    )
    return markdown, usage, {"latency_ms": 0, "request_id": "mock"}
