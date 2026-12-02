# WhatsDesk

[English](README.md)

WhatsDesk é o ponto de partida para colocar a WhatsApp Cloud API em um produto ou em uma automação. O trabalho de protocolo já está feito: verificação e assinatura do webhook, processamento de entrada, janela de atendimento de 24 horas, templates aprovados, armazenamento de mídia, distribuição por departamento e inbox em tempo real. Outro sistema chama esta API e escuta os eventos do inbox em vez de reconstruir essa camada contra a Meta.

A mesma API é uma mesa de atendimento. Atendentes autenticados gerenciam departamentos, usuários e conversas. Mensagens entram pelo webhook da Meta, saem pela Graph API e chegam aos clientes conectados por WebSocket.

O repositório contém apenas o backend. Não há interface web de atendimento. A API HTTP, o webhook e o WebSocket são a superfície sobre a qual um sistema ou uma automação se apoia.

## O que o sistema faz

- Autentica usuários por e-mail e JWT, com grupos e permissões do Django.
- Organiza atendentes em departamentos e distribui conversas dentro do departamento.
- Recebe mensagens, status e mídia do WhatsApp Cloud API.
- Envia texto, mídia, reações e templates aprovados.
- Mantém uma conversa aberta por contato e fecha as que saem da janela de 24 horas da Meta.
- Publica eventos de inbox por WebSocket para os usuários ativos.
- Armazena mídia em um bucket compatível com S3.

## Arquitetura

A API HTTP e o servidor WebSocket rodam em processos separados. O trabalho assíncrono (mensagens recebidas, download de mídia e fechamento de conversas) fica no Celery. PostgreSQL guarda o estado, Redis serve de broker, cache e canal do Channels, e o MinIO guarda os arquivos.

```mermaid
flowchart TB
    subgraph clientes [Clientes]
        Atendente[Cliente do atendente]
        Meta[WhatsApp Cloud API]
    end

    subgraph aplicacao [Aplicacao]
        API["API HTTP<br/>Gunicorn :8000"]
        ASGI["WebSocket<br/>Daphne :8001"]
        Worker[Celery worker]
        Beat[Celery beat]
    end

    subgraph dados [Dados]
        PG[(PostgreSQL)]
        Redis[(Redis)]
        MinIO[(MinIO)]
    end

    Atendente -->|REST JWT| API
    Atendente -->|ws/inbox| ASGI
    Meta -->|webhook| API
    API -->|envio Graph API| Meta
    API --> PG
    API --> Redis
    API --> MinIO
    API -->|tarefas| Redis
    Redis --> Worker
    Beat --> Redis
    Worker --> PG
    Worker --> MinIO
    Worker -->|eventos| Redis
    Redis --> ASGI
    ASGI --> PG
```

| Processo | Comando | Porta | Função |
| --- | --- | --- | --- |
| `api` | Gunicorn (`app.wsgi`) | 8000 | REST, admin, webhook e documentação |
| `asgi` | Daphne (`app.asgi`) | 8001 | WebSocket do inbox |
| `worker` | `celery -A app worker` | — | Processa mensagens, status atrasado e mídia |
| `beat` | `celery -A app beat` | — | Fecha conversas expiradas a cada 5 minutos |
| `postgres` | PostgreSQL 16 | 5432 | Banco principal |
| `redis` | Redis 7 | 6379 | Broker, cache e channel layer |
| `minio` | MinIO | 9000 e 9001 | Arquivos e console |

No Compose, Postgres, Redis e MinIO são publicados apenas em `127.0.0.1`. A API usa os hostnames internos `postgres`, `redis` e `minio`.

## Módulos

| Módulo | Responsabilidade |
| --- | --- |
| `app` | Configuração, Celery, ASGI, permissões, exceções e cliente S3 |
| `accounts` | Usuário (e-mail como login), departamento e desativação de conta |
| `authentication` | Emissão, renovação e revogação de tokens |
| `whatsapp` | Contatos, conversas, mensagens, templates, mídia, webhook e WebSocket |

Regras de negócio ficam em `whatsapp/services`. As views só validam a entrada, chamam o serviço e devolvem o payload.

## Modelo de domínio

