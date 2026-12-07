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
| `RADIO_PATH` | Directory of the radio measures | `radio` under `EXPERIMENTS_HOME_PATH` |
| `RADIO_UPLOAD_USER` | Account uploading the radio measures, besides the admins | `""` |
| `SITEMANAGER_URLS` | Comma-separated `site:url` pairs for per-site managers | `""` |
| `MAX_IMAGES_PER_SITE` | Different images chosen for the open Linux nodes of an experiment per site, at most (1 or more; must match `MAX_IMAGES` of the site managers) | `4` |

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
| `/statistics` | Cached testbed statistics; `/statistics/summary`: weekly usage summary of the statistics page of the web portal | Admin |
| `/sites` | Site and node inventory (public) | — |
| `/sites/{site}/yocto` | Images offered on a site per OAR archi, `{"a8": {"distros": ["dunfell", "walnascar"], "default": "walnascar", "default_image": "yocto:walnascar"}}` (`distros` empty and `default` null for an archi without Yocto image or whose default is not Yocto, `default_image` the full default choice, `yocto:<distro>` or `oci`), read from its site manager (`GET /images`, kept 5 minutes); 404 unknown site, 503 site manager unreachable | User (`read`) |
| `/drawgantt` | Gantt chart data for the scheduler (public) | — |
| `/radio`, `/sites/{site}/radio` | Radio links between the nodes, and the measures they come from | - (read), campaign account or Admin (upload), Admin (changes) |
| `/oar` | OAR prologue/epilogue callbacks | — |
| `/health` | Liveness check | — |

Authentication is HTTP Basic, verified against LDAP. Admin endpoints additionally require the user to be a member of the `admin` LDAP group.

### Experiments of the users leaving the testbed

The deactivation of an account (`PUT /users/{login}` with
`"status": "inactive"`, self-service `DELETE /user`) and its deletion by an
admin (`DELETE /users/{login}`) revoke its tokens and delete its OAR jobs
in the states Waiting, Hold, toLaunch, Launching, Running, Suspended and
Resuming (OAR API `DELETE jobs/<id>` as the owner, as `iotlab-experiment
stop`; the OAR client has no admin identity), so that its nodes are freed; an admin deletion deletes them before the LDAP account,
which OAR must still resolve. Each job deleted is logged (login, job id,
reason); a job not deleted is logged as an error and does not fail the
change (delete it by hand). The OAR prologue (`POST /oar/prologue`) reads
the owner of the job in LDAP before starting it on the sites: an owner
inactive or deleted since the submission gets no start, the job is deleted
10 s after the prologue answered 200 (the job is Running then, the
deletion the one of a running experiment), with a warning in the logs; a
`start_refused` file in the experiment directory makes its epilogue a no-op
(nothing to stop on the sites). An
LDAP that does not answer starts the experiment as before, with a warning.

### Images of the open Linux nodes

An experiment chooses the image of its open Linux nodes in
`associations.image` (`imagename`, `nodes`): `yocto:<distro>`, `oci` (the
OCI image of the site) or `oci:<reference>` (an image of the user); a bare
reference is read as `oci:<reference>` (deprecated). A top-level
`imageassociations` is merged in, for the API clients sending it (no
released portal does). Without choice the nodes boot their default image.
At submission and reload the choices are checked against the images the
site of each node offers for its archi (site manager `GET /images`, the
last good read kept while it can't be read): a choice not offered refuses
the submission (400). On a site whose offers are unknown, the images of the
users are accepted as before, `yocto:<distro>` and `oci` refused.
Images are chosen per group of nodes (the lists of the portal and of the
CLI), the groups choosing the same image share one root: an experiment
chooses at most `MAX_IMAGES_PER_SITE` (4) different images per site, the
default image not counted. It must match `MAX_IMAGES` of the site managers
(iot-lab-site-manager), which keep that many images per experiment.

### Radio links

The radio links between the nodes of a site are measured by campaigns of
[iot-lab-radio](https://github.com/iot-lab/iot-lab-radio), which upload a
measure: `measure.json`, `nodes.csv`, `rounds.csv` and `links.csv.gz`.

| Route | Description |
|---|---|
| `GET /radio` | Sites and radios with a published measure |
| `GET /sites/{site}/radio` | Per radio: channels, powers, default configuration, date of the links |
| `GET /sites/{site}/radio/{radio}/links` | Links of a configuration (`channel`, `power`): from and to `node`, inside `nodes`, or all, cut at 20000; `min_prr`, `min_rssi`, `format=csv` |
| `GET /sites/{site}/radio/{radio}/neighbors` | Per node, the nodes it hears and is heard by above `min_prr` |
| `GET /sites/{site}/radio/{radio}/measures` | The measures kept, latest first |
| `GET /sites/{site}/radio/{radio}/measures/{id}` | A measure: description, state, nodes |
| `GET /sites/{site}/radio/{radio}/measures/{id}/download` | Its files, in a tar archive |
| `POST /sites/{site}/radio/{radio}/measures` | Upload of a measure (multipart, the four files); answers its id, its state and its checks |
| `PUT /sites/{site}/radio/{radio}/measures/{id}` | `{"state": "published"}` or `"rejected"` |
| `DELETE /sites/{site}/radio/{radio}/measures/{id}` | Removes a measure |

An uploaded measure is checked: its files against each other, its nodes
against the inventory of the site, the share of the nodes measured
(`RADIO_MIN_MEASURED`), and its links against those of the last published
measure. It is published when it passes, kept as a draft for an admin
otherwise; the admins get a mail in both cases.

The links served are a view built from the published measures, one SQLite
file per site and radio (`current.sqlite`): the last measure, completed for
the nodes it misses by the measures at most `RADIO_MAX_AGE_WEEKS` older, as
long as the nodes did not move. The measures older than `RADIO_KEEP_MONTHS`
are removed.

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
├── routers/            # FastAPI route handlers (12 routers)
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

Each file carries its copyright and license, following the REUSE
specification: an SPDX header in the Python files, `REUSE.toml` for the
others. Check it with `hatch run reuse:lint`.
