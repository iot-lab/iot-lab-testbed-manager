# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Images the sites offer to the open Linux nodes, per OAR archi.

The site manager of a site answers them on GET /images (OPEN_LINUX_IMAGES of
the site): the default choice, the Yocto distros and whether the nodes boot
OCI images. The archis are the first part of the OAR archi (a8, rpi3,
jetson-orin). The values of image= are normalized by
app.schemas.experiment.normalize_image."""

from pydantic import BaseModel

DEFAULT_IMAGE = "default"
YOCTO_PREFIX = "yocto:"
OCI = "oci"
OCI_PREFIX = "oci:"


class ArchiImages(BaseModel):
    """Images a site offers for an OAR archi (same fields as the site
    manager): its default choice, the Yocto distros and whether its nodes
    boot OCI images"""

    default: str
    yocto: list[str]
    oci: bool


class YoctoImages(BaseModel):
    """Images offered for an OAR archi on a site: the Yocto distros (none for
    an archi without Yocto image), the Yocto distro its nodes boot by default
    (none when the default is not a Yocto image) and the full default choice
    of the site (yocto:<distro> or oci)"""

    distros: list[str]
    default: str | None = None
    default_image: str


def archi_base(archi: str) -> str:
    """OAR archi without its second part, the key of the offers.

    >>> archi_base("jetson-orin:ampere")
    'jetson-orin'
    """
    return archi.split(":")[0].lower()


def yocto_images(offers: dict[str, ArchiImages]) -> dict[str, YoctoImages]:
    """Images of every archi the site offers, with its default choice"""
    result: dict[str, YoctoImages] = {}
    for archi, offer in sorted(offers.items()):
        default = None
        if offer.default.startswith(YOCTO_PREFIX):
            default = offer.default[len(YOCTO_PREFIX) :]
        result[archi] = YoctoImages(
            distros=sorted(offer.yocto),
            default=default,
            default_image=offer.default,
        )
    return result


def image_offered(offers: dict[str, ArchiImages], archi: str, image: str) -> bool:
    """Whether the nodes of an archi can boot a normalized image on a site,
    as the site manager decides it.

    An archi without offer (a type not switched on the site) boots its
    default image, or an image of the user as before the image choice (the
    site decides which types can)."""
    if image == DEFAULT_IMAGE:
        return True
    offer = offers.get(archi)
    if image.startswith(YOCTO_PREFIX):
        return offer is not None and image[len(YOCTO_PREFIX) :] in offer.yocto
    if image == OCI:
        return offer is not None and offer.oci
    return offer is None or offer.oci


def offered_images(offer: ArchiImages | None) -> str:
    """Images an archi offers, for a refusal message"""
    if offer is None:
        return "none"
    images = [f"{YOCTO_PREFIX}{distro}" for distro in sorted(offer.yocto)]
    if offer.oci:
        images += [OCI, f"{OCI_PREFIX}<reference>"]
    return ", ".join(images) or "none"
