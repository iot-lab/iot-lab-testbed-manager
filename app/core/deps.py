# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""FastAPI dependency factories for services and clients."""

from fastapi import Depends

from app.clients.ldap_client import LdapClient
from app.clients.oar_client import OarClient
from app.core.config import Settings, get_settings
from app.services.destinations_service import DestinationsService
from app.services.experiment_service import ExperimentService
from app.services.experiments_service import ExperimentsService
from app.services.firmware_service import FirmwareService
from app.services.nodes_service import NodesService
from app.services.profiles_service import ProfilesService
from app.services.radio_service import RadioService
from app.services.site_images_service import SiteImagesService
from app.services.statistics_service import StatisticsService
from app.services.tokens_service import TokensService
from app.services.users_service import UsersService


def get_ldap_client(settings: Settings = Depends(get_settings)) -> LdapClient:
    return LdapClient(settings)


def get_oar_client(settings: Settings = Depends(get_settings)) -> OarClient:
    return OarClient(settings)


def get_experiments_service(
    oar_client: OarClient = Depends(get_oar_client),
) -> ExperimentsService:
    return ExperimentsService(oar_client)


_site_images_services: dict[str, SiteImagesService] = {}


def get_site_images_service(
    settings: Settings = Depends(get_settings),
) -> SiteImagesService:
    """One instance per site managers map in a process: it keeps the offers
    of the sites between requests"""
    key = settings.sitemanager_urls
    if key not in _site_images_services:
        _site_images_services[key] = SiteImagesService(settings)
    return _site_images_services[key]


def get_experiment_service(
    oar_client: OarClient = Depends(get_oar_client),
    settings: Settings = Depends(get_settings),
    site_images: SiteImagesService = Depends(get_site_images_service),
) -> ExperimentService:
    return ExperimentService(oar_client, settings, site_images)


def get_firmware_service(
    settings: Settings = Depends(get_settings),
) -> FirmwareService:
    return FirmwareService(settings)


def get_nodes_service(
    oar_client: OarClient = Depends(get_oar_client),
    settings: Settings = Depends(get_settings),
) -> NodesService:
    return NodesService(oar_client, settings)


def get_profiles_service(
    settings: Settings = Depends(get_settings),
) -> ProfilesService:
    return ProfilesService(settings)


def get_radio_service(
    oar_client: OarClient = Depends(get_oar_client),
    settings: Settings = Depends(get_settings),
) -> RadioService:
    return RadioService(oar_client, settings)


def get_destinations_service(
    settings: Settings = Depends(get_settings),
) -> DestinationsService:
    return DestinationsService(settings)


def get_statistics_service(
    settings: Settings = Depends(get_settings),
) -> StatisticsService:
    return StatisticsService(settings)


_tokens_services: dict[tuple[str, str], TokensService] = {}


def get_tokens_service(settings: Settings = Depends(get_settings)) -> TokensService:
    """One instance per store in a process: it keeps the mtime cache and the
    last_used throttle between requests"""
    key = (settings.experiments_home_path, settings.tokens_file)
    if key not in _tokens_services:
        _tokens_services[key] = TokensService(settings)
    return _tokens_services[key]


def get_users_service(
    ldap_client: LdapClient = Depends(get_ldap_client),
    settings: Settings = Depends(get_settings),
    tokens: TokensService = Depends(get_tokens_service),
    oar_client: OarClient = Depends(get_oar_client),
) -> UsersService:
    return UsersService(ldap_client, settings, tokens, oar_client)
