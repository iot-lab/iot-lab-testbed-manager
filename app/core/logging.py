# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Logging configuration shared by the application and uvicorn.

Uvicorn installs its own logging config before importing the application; it
has no timestamp and leaves the application loggers unconfigured (only
warnings reach the output). This module replaces it with a single format,
timestamped, applied to the root logger and to the uvicorn loggers, so that
every line in the container log carries the date and time.

The uvicorn access log is silenced: app.core.access_log writes a richer one
(duration, login) through the application loggers.
"""

import logging.config

LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def logging_config(level: str = "INFO") -> dict:
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {"format": LOG_FORMAT, "datefmt": DATE_FORMAT},
        },
        "handlers": {
            "default": {
                "class": "logging.StreamHandler",
                "formatter": "default",
                "stream": "ext://sys.stderr",
            },
        },
        "root": {"handlers": ["default"], "level": level.upper()},
        "loggers": {
            "uvicorn": {"handlers": ["default"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"level": "INFO"},
            "uvicorn.access": {
                "handlers": [],
                "level": "WARNING",
                "propagate": False,
            },
            # Access lines are INFO: keep them when LOG_LEVEL is WARNING
            "app.access": {"level": "INFO"},
        },
    }


def configure_logging(level: str = "INFO") -> None:
    logging.config.dictConfig(logging_config(level))
