# WhatsDesk

[Português](README.pt.md)

WhatsDesk is a starting point for putting the WhatsApp Cloud API into a product or an automation. The protocol work is already done: webhook verification and signature checks, inbound processing, the 24-hour customer-care window, approved templates, media storage, department routing, and a realtime inbox. Another system calls this API and listens to inbox events instead of rebuilding that layer against Meta.

The same API is a customer-service desk. Authenticated agents manage departments, users, and conversations. Messages arrive through the Meta webhook, leave through the Graph API, and reach connected clients over WebSocket.

This repository contains only the backend. There is no agent web interface. The HTTP API, the webhook, and the WebSocket are the surface a system or an automation builds on.

## What the system does

- Authenticates users by email and JWT, with Django groups and permissions.
- Organizes agents into departments and routes conversations inside the department.
- Receives WhatsApp Cloud API messages, statuses, and media.
- Sends text, media, reactions, and approved templates.
- Keeps one open conversation per contact and closes conversations that leave Meta's 24-hour window.
- Publishes inbox events over WebSocket to active users.
- Stores media in an S3-compatible bucket.

## Architecture

The HTTP API and the WebSocket server run in separate processes. Asynchronous work (inbound messages, media downloads, and conversation expiry) runs on Celery. PostgreSQL stores state, Redis is the broker, cache, and Channels layer, and MinIO stores files.

```mermaid
flowchart TB
    subgraph clients [Clients]
        Agent[Agent client]
        Meta[WhatsApp Cloud API]
    end

    subgraph application [Application]
        API["HTTP API<br/>Gunicorn :8000"]
        ASGI["WebSocket<br/>Daphne :8001"]
        Worker[Celery worker]
        Beat[Celery beat]
    end

    subgraph data [Data]
        PG[(PostgreSQL)]
        Redis[(Redis)]
        MinIO[(MinIO)]
    end

    Agent -->|REST JWT| API
    Agent -->|ws/inbox| ASGI
    Meta -->|webhook| API
    API -->|Graph API send| Meta
    API --> PG
    API --> Redis
    API --> MinIO
    API -->|tasks| Redis
    Redis --> Worker
    Beat --> Redis
    Worker --> PG
    Worker --> MinIO
    Worker -->|events| Redis
    Redis --> ASGI
    ASGI --> PG
```

| Process | Command | Port | Role |
| --- | --- | --- | --- |
| `api` | Gunicorn (`app.wsgi`) | 8000 | REST, admin, webhook, and docs |
| `asgi` | Daphne (`app.asgi`) | 8001 | Inbox WebSocket |
| `worker` | `celery -A app worker` | — | Processes messages, delayed statuses, and media |
| `beat` | `celery -A app beat` | — | Closes expired conversations every 5 minutes |
| `postgres` | PostgreSQL 16 | 5432 | Primary database |
| `redis` | Redis 7 | 6379 | Broker, cache, and channel layer |
| `minio` | MinIO | 9000 and 9001 | Files and console |

In Compose, Postgres, Redis, and MinIO are published only on `127.0.0.1`. The API uses the internal hostnames `postgres`, `redis`, and `minio`.

## Modules

| Module | Responsibility |
| --- | --- |
| `app` | Settings, Celery, ASGI, permissions, exceptions, and the S3 client |
| `accounts` | User (email as login), department, and account deactivation |
| `authentication` | Token issue, refresh, and revocation |
| `whatsapp` | Contacts, conversations, messages, templates, media, webhook, and WebSocket |

Business rules live in `whatsapp/services`. Views validate input, call the service, and return the payload.

## Domain model

```mermaid
erDiagram
    Department ||--o{ User : has
    Department ||--o{ Conversation : receives
    User ||--o{ Conversation : handles
    Contact ||--o{ Conversation : opens
    Conversation ||--o{ Message : contains
    Message ||--o{ MediaFile : attaches
    User }o--o{ Group : belongs
    Group }o--o{ Permission : grants

    Contact {
        uuid id
        string wa_id
        string internal_name
        string profile_name
        datetime blocked_at
    }
    Conversation {
        uuid id
        string status
        int unread_count
        datetime last_inbound_at
    }
    Message {
        uuid id
        string wa_message_id
        string direction
        string type
        json content
    }
```

Business identifiers are UUIDs. `wa_id` identifies the WhatsApp contact and is unique. `wa_message_id` is unique and prevents the same message from being stored twice.

There is at most one open conversation (`waiting` or `active`) per contact. The database enforces that with a partial constraint.

`WebhookEvent` stores the payload received from Meta, including when later processing fails or is ignored. `MessageTemplate` mirrors the approved templates of the business account.

## Conversation lifecycle

```mermaid
stateDiagram-v2
    [*] --> waiting: first message or template
    waiting --> active: assignment or assume
    active --> waiting: agent leaves the department
    active --> closed: manual close
    waiting --> closed: 24h window ended
    active --> closed: 24h window ended
    closed --> active: reopen inside the window
```

States:

