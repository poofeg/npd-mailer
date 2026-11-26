# AGENTS.md

Краткая карта проекта для следующего сеанса. Полное описание потока, переменных
окружения и деплоя — в `README.md`; официальная документация Qtickets по
вебхукам — в `docs/qtickets-webhooks.md`. Не дублируй их без необходимости.

## Что это

Асинхронный FastAPI-сервис: принимает вебхук Qtickets об оплате заказа,
создаёт чек НПД через «Мой налог» (`my-tax`) и отправляет покупателю письмо
со ссылкой на чек и файлом чека.

- Python 3.14, пакетный менеджер — **uv** (`pyproject.toml` + `uv.lock`);
  `requirements.txt` намеренно нет.
- FastAPI + pydantic-settings, Redis, `my-tax[redis]`, `aiosmtplib 5.x`,
  Jinja2 (шаблоны письма).
- Линтеры: ruff (single quotes, line-length 120), mypy strict, pytest-asyncio.

## С чего начать

1. `README.md` — поток, env, деплой.
2. `docs/qtickets-webhooks.md` — официальная документация Qtickets.
3. Код по цепочке: `main.py` → `deps.py` → `utils/formatting.py` →
   `services/tax_service.py` → `services/email_service.py`.

## Быстрые команды

**Окружение уже активировано** (`.venv` в `PATH`): не оборачивай команды
в `uv run` и не выполняй `uv sync`. `pytest`, `ruff`, `mypy`, `uvicorn`
запускай напрямую. `uv` нужен только пользователю, CI и Docker — и в песочнице
он ещё и падает на записи в `~/.cache/uv`.

```bash
cp example.env .env        # шаблон называется example.env, не .env.example
uvicorn npd_mailer.main:app --reload

pytest
ruff check .
ruff format --check src tests
mypy src tests
```

Docker: `docker compose up --build` (на машине пользователя может быть
`podman-compose`). Для тестов сервисы в Docker не поднимай — Redis и т.п.
доступны локально вне песочницы.

## Точки входа и маршруты

- Приложение: `src/npd_mailer/main.py`, объект `app`; фабрика `create_app`.
- Вебхук: `POST {API_PREFIX}/webhooks/qtickets`, по умолчанию
  `POST /api/webhooks/qtickets`.
- Health: `GET /health` — **без** `API_PREFIX`, используется Docker healthcheck.
- Swagger: `/docs` (тоже без префикса).

## Структура

```text
src/npd_mailer/
├── main.py                 # FastAPI, lifespan, эндпоинт, /health
├── config.py               # pydantic-settings, env, нормализация API_PREFIX/SMTP_BCC
├── deps.py                 # Depends: Settings/сервисы, Header, подпись, событие payed
├── exceptions.py           # IgnoredWebhookError → 200 ignored
├── models/
│   ├── qtickets.py         # Pydantic-модели вебхука (snake_case, extra=ignore)
│   ├── income.py           # ReceiptPosition
│   └── responses.py        # WebhookResponse
├── services/
│   ├── tax_service.py      # my-tax, сессия в Redis, services=[...], файл чека
│   └── email_service.py    # Jinja2-шаблоны, BCC, PNG/JPEG/PDF, aiosmtplib.send
├── templates/
│   ├── receipt.html        # HTML-версия письма (автоэкранирование)
│   └── receipt.txt         # текстовая версия письма
└── utils/
    ├── formatting.py       # позиции чека из baskets
    ├── idempotency.py      # SET NX EX по uniqid
    ├── signature.py        # HMAC-SHA1 сырого тела
    └── validation.py       # email без внешних зависимостей
```

## Критичное поведение (не сломай)

- **Подпись Qtickets**: HMAC-SHA1 от **сырого тела** запроса, заголовок
  `X-Signature` — просто hex, без timestamp. Старая схема `t=...,v1=...`,
  SHA256 и `QTICKETS_SIGNATURE_TOLERANCE` удалены; не возвращай их.