```mermaid
erDiagram
    Department ||--o{ User : possui
    Department ||--o{ Conversation : recebe
    User ||--o{ Conversation : atende
    Contact ||--o{ Conversation : abre
    Conversation ||--o{ Message : contem
    Message ||--o{ MediaFile : anexa
    User }o--o{ Group : pertence
    Group }o--o{ Permission : concede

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

Identificadores de negócio são UUID. `wa_id` identifica o contato no WhatsApp e é único. `wa_message_id` é único e impede gravar a mesma mensagem duas vezes.

Há no máximo uma conversa aberta (`waiting` ou `active`) por contato. O banco impõe essa regra com uma restrição parcial.

`WebhookEvent` guarda o payload recebido da Meta, inclusive quando o processamento posterior falha ou é ignorado. `MessageTemplate` espelha os templates aprovados da conta comercial.

## Ciclo da conversa

```mermaid
stateDiagram-v2
    [*] --> waiting: primeira mensagem ou template
    waiting --> active: atribuicao ou assumir
    active --> waiting: atendente sai do departamento
    active --> closed: encerramento manual
    waiting --> closed: janela de 24h encerrada
    active --> closed: janela de 24h encerrada
    closed --> active: reabrir dentro da janela
```

Estados:

- `waiting`: aberta, sem atendente.
- `active`: aberta e atribuída a um usuário do departamento.
- `closed`: encerrada. Pode ser reaberta enquanto a janela da Meta ainda vale.

A janela vale 24 horas a partir de `last_inbound_at`. Dentro dela, o atendente envia texto e mídia. Fora dela, só um template aprovado inicia ou retoma o contato. Texto livre em conversa fechada ou fora da janela é recusado.

Atribuição automática ocorre na mensagem recebida, quando a conversa já tem departamento e ainda não tem atendente. O critério é o usuário ativo daquele departamento cuja última atribuição é a mais antiga. Usuário nunca atribuído entra na frente. Sem departamento, a conversa permanece em `waiting`.

Um atendente só assume, reabre ou recebe uma conversa se pertencer ao departamento dela. Transferir para outro departamento remove o atendente que não pertence ao destino e devolve o status para `waiting`, salvo quando o destino já traz um usuário válido.

O Celery Beat e a listagem de conversas chamam o fechamento das conversas cuja última mensagem recebida passou de 24 horas. O lote do agendamento é de até 200 conversas.

Contato bloqueado não gera conversa nova e não recebe mensagem de saída.

## Fluxo de entrada

```mermaid
sequenceDiagram
    participant Meta
    participant API
    participant Redis
    participant Worker
    participant DB
    participant Inbox

    Meta->>API: POST webhook assinado
    API->>API: valida X-Hub-Signature-256
    API->>DB: grava WebhookEvent
    API->>Redis: reserva deduplicacao
    API->>Redis: enfileira mensagem
    API-->>Meta: 200 received
    Worker->>Redis: trava o wa_id
    Worker->>DB: contato, conversa e mensagem
    Worker->>Redis: publica message.new e conversation.updated
    Redis->>Inbox: entrega ao WebSocket
    Worker->>Redis: enfileira midia pendente
```

O `GET` do webhook responde ao desafio da Meta quando `hub.mode` é `subscribe` e o token confere com `WHATSAPP_VERIFY_TOKEN`.

O `POST` exige `X-Hub-Signature-256` calculado com `WHATSAPP_APP_SECRET`. Assinatura inválida responde 403 e não grava o evento.

Mensagens e status repetidos são descartados no Redis por 24 horas. Se dois eventos do mesmo contato chegam juntos, o worker que não obtém o lock tenta de novo até cinco vezes. Um status que chega antes da mensagem é reenfileirado com atraso de 5 segundos.

Mídia recebida nasce com status `pending`. Outra tarefa baixa o arquivo na Meta e grava no bucket. Áudio enviado pelo atendente é convertido para Ogg/Opus com FFmpeg antes do upload.

## Fluxo de saída

O cliente chama `POST /whatsapp/conversations/{id}/messages/` com o tipo da mensagem. O serviço recusa contato bloqueado, conversa fechada e texto fora da janela. Texto é prefixado com o nome do atendente. Template precisa existir localmente com status `APPROVED`. Mídia precisa ter sido enviada antes para `POST /whatsapp/media/upload/`.

A Graph API devolve o `wa_message_id`. A mensagem fica gravada como `outbound` e o inbox recebe `conversation.updated`. Status posteriores (`sent`, `delivered`, `read`, `failed`) só avançam: um `read` não volta para `delivered`.

## Tempo real

O cliente conecta em `ws://127.0.0.1:8001/ws/inbox/?token=<access>`.