- `waiting`: open, with no agent.
- `active`: open and assigned to a user in the department.
- `closed`: finished. It can be reopened while the Meta window is still valid.

The window lasts 24 hours from `last_inbound_at`. Inside it, the agent sends text and media. Outside it, only an approved template starts or resumes the contact. Free text on a closed conversation, or outside the window, is rejected.

Automatic assignment runs on an inbound message when the conversation already has a department and still has no agent. The chosen user is the active member of that department whose last assignment is the oldest. A user who has never been assigned comes first. Without a department, the conversation stays `waiting`.

An agent can assume, reopen, or receive a conversation only when they belong to its department. Transferring to another department removes an agent who does not belong to the destination and returns the status to `waiting`, unless the destination already includes a valid user.

Celery Beat and the conversation list both close conversations whose last inbound message is older than 24 hours. The scheduled batch closes up to 200 conversations.

A blocked contact does not open a new conversation and does not receive outbound messages.

## Inbound flow

```mermaid
sequenceDiagram
    participant Meta
    participant API
    participant Redis
    participant Worker
    participant DB
    participant Inbox

    Meta->>API: POST signed webhook
    API->>API: validate X-Hub-Signature-256
    API->>DB: store WebhookEvent
    API->>Redis: reserve deduplication
    API->>Redis: enqueue message
    API-->>Meta: 200 received
    Worker->>Redis: lock wa_id
    Worker->>DB: contact, conversation, and message
    Worker->>Redis: publish message.new and conversation.updated
    Redis->>Inbox: deliver to the WebSocket
    Worker->>Redis: enqueue pending media
```

The webhook `GET` answers Meta's challenge when `hub.mode` is `subscribe` and the token matches `WHATSAPP_VERIFY_TOKEN`.

The `POST` requires `X-Hub-Signature-256`, computed with `WHATSAPP_APP_SECRET`. An invalid signature returns 403 and does not store the event.

Repeated messages and statuses are dropped in Redis for 24 hours. If two events for the same contact arrive together, the worker that misses the lock retries up to five times. A status that arrives before its message is requeued with a 5-second delay.

Inbound media starts as `pending`. Another task downloads the file from Meta and writes it to the bucket. Audio sent by an agent is converted to Ogg/Opus with FFmpeg before upload.

## Outbound flow

The client calls `POST /whatsapp/conversations/{id}/messages/` with the message type. The service rejects a blocked contact, a closed conversation, and text outside the window. Text is prefixed with the agent name. A template must exist locally with status `APPROVED`. Media must already have been sent to `POST /whatsapp/media/upload/`.

The Graph API returns the `wa_message_id`. The message is stored as `outbound`, and the inbox receives `conversation.updated`. Later statuses (`sent`, `delivered`, `read`, `failed`) only move forward: a `read` does not go back to `delivered`.

## Real time

The client connects to `ws://127.0.0.1:8001/ws/inbox/?token=<access>`.

The consumer validates the access token, checks `token_version` against the user, and joins the group `user_<id>`. Each event is published to every active user. The frame sent is:

```json
{"event": "message.new", "data": {}}
```

Events in use today: `message.new` and `conversation.updated`.

WebSocket origins pass through `AllowedHostsOriginValidator`. Hosts must be listed in `ALLOWED_HOSTS`. The example value already includes `asgi`.

## Authentication and access

Login is the email address. There is no username.

| Method | Path | Use |
| --- | --- | --- |
| POST | `/auth/token/` | Access and refresh. Body: `email`, `password` |
| POST | `/auth/token/refresh/` | New token pair. The previous refresh token is blacklisted |
| POST | `/auth/token/blacklist/` | Revokes a refresh token |

Access tokens last 15 minutes. Refresh tokens last 7 days. Both carry `token_version`, email, and group ids. Login is limited to 5 attempts per minute. Refresh and blacklist are limited to 30 per minute.

Reusing a refresh token that is already blacklisted increments `token_version` and invalidates that user's token family. Deactivating a user does not delete the row: `is_active` becomes false. A user cannot deactivate their own account.

Except for the webhook, routes require `Authorization: Bearer <access>`. Reads require the model's `view_*` permission. Writes require `add_*`, `change_*`, or `delete_*`. A superuser bypasses that limit. `GET` and `PATCH /accounts/users/me/` require only authentication. The media stream also accepts the access token in the `token` query parameter, for a player that does not send the header.

## API

Default pagination returns 50 items. `page_size` may be set and cannot exceed 50.

| Prefix | Operations |
| --- | --- |
| `/accounts/departments/` | Department CRUD |
| `/accounts/users/` | User CRUD and `/me/` |
| `/accounts/groups/` | Group CRUD and group permissions |
| `/accounts/permissions/` | Permission catalog |
| `/whatsapp/contacts/` | List, search, block, and unblock |
| `/whatsapp/templates/` | List and `POST /sync/` against Meta |
| `/whatsapp/conversations/` | List, update, messages, read, transfer, reopen, and templates |
| `/whatsapp/media/` | Upload, presigned URL, and stream |
| `/whatsapp/webhooks/whatsapp/` | Webhook verification and intake |
| `/admin/` | Django Admin |
| `/api/docs/` | Swagger |
| `/api/redoc/` | ReDoc |
| `/api/schema/` | OpenAPI |

