# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import re

from pydantic import BaseModel, ConfigDict

from app.schemas.common import FILE_NAME_PATTERN, ResourceType


class Firmware(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str | None = None
    description: str | None = None
    filename: str | None = None
    # Free-form as in the Java service: the portal offers whatever archis the
    # testbed reports, which is not limited to the ArchiRadio/Archi enums.
    archi: str | None = None
    os: str | None = None
    type: ResourceType | None = None

    def validate_fields(self) -> None:
        if not self.name or not re.match(FILE_NAME_PATTERN, self.name):
            raise ValueError("Invalid firmware name")
        if not self.filename or not re.match(FILE_NAME_PATTERN, self.filename):
            raise ValueError("Invalid firmware file name")
        if self.type is None:
            raise ValueError(
                "Invalid firmware type: should be predefined or userdefined"
            )
