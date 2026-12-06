# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Server
    api_port: int = 8081
    api_prefix: str = "/api"
    # Level of the application loggers (uvicorn's stay at INFO)
    log_level: str = "INFO"

    # Largest accepted firmware (library uploads, experiment submissions and
    # flash commands), in MiB. The Java service hardcoded 16.
    firmware_max_size_mb: int = 16

    # How often the cached testbed inventory (node properties) is refreshed.
    node_cache_ttl_seconds: int = 600

    # How long a successful authentication (and an admin check) is reused
    # without asking LDAP again, seconds; 0 disables it. A changed password
    # or a deactivated account takes effect after at most this time.
    auth_cache_seconds: int = 30

    # Hour of day (local time) for the nightly background jobs. Set
    # statistics_hour to a negative value to disable the statistics task.
    statistics_hour: int = 4
    activation_cleanup_hour: int = 3
    # Weekly usage summary of the statistics page of the web portal, built
    # from the statistics cache: day of the week (0 Monday, negative
    # disables it) and hour of day (local time), after the statistics task.
    statistics_summary_weekday: int = 0
    statistics_summary_hour: int = 5

    # Personal tokens and portal session: ES256 JWTs signed with this key
    # (PEM, on one line with literal \\n sequences when passed through an env
    # file). Empty disables the tokens: HTTP Basic only.
    tokens_file: str = ".iotlab-tokens.json"
    jwt_private_key: str = ""
    jwt_key_id: str = "1"
    jwt_issuer: str = "https://www.iot-lab.info/api"
    # Secure flag of the session cookie; False only for a local HTTP setup
    session_cookie_secure: bool = True

    # LDAP
    ldap_host: str
    ldap_people_dn: str
    ldap_group_dn: str
    ldap_user_web_dn: str
    ldap_user_web_password: str
    ldap_user_uid_number_min: int = 20000
    # Group given to accounts created in batch (POST /users?nbusers=N)
    ldap_group_batch_name: str = "training"
    ldap_user_gid_number: str
    ldap_user_quota_nfs: str = ""
    ldap_user_home_path: str
    ldap_email_admin: str

    # OAR scheduler
    oar_api_url: str
    # Requests sent to the OAR API at the same time by one worker; 0: no
    # bound. The OAR API serves one request per FastCGI process (30 in
    # prod) and Apache drops the connections beyond its 150 workers: the
    # extra requests wait in the testbed manager instead. 8: with 4
    # workers, about one request per FastCGI process.
    oar_api_max_requests: int = 8
    oar_db_host: str
    oar_db_name: str
    oar_db_user: str
    oar_db_password: str

    # Filesystem paths
    experiments_home_path: str
    experiments_profiles_path: str
    firmwares_path: str

    # SMTP
    smtp_host: str
    smtp_port: int = 25
    smtp_admin_email: str

    # Web
    web_api_url: str

    # Streaming proxy of the measures: admin API (data deletion of
    # deleted users), disabled when empty. The token also authenticates
    # the proxy (core/security.py require_streaming_proxy)
    streaming_admin_url: str = ""
    streaming_admin_token: str = ""
    # Destinations of the streamed measures of each user, a file in the
    # user directory of experiments_home_path. Their secrets are encrypted
    # with streaming_secret_key (Fernet key, cryptography.fernet); without
    # it, destinations with a secret are refused.
    streaming_destinations_file: str = ".streaming-destinations.json"
    streaming_secret_key: str = ""
    # Nodes streaming their measures in one experiment, at most
    streaming_max_nodes: int = 50
    # Different images (yocto:<distro>, oci, oci:<reference>) chosen for the
    # open Linux nodes of an experiment on a site, at most: the same value as
    # MAX_IMAGES of the site managers
    max_images_per_site: int = Field(default=4, ge=1)

    # Radio links between the nodes, measured by the campaigns of
    # iot-lab-radio. Directory of the measures; empty: "radio" under
    # experiments_home_path
    radio_path: str = ""
    # Account uploading the measures, besides the admins; empty: admins only
    radio_upload_user: str = ""
    # Share of the nodes of a campaign that must be measured for its measure
    # to be published without an admin
    radio_min_measured: float = 0.5
    # Nodes missing in the last measure keep the links of an older one, at
    # most this much older
    radio_max_age_weeks: int = 8
    # Months the old measures are kept
    radio_keep_months: int = 12

    # Site managers — comma-separated "site:url" pairs
    # e.g. SITEMANAGER_URLS=grenoble:http://grenoble.iot-lab.info:8080/eh,paris:http://...
    sitemanager_urls: str = ""

    @property
    def site_manager_map(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for pair in self.sitemanager_urls.split(","):
            pair = pair.strip()
            if ":" in pair:
                site, url = pair.split(":", 1)
                result[site.strip()] = url.strip()
        return result


@lru_cache
def get_settings() -> Settings:
    return Settings()