O consumer valida o access token, confere `token_version` com o usuário e entra no grupo `user_<id>`. Cada evento é publicado para todos os usuários ativos. O quadro enviado é:

```json
{"event": "message.new", "data": {}}
```

Eventos usados hoje: `message.new` e `conversation.updated`.

A origem do WebSocket passa por `AllowedHostsOriginValidator`. Os hosts precisam estar em `ALLOWED_HOSTS`. O valor de exemplo já inclui `asgi`.

## Autenticação e acesso

O login é o e-mail. Não há username.

| Método | Caminho | Uso |
| --- | --- | --- |
| POST | `/auth/token/` | Access e refresh. Corpo: `email`, `password` |
| POST | `/auth/token/refresh/` | Novo par de tokens. O refresh anterior entra na blacklist |
| POST | `/auth/token/blacklist/` | Revoga um refresh token |

O access dura 15 minutos. O refresh dura 7 dias. Os dois carregam `token_version`, e-mail e ids dos grupos. Login está limitado a 5 tentativas por minuto. Refresh e blacklist, a 30 por minuto.

Reutilizar um refresh já na blacklist incrementa `token_version` e invalida a família de tokens daquele usuário. Desativar um usuário não apaga o registro: `is_active` passa a falso. O próprio usuário não pode se desativar.

Fora do webhook, as rotas exigem `Authorization: Bearer <access>`. Leitura exige a permissão `view_*` do model. Escrita exige `add_*`, `change_*` ou `delete_*`. Superusuário ignora esse limite. `GET` e `PATCH /accounts/users/me/` exigem apenas autenticação. O stream de mídia também aceita o access token na query `token`, para player que não envia o header.

## API

A paginação padrão devolve 50 itens. `page_size` pode ser informado e não passa de 50.

| Prefixo | Operações |
| --- | --- |
| `/accounts/departments/` | CRUD de departamentos |
| `/accounts/users/` | CRUD de usuários e `/me/` |
| `/accounts/groups/` | CRUD de grupos e permissões do grupo |
| `/accounts/permissions/` | Consulta do catálogo de permissões |
| `/whatsapp/contacts/` | Listagem, busca, bloqueio e desbloqueio |
| `/whatsapp/templates/` | Listagem e `POST /sync/` com a Meta |
| `/whatsapp/conversations/` | Listagem, atualização, mensagens, leitura, transferência, reabertura e templates |
| `/whatsapp/media/` | Upload, URL pré-assinada e stream |
| `/whatsapp/webhooks/whatsapp/` | Verificação e recebimento do webhook |
| `/admin/` | Django Admin |
| `/api/docs/` | Swagger |
| `/api/redoc/` | ReDoc |
| `/api/schema/` | OpenAPI |

Conversas não são criadas por `POST /whatsapp/conversations/`. O início é `POST /whatsapp/conversations/start_with_template/`. Uma conversa fechada volta por `POST /whatsapp/conversations/{id}/restart_with_template/` ou, dentro da janela, por `POST /whatsapp/conversations/{id}/reopen/`.

Busca de contatos: `GET /whatsapp/contacts/?search=` procura em `wa_id`, nome do perfil e nome interno.

## Como executar

Requisitos: Docker e Docker Compose. Para rodar a API fora do container, Python 3.12 e FFmpeg.

### Stack completa

```powershell
Copy-Item .env.example .env
docker compose up --build
```

O entrypoint da API aplica as migrations antes do Gunicorn. Na primeira subida:

```powershell
docker compose exec api python manage.py createsuperuser
```

O comando pede e-mail, nome e senha.

| Serviço | Endereço |
| --- | --- |
| API e Swagger | http://127.0.0.1:8000/api/docs/ |
| WebSocket | ws://127.0.0.1:8001/ws/inbox/ |
| Admin | http://127.0.0.1:8000/admin/ |
| Console do MinIO | http://127.0.0.1:9001 |
| Postgres | 127.0.0.1:5432 |
| Redis | 127.0.0.1:6379 |