Conversations are not created with `POST /whatsapp/conversations/`. The start is `POST /whatsapp/conversations/start_with_template/`. A closed conversation returns through `POST /whatsapp/conversations/{id}/restart_with_template/` or, inside the window, through `POST /whatsapp/conversations/{id}/reopen/`.

Contact search: `GET /whatsapp/contacts/?search=` matches `wa_id`, profile name, and internal name.

## How to run

Requirements: Docker and Docker Compose. To run the API outside a container, Python 3.12 and FFmpeg.

### Full stack

```powershell
Copy-Item .env.example .env
docker compose up --build
```

The API entrypoint applies migrations before Gunicorn. On the first start:

```powershell
docker compose exec api python manage.py createsuperuser
```

The command asks for email, name, and password.

| Service | Address |
| --- | --- |
| API and Swagger | http://127.0.0.1:8000/api/docs/ |
| WebSocket | ws://127.0.0.1:8001/ws/inbox/ |
| Admin | http://127.0.0.1:8000/admin/ |
| MinIO console | http://127.0.0.1:9001 |
| Postgres | 127.0.0.1:5432 |
| Redis | 127.0.0.1:6379 |

The `whatsapp-media` bucket is created on the first media upload or download.

To stop, run `docker compose down`. The volumes `postgres_data`, `redis_data`, and `minio_data` remain. `docker compose down -v` deletes that data.

### API on the host, infrastructure in Docker

Useful when debugging with the local interpreter. Start only the data services:

```powershell
Copy-Item .env.example .env
docker compose up -d postgres redis minio
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
```

`.env.example` already points `POSTGRES_HOST`, `REDIS_URL`, and `S3_ENDPOINT_URL` at `localhost`, which is the right address in this mode. Do not use that file unchanged inside Compose: the `api` service overrides those three values for the internal network.

In separate terminals:

```powershell
python -m daphne -b 127.0.0.1 -p 8001 app.asgi:application
celery -A app worker -l info
celery -A app beat -l info
python manage.py runserver 127.0.0.1:8000
```

`runserver` serves HTTP. The WebSocket stays on port 8001. Without the worker, the webhook returns 200 and the message is not stored. Without beat, expiry still runs when someone lists conversations.

### WhatsApp

Fill in `.env`:

- `WHATSAPP_PHONE_NUMBER_ID`
- `WHATSAPP_ACCESS_TOKEN`
- `WHATSAPP_BUSINESS_ACCOUNT_ID`
- `WHATSAPP_APP_SECRET`, the same App Secret used to sign the webhook
- `WHATSAPP_VERIFY_TOKEN`, the token entered in the Meta webhook configuration

The callback URL is `https://<public-host>/whatsapp/webhooks/whatsapp/`. In development, that host must be reachable by Meta. The default `WHATSAPP_API_VERSION` is `v22.0`.

After the credentials are set, `POST /whatsapp/templates/sync/` imports the account templates. Only templates with status `APPROVED` can be sent.

## Environment variables

`app/__init__.py` loads the root `.env` with `python-dotenv` before Django settings. In Compose, the file is also loaded through `env_file`.

Without `SECRET_KEY`, the `POSTGRES_*` variables, `REDIS_URL`, and the `S3_*` variables, the process exits while importing settings. WhatsApp variables default to empty or to the value listed below, and a real send works only after they are filled in. The sample file is `.env.example`.

| Variable | Purpose |
| --- | --- |
| `SECRET_KEY` | Django secret key |
| `DEBUG` | `True` or `False` |
| `ALLOWED_HOSTS` | Hosts separated by commas |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT` | PostgreSQL connection |
| `REDIS_URL` | Cache, Celery, and Channels |
| `S3_ENDPOINT_URL`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_BUCKET_MEDIA`, `S3_REGION` | Media storage |
| `S3_PRESIGNED_URL_EXPIRE_SECONDS` | Presigned URL lifetime |
| `WHATSAPP_API_VERSION` | Graph API version. Default `v22.0` |
| `WHATSAPP_GRAPH_BASE_URL` | Graph API base. Default `https://graph.facebook.com` |
| `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_BUSINESS_ACCOUNT_ID` | WhatsApp account. Default empty |
| `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN` | Webhook signature and verification. Default empty, which rejects the webhook |

`WHATSDESK_USE_LOCAL_FALLBACK=true` switches PostgreSQL to SQLite, Redis to an in-memory cache, and Channels to an in-memory layer. That mode has no broker: the worker, beat, and webhook deduplication do not run. Use it only to inspect the API locally.

## Tests

```powershell
python manage.py test
```

The command reads the root `.env`. Postgres, Redis, and MinIO must be reachable at the addresses in that file. Inside the stack:

```powershell
docker compose exec api python manage.py test
```