- **Порядок проверок**: подпись, `X-Model-Name` и `X-Event-Type` — FastAPI-зависимости,
  они выполняются до валидации полей body. FastAPI парсит JSON раньше зависимостей,
  поэтому битый JSON даёт `422` раньше `403` — это осознанный компромисс.
- **Модель**: поддерживается только `X-Model-Name: Order` (без учёта регистра и
  пробелов); заголовок необязателен, без него подразумевается `Order`. Другие
  модели — `200 {"status":"ignored","reason":"not_order"}`.
- **События**: обрабатывается только `X-Event-Type: payed` + `"payed": true`.
  Заголовок необязателен, без него подразумевается `payed`. Остальные события —
  `200 {"status":"ignored"}` через `IgnoredWebhookError`.
- **Способ оплаты**: чек создаётся только если корневой `payment_id` заказа
  равен `QTICKETS_PAYMENT_ID` (идентификатор получателя платежей из ЛК
  Qtickets, Финансы → Баланс). Любое другое значение или отсутствие поля —
  покупка через агента (деньги не поступали), чек не создаётся:
  `200 {"status":"ignored","reason":"agent_purchase"}`. `payment_type_id`
  больше не проверяется (может быть `null`, `system`, `card` — не влияет).
- **Идемпотентность**: ключ `qtickets:webhook:{uniqid}` создаётся атомарно
  (`SET NX EX`, TTL `IDEMPOTENCY_TTL`, по умолчанию 30 дней) **до** создания
  чека. При ошибке чека ключ удаляется (Qtickets повторит); при ошибке письма —
  остаётся, ответ `200`.
- **Позиции чека**: одна позиция на каждый `basket`:
  `amount = basket.price`, `quantity = basket.quantity`.
  Название:
  `{seat_name} на мероприятие "{event}", ДД.ММ.ГГГГ, № {basket.id}`.
  Если нет `price/quantity` или сумма позиций не равна `price` заказа —
  fallback: одна позиция на всю сумму заказа. Пустой `seat_name` → `Билет`,
  отсутствующий `basket.id` → без `№`, нет события/даты → `Билеты на мероприятие`.
- **Письмо**: ссылка — `print_url`, по умолчанию
  `https://lknpd.nalog.ru/api/v1/receipt/{inn}/{uuid}/print` (тот же адрес,
  что в QR-коде). Файл чека с `/print` обычно **PNG**, поэтому формат
  определяется по сигнатуре: PNG/JPEG встраиваются через `cid` inline, PDF —
  обычным вложением, неизвестный формат пропускается.
- **Ответы**: ошибка создания чека → `500`; чек создан, но email не ушёл →
  `200`, `email_sent: false`; невалидный email → чек создаётся, письмо
  пропускается; `price <= 0` → `200 ignored`; `payment_id` ≠ `QTICKETS_PAYMENT_ID`
  → `200 ignored` (`agent_purchase`).

## Важные особенности и грабли

- **`my-tax 1.3.2` не возвращает `print_url`** — ссылка собирается по
  `RECEIPT_URL_TEMPLATE` из ИНН и UUID.
- **`aiosmtplib 5.x`**: функция называется `send`, не `send_message`.
  `Bcc` кладётся в сообщение, библиотека сама добавляет адреса в envelope и
  вырезает заголовок перед отправкой.
- **SMTP**: умолчания рассчитаны на локальный сервер (`localhost:25`, без
  авторизации, пустые `SMTP_USER`/`SMTP_PASSWORD`). `SMTP_USE_TLS=true` включает
  неявный TLS (обычно порт 465); STARTTLS `aiosmtplib` выполняет автоматически,
  если сервер его объявляет — `start_tls` не передаём, чтобы работал и обычный
  SMTP, и STARTTLS.
