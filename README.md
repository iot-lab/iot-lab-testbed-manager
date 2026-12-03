# IoT-LAB Testbed Manager

FastAPI service providing the IoT-LAB testbed management REST API — experiment lifecycle, node control, firmware management, and LDAP-based authentication.

## Requirements

- Python 3.11+
- [Hatch](https://hatch.pypa.io/) (build and test runner)
- Access to an OpenLDAP server, OAR scheduler, and PostgreSQL (OAR database)

## Configuration

Copy `.env.example` to `.env` and fill in the values:

```sh
cp .env.example .env
$EDITOR .env
```

Key settings:

| Variable | Description | Default |
|---|---|---|
| `API_PORT` | Listening port | `8081` |
| `API_PREFIX` | URL prefix mounted by the reverse proxy | `/api` |
| `LOG_LEVEL` | Level of the application loggers | `INFO` |
| `FIRMWARE_MAX_SIZE_MB` | Largest accepted firmware (uploads, submissions, flash) in MiB | `16` |
| `LDAP_HOST` | OpenLDAP server hostname | — |
| `LDAP_PEOPLE_DN` | People base DN | — |
| `LDAP_GROUP_DN` | Group base DN | — |
| `OAR_API_URL` | OAR REST API base URL | — |
| `OAR_DB_HOST` | OAR PostgreSQL host | — |
| `EXPERIMENTS_HOME_PATH` | User experiment storage root | — |
| `FIRMWARES_PATH` | Firmware storage root | — |
| `SMTP_HOST` | SMTP relay host | — |
| `SITEMANAGER_URLS` | Comma-separated `site:url` pairs for per-site managers | `""` |

See `.env.example` for the full list.

## Development

### Install

```sh
pip install hatch          # once, globally
hatch env create           # creates the default virtualenv
```

### Run tests

```sh
hatch test                 # runs pytest (193 tests)
hatch test -- -v           # verbose
hatch test -- tests/test_routes.py   # single file
```

Coverage:

```sh
hatch test --cover         # run with coverage
```

### Run locally

```sh
# Requires a valid .env in the working directory
hatch run uvicorn app.main:app --reload --port 8081
```

The API is then available at `http://localhost:8081/api` (respecting `API_PREFIX`).
Interactive docs: `http://localhost:8081/docs`

## Deployment

### Docker

```sh
cp .env.example .env && $EDITOR .env
docker compose up -d
```

The container binds to `127.0.0.1:8081` by default. Put nginx or Apache in front to handle TLS and route `/api` to it.

Build manually:

```sh
docker build -t fitiotlab/iotlab-testbed-manager:latest .
docker run --rm --env-file .env -p 127.0.0.1:8081:8081 fitiotlab/iotlab-testbed-manager:latest
```

### systemd (bare metal / VM)

1. Install into a virtualenv:

```sh
python3 -m venv /opt/iot-lab/testbed-manager/venv
/opt/iot-lab/testbed-manager/venv/bin/pip install .
cp -r app/ /opt/iot-lab/testbed-manager/
```

2. Write config to `/etc/iotlab/testbed-manager.env` (same format as `.env`).

3. Install and start the unit:

```sh
cp iot-lab-testbed-manager.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now iot-lab-testbed-manager
```

The service runs as the `iotlab` user and restricts filesystem writes to the three data directories (`EXPERIMENTS_HOME_PATH`, `EXPERIMENTS_PROFILES_PATH`, `FIRMWARES_PATH`).

## API overview

All routes are mounted under `API_PREFIX` (default `/api`).

| Prefix | Description | Auth |
|---|---|---|
| `/experiments` | Experiment lifecycle (submit, stop, node commands) | User / Admin |
| `/nodes` | Node listing and property update | User / Admin |
| `/firmwares` | Firmware upload, download, delete | User |
| `/monitoring` | Monitoring profile CRUD | User |
| `/users` | User management | Admin |
| `/user` | Self-service (profile, SSH keys, password) | User |
| `/groups` | Group management | Admin |
| `/statistics` | Cached testbed statistics | Admin |
| `/sites` | Site and node inventory (public) | — |
| `/drawgantt` | Gantt chart data for the scheduler (public) | — |
| `/oar` | OAR prologue/epilogue callbacks | — |
| `/health` | Liveness check | — |

Authentication is HTTP Basic, verified against LDAP. Admin endpoints additionally require the user to be a member of the `admin` LDAP group.

## Architecture

```
app/
├── core/
│   ├── config.py       # pydantic-settings (reads .env)
│   ├── security.py     # HTTP Basic + LDAP auth dependencies
│   └── deps.py         # FastAPI dependency factories for all services
├── clients/
│   ├── ldap_client.py  # OpenLDAP (ldap3)
│   └── oar_client.py   # OAR HTTP + PostgreSQL (httpx + asyncpg)
├── schemas/            # Pydantic v2 models
├── services/           # Business logic (filesystem + LDAP + OAR)
├── routers/            # FastAPI route handlers (11 routers)
├── utils/              # Node address helpers, firmware detection, mail
└── templates/          # Jinja2 email templates (.j2)
```

### Monitoring profiles and architectures

Monitoring profiles (`/monitoring`) support three `nodearch` values — `m3`, `a8`, and `custom`. All non-m3/a8 hardware (samr21, nrf52dk, arduino-zero, etc.) uses `custom`.

Node resource descriptions and alias experiment filtering use the full `ArchiRadio` enum (`m3:at86rf231`, `samr21:at86rf233`, `nrf52dk:ble`, …). These are distinct concepts.

## License

GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`), see
[LICENSE](LICENSE) and [NOTICE](NOTICE). A modified version run as a network
service must offer its source code to the users of the service.
