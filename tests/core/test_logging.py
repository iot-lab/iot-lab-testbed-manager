# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the logging configuration."""

import logging
import re

from app.core.logging import DATE_FORMAT, configure_logging, logging_config

_TIMESTAMP = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}"


class TestLoggingConfig:
    def test_default_format_has_timestamp(self):
        fmt = logging_config()["formatters"]["default"]
        formatter = logging.Formatter(fmt["format"], fmt["datefmt"])
        record = logging.LogRecord(
            "app.test", logging.INFO, __file__, 1, "hello %s", ("world",), None
        )
        line = formatter.format(record)
        assert re.match(rf"^{_TIMESTAMP} INFO \[app.test\] hello world$", line)

    def test_uvicorn_access_log_is_replaced(self):
        loggers = logging_config("WARNING")["loggers"]
        assert loggers["uvicorn.access"]["handlers"] == []
        assert loggers["app.access"]["level"] == "INFO"

    def test_level_applies_to_root(self):
        configure_logging("DEBUG")
        assert logging.getLogger().level == logging.DEBUG
        configure_logging("INFO")
        assert logging.getLogger().level == logging.INFO

    def test_date_format_is_iso_like(self):
        assert DATE_FORMAT == "%Y-%m-%d %H:%M:%S"