O bucket `whatsapp-media` é criado no primeiro upload ou download de mídia.

Para parar, `docker compose down`. Os volumes `postgres_data`, `redis_data` e `minio_data` permanecem. `docker compose down -v` apaga esses dados.

### API no host e infraestrutura no Docker

Útil para depurar com o interpretador local. Suba só os serviços de dados:

```powershell
Copy-Item .env.example .env
docker compose up -d postgres redis minio
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
```

O `.env.example` já aponta `POSTGRES_HOST`, `REDIS_URL` e `S3_ENDPOINT_URL` para `localhost`, que é o endereço certo nesse modo. Não use esse arquivo sem ajuste dentro do Compose: o serviço `api` sobrescreve esses três valores para a rede interna.

Em terminais separados:

```powershell
python -m daphne -b 127.0.0.1 -p 8001 app.asgi:application
celery -A app worker -l info
celery -A app beat -l info
python manage.py runserver 127.0.0.1:8000
```

`runserver` atende HTTP. O WebSocket continua na porta 8001. Sem worker, o webhook responde 200 e a mensagem não é gravada. Sem beat, a expiração ainda ocorre quando alguém lista as conversas.

### WhatsApp

Preencha no `.env`:

- `WHATSAPP_PHONE_NUMBER_ID`
- `WHATSAPP_ACCESS_TOKEN`
- `WHATSAPP_BUSINESS_ACCOUNT_ID`
- `WHATSAPP_APP_SECRET`, o mesmo App Secret usado para assinar o webhook
- `WHATSAPP_VERIFY_TOKEN`, o token informado na configuração do webhook na Meta

A URL de callback é `https://<host-publico>/whatsapp/webhooks/whatsapp/`. Em desenvolvimento, o host precisa ser alcançável pela Meta. `WHATSAPP_API_VERSION` padrão é `v22.0`.

Depois das credenciais, `POST /whatsapp/templates/sync/` importa os templates da conta. Só templates com status `APPROVED` podem ser enviados.

## Variáveis de ambiente

`app/__init__.py` carrega o `.env` da raiz com `python-dotenv` antes da configuração do Django. No Compose, o arquivo também entra por `env_file`.

Sem `SECRET_KEY`, as variáveis `POSTGRES_*`, `REDIS_URL` e as variáveis `S3_*`, o processo encerra na importação dos settings. As variáveis de WhatsApp têm padrão vazio ou o valor indicado abaixo, e o envio real só funciona depois de preenchidas. O arquivo de exemplo está em `.env.example`.

| Variável | Função |
| --- | --- |
| `SECRET_KEY` | Chave do Django |
| `DEBUG` | `True` ou `False` |
| `ALLOWED_HOSTS` | Hosts separados por vírgula |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT` | Conexão com o PostgreSQL |
| `REDIS_URL` | Cache, Celery e Channels |
| `S3_ENDPOINT_URL`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_BUCKET_MEDIA`, `S3_REGION` | Armazenamento de mídia |
| `S3_PRESIGNED_URL_EXPIRE_SECONDS` | Validade da URL pré-assinada |
| `WHATSAPP_API_VERSION` | Versão da Graph API. Padrão `v22.0` |
| `WHATSAPP_GRAPH_BASE_URL` | Base da Graph API. Padrão `https://graph.facebook.com` |
| `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_BUSINESS_ACCOUNT_ID` | Conta WhatsApp. Padrão vazio |
| `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN` | Assinatura e verificação do webhook. Padrão vazio, o que recusa o webhook |

`WHATSDESK_USE_LOCAL_FALLBACK=true` troca PostgreSQL por SQLite, Redis por cache em memória e Channels por uma layer em memória. Esse modo não tem broker: worker, beat e deduplicação do webhook não funcionam. Use apenas para inspeção local da API.

## Testes

```powershell
python manage.py test
```

O comando lê o `.env` da raiz. Postgres, Redis e MinIO precisam estar acessíveis nos endereços desse arquivo. Dentro da stack:

```powershell
docker compose exec api python manage.py test
```