- **Письмо и Jinja2**: шаблоны — `src/npd_mailer/templates/{receipt.html,receipt.txt}`,
  окружение создаётся один раз в `email_service.py` (`select_autoescape`, HTML
  экранируется, текст — нет). `EMAIL_SUBJECT` — Jinja2-шаблон темы
  (`{{ event_name }}` — только `event.name` уровня заказа; без него —
  «Ваш чек по заказу»), `SMTP_FROM_NAME` — отображаемое имя (`formataddr`,
  RFC 2047). Позиции передаются в письмо как `ReceiptEmail.items`, номер
  заказа (`payload.id`) — как `order_number`, а не склеенной строкой.
- **`trim_blocks` и текстовая версия**: Jinja съедает перевод строки после
  блок-тега в конце строки, из-за чего строки списка слипаются. В `receipt.txt`
  строка позиции должна заканчиваться переменной (`{{ item.total | money }}`),
  а не `{% endif %}`.
- **API_PREFIX**: `Settings.api_prefix` нормализуется (`api` → `/api`, `/` → ``),
  применяется только к роутеру вебхука. Health остаётся `/health`.
- **Python 3.14**: `from __future__ import annotations` не нужен и удалён.
  Исключение — `Decimal` в `dataclass`-полях: импорт оставлен runtime с
  `# noqa: TC003`, иначе `dataclass` падает с `NameError` при создании класса.
- **`SMTP_BCC`** — `list[str]` через `Annotated[..., NoDecode]` + валидатор:
  env принимает адреса через `,`/`;`, не JSON.
- **`QTICKETS_PAYMENT_ID`** — обязательная настройка (`int > 0`), значение
  личное: идентификатор получателя платежей из ЛК Qtickets (Финансы → Баланс),
  у каждого кабинета свой. В репозитории не фигурирует, в `example.env` — пустым.
- **`example.env`** — шаблон; `.env` локальный, gitignored. При добавлении env
  обновляй `example.env`, README и при необходимости несекретные строки `.env`.
- **Ruff 0.17 format**: tuple в `except (A, B):` он превращает в невалидный
  Python 2-синтаксис, поэтому в `formatting.py` эта строка помечена `# fmt: skip`.
  Не удаляй комментарий при ручной правке.
- **Docker**: `uv sync --frozen --no-dev`; `README.md` обязателен в build context,
  потому что на него ссылается `pyproject.toml` (`readme`). `docs/` и `tests/`
  в образ не копируются.
- **Модели Qtickets** используют только snake_case; aliases вроде `startDate`
  не нужны. `extra='ignore'` обязателен — реальные вебхуки содержат много полей.

## Тесты

- `tests/conftest.py` содержит фейки Redis, `TaxService`, `EmailService`;
  реальные Redis/SMTP/ФНС не нужны.
- `api`-фикстура использует `httpx.ASGITransport` без lifespan; зависимости
  подменяются через `app.state`. Env-значения выставляются до импорта `main`.
- Пути в тестах: `/api/webhooks/qtickets`, health — `/health`.
- При изменении формата позиции/подписи/заголовков/статусов обновляй и тесты, и README.

## Договорённости с пользователем

- Пользователь — эксперт; при неоднозначности, конфликте ТЗ с конвенциями
  проекта или неожиданном API библиотеки **спрашивай через `ask_user`**, а не
  догадывайся.
- Не коммить изменения и не создавать ветки без просьбы.
- Минимализм: не добавляй лишние alias/конфиги/абстракции; проверяй
  предположения по `docs/qtickets-webhooks.md` и реальным payload.
- Меняя публичные пути, env или формат чека, синхронно правь `README.md`,
  `example.env` и тесты.

## Перед завершением

1. `pytest`
2. `ruff check .`
3. `ruff format --check src tests`
4. `mypy src tests`
5. Если менял Docker/env — упомяни, что не проверял сборку/реальный запуск,
   и что именно осталось проверить.
