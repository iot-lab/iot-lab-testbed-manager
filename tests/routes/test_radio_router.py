# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Routes of the radio links and of their measures."""

import io
import tarfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.deps import get_ldap_client, get_radio_service
from app.core.security import get_current_user
from app.main import app
from app.schemas.user import User
from app.services.radio_files import MEASURE_FILES
from app.services.radio_service import RadioService
from tests.radio_helpers import write_measure

NODES = {"m3-1": "measured", "m3-2": "measured", "m3-3": "no_answer"}
LINKS = {("m3-1", "m3-2", 26, 3): 50, ("m3-2", "m3-1", 26, 3): 25}
BASE = "/sites/lille/radio/ieee802154"
MEASURE = "20261204T220012Z"


@pytest.fixture(autouse=True)
def clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def mails(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    send_email = AsyncMock()
    monkeypatch.setattr("app.routers.radio.send_email", send_email)
    return send_email


@pytest.fixture
def client(tmp_path: Path, mails: AsyncMock) -> TestClient:
    """The API with its radio measures in a temporary directory, and the
    nodes m3-1 to m3-5 on the site lille."""
    settings = get_settings().model_copy(
        update={"radio_path": str(tmp_path / "radio"), "radio_upload_user": "radiomap"}
    )
    oar = MagicMock()
    oar.get_nodes_properties_by_na = AsyncMock(
        return_value={f"m3-{index}.lille.iot-lab.info": {} for index in range(1, 6)}
    )
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_radio_service] = lambda: RadioService(oar, settings)
    return TestClient(app, raise_server_exceptions=False)


def login(name: str, admin: bool = False) -> None:
    """Makes the requests come from a user."""
    ldap = MagicMock()
    ldap.is_user_admin.return_value = admin
    app.dependency_overrides[get_current_user] = lambda: User(login=name)
    app.dependency_overrides[get_ldap_client] = lambda: ldap


def files_of(tmp_path: Path, **args) -> dict[str, bytes]:
    """The files of a measure, as iot-lab-radio uploads them."""
    directory = write_measure(tmp_path / "files", NODES, LINKS, **args)
    return {name: (directory / name).read_bytes() for name in MEASURE_FILES}


@pytest.fixture
def uploaded(client: TestClient, tmp_path: Path) -> TestClient:
    """The API with one published measure."""
    login("radiomap")
    response = client.post(f"{BASE}/measures", files=files_of(tmp_path))
    assert response.status_code == 200
    app.dependency_overrides.pop(get_current_user)
    return client


class TestWithoutMeasure:
    def test_no_radio(self, client: TestClient) -> None:
        assert client.get("/radio").json() == {"items": []}
        assert client.get("/sites/lille/radio").json() == {"items": []}
        assert client.get(f"{BASE}/measures").json() == {"items": []}

    def test_no_links(self, client: TestClient) -> None:
        response = client.get(f"{BASE}/links")

        assert response.status_code == 404
        assert response.json()["message"] == "No radio measure of ieee802154 on lille"
        assert client.get(f"{BASE}/neighbors").status_code == 404

    @pytest.mark.parametrize(
        "path",
        [
            "/sites/Lille/radio",
            "/sites/lille/radio/lora/links",
            f"{BASE}/measures/2026",
            f"{BASE}/links?node=m3",
            f"{BASE}/links?min_prr=2",
            f"{BASE}/links?format=xml",
        ],
    )
    def test_invalid_requests(self, client: TestClient, path: str) -> None:
        assert client.get(path).status_code == 422


class TestUpload:
    def test_by_the_account_of_the_campaigns(
        self, client: TestClient, tmp_path: Path, mails: AsyncMock
    ) -> None:
        login("radiomap")
        response = client.post(f"{BASE}/measures", files=files_of(tmp_path))

        assert response.status_code == 200
        assert response.json() == {
            "id": MEASURE,
            "state": "published",
            "checks": [
                {"name": "measured", "ok": True, "detail": "2 of 3 nodes measured"}
            ],
        }
        summary = client.get("/sites/lille/radio").json()["items"][0]
        assert (summary["measure"], summary["links"]) == (MEASURE, 2)
        subject, body, to_address = mails.call_args.args[3:]
        assert subject == "[IoT-LAB] radio measure of ieee802154 on lille: published"
        assert "Nodes not measured: m3-3 (no_answer)" in body
        assert to_address == get_settings().smtp_admin_email

    def test_by_an_admin(self, client: TestClient, tmp_path: Path) -> None:
        login("alice", admin=True)

        assert (
            client.post(f"{BASE}/measures", files=files_of(tmp_path)).status_code == 200
        )

    def test_refused_to_the_other_users(
        self, client: TestClient, tmp_path: Path
    ) -> None:
        files = files_of(tmp_path)
        assert client.post(f"{BASE}/measures", files=files).status_code == 401

        login("bob")
        response = client.post(f"{BASE}/measures", files=files)
        assert response.status_code == 403
        assert client.get(f"{BASE}/measures").json() == {"items": []}

    def test_draft_is_not_served(
        self, client: TestClient, tmp_path: Path, mails: AsyncMock
    ) -> None:
        login("radiomap")
        nodes = {"m3-1": "measured", "m3-2": "no_answer", "m3-3": "no_answer"}
        directory = write_measure(tmp_path / "draft", nodes, {})
        files = {name: (directory / name).read_bytes() for name in MEASURE_FILES}

        response = client.post(f"{BASE}/measures", files=files)

        assert (response.status_code, response.json()["state"]) == (200, "draft")
        assert client.get("/sites/lille/radio").json() == {"items": []}
        assert mails.call_args.args[3].endswith("on lille: draft")

    def test_missing_file(self, client: TestClient, tmp_path: Path) -> None:
        login("radiomap")
        files = files_of(tmp_path)
        del files["rounds.csv"]

        response = client.post(f"{BASE}/measures", files=files)

        assert response.status_code == 400
        assert response.json()["message"] == "Missing files: rounds.csv"

    def test_wrong_files(self, client: TestClient, tmp_path: Path) -> None:
        login("radiomap")
        files = {**files_of(tmp_path), "nodes.csv": b"node\n"}

        response = client.post(f"{BASE}/measures", files=files)

        assert response.status_code == 400
        assert response.json()["message"].startswith("nodes.csv: the columns must be")
        assert client.get(f"{BASE}/measures").json() == {"items": []}

    def test_measure_of_another_site(self, client: TestClient, tmp_path: Path) -> None:
        login("radiomap")
        response = client.post(
            "/sites/paris/radio/ieee802154/measures", files=files_of(tmp_path)
        )

        assert response.status_code == 404
        assert response.json()["message"] == "Unknown site paris"

    def test_twice(self, uploaded: TestClient, tmp_path: Path) -> None:
        login("radiomap")
        response = uploaded.post(f"{BASE}/measures", files=files_of(tmp_path))

        assert response.status_code == 409
        assert response.json()["message"] == f"Measure {MEASURE} already uploaded"

    def test_mail_that_fails_does_not_fail_the_upload(
        self, client: TestClient, tmp_path: Path, mails: AsyncMock
    ) -> None:
        mails.side_effect = OSError("no relay")
        login("radiomap")

        response = client.post(f"{BASE}/measures", files=files_of(tmp_path))

        assert response.status_code == 200
        assert len(client.get("/radio").json()["items"]) == 1


class TestLinks:
    def test_summary(self, uploaded: TestClient) -> None:
        expected = {
            "site": "lille",
            "radio": "ieee802154",
            "measure": MEASURE,
            "date": "2026-12-04T22:00:12Z",
            "oldest": "2026-12-04T22:00:12Z",
            "channels": [26],
            "powers": [3],
            "default": {"channel": 26, "power": 3},
            "candidates": 3,
            "measured": 2,
            "links": 2,
        }
        assert uploaded.get("/radio").json() == {"items": [expected]}
        assert uploaded.get("/sites/lille/radio").json() == {"items": [expected]}
        assert uploaded.get("/sites/paris/radio").json() == {"items": []}

    def test_links_without_credentials(self, uploaded: TestClient) -> None:
        links = uploaded.get(f"{BASE}/links").json()

        assert links["configuration"] == {"channel": 26, "power": 3}
        assert [(link["tx"], link["rx"], link["prr"]) for link in links["items"]] == [
            ("m3-1", "m3-2", 1.0),
            ("m3-2", "m3-1", 0.5),
        ]
        assert [(node["node"], node["measured"]) for node in links["nodes"]] == [
            ("m3-1", "2026-12-04T22:00:12Z"),
            ("m3-2", "2026-12-04T22:00:12Z"),
            ("m3-3", None),
        ]
        assert links["truncated"] is False

    def test_links_of_a_node_or_of_a_set(self, uploaded: TestClient) -> None:
        of_node = uploaded.get(f"{BASE}/links?node=m3-1&min_prr=0.9&channel=26&power=3")
        assert [link["rx"] for link in of_node.json()["items"]] == ["m3-2"]

        inside = uploaded.get(f"{BASE}/links?nodes=m3-1,m3-3").json()
        assert inside["items"] == []
        assert [node["node"] for node in inside["nodes"]] == ["m3-1", "m3-3"]

        assert uploaded.get(f"{BASE}/links?min_rssi=-50").json()["items"] == []

    def test_links_as_csv(self, uploaded: TestClient) -> None:
        response = uploaded.get(f"{BASE}/links?format=csv&node=m3-2")

        assert response.headers["content-type"].startswith("text/csv")
        assert response.text == (
            "tx,rx,sent,received,prr,rssi,rssi_std,rssi_min,rssi_max,lqi,measure\n"
            f"m3-2,m3-1,50,25,0.5,-60.0,0.0,-60,-60,255.0,{MEASURE}\n"
            f"m3-1,m3-2,50,50,1.0,-60.0,0.0,-60,-60,255.0,{MEASURE}\n"
        )

    @pytest.mark.parametrize(
        "query, message",
        [
            ("channel=11", "Configuration not measured: channel 11, power 3"),
            ("node=m3-1&nodes=m3-2", "node and nodes cannot be given together"),
            ("nodes=m3-1,../etc", "Invalid nodes, at most 300 names like m3-12"),
        ],
    )
    def test_wrong_requests(
        self, uploaded: TestClient, query: str, message: str
    ) -> None:
        response = uploaded.get(f"{BASE}/links?{query}")

        assert response.status_code == 400
        assert response.json()["message"] == message

    def test_neighbors(self, uploaded: TestClient) -> None:
        neighbors = uploaded.get(f"{BASE}/neighbors?min_prr=0.9").json()

        assert neighbors["items"] == [
            {
                "node": "m3-1",
                "network_address": "m3-1.lille.iot-lab.info",
                "measured": "2026-12-04T22:00:12Z",
                "hears": 0,
                "heard_by": 1,
            },
            {
                "node": "m3-2",
                "network_address": "m3-2.lille.iot-lab.info",
                "measured": "2026-12-04T22:00:12Z",
                "hears": 1,
                "heard_by": 0,
            },
            {
                "node": "m3-3",
                "network_address": "m3-3.lille.iot-lab.info",
                "measured": None,
                "hears": 0,
                "heard_by": 0,
            },
        ]


class TestMeasures:
    def test_list_and_details(self, uploaded: TestClient) -> None:
        (measure,) = uploaded.get(f"{BASE}/measures").json()["items"]
        assert (measure["id"], measure["state"], measure["links"]) == (
            MEASURE,
            "published",
            2,
        )

        details = uploaded.get(f"{BASE}/measures/{MEASURE}").json()
        assert details["measure"]["experiment"] == 1234
        assert [node["status"] for node in details["nodes"]] == [
            "measured",
            "measured",
            "no_answer",
        ]
        assert uploaded.get(f"{BASE}/measures/20270101T000000Z").status_code == 404

    def test_download(self, uploaded: TestClient) -> None:
        response = uploaded.get(f"{BASE}/measures/{MEASURE}/download")

        assert response.status_code == 200
        assert response.headers["content-disposition"] == (
            f'attachment; filename="radio-lille-ieee802154-{MEASURE}.tar"'
        )
        with tarfile.open(fileobj=io.BytesIO(response.content)) as tar:
            assert sorted(tar.getnames()) == sorted(
                f"{MEASURE}/{name}" for name in MEASURE_FILES
            )
        assert (
            uploaded.get(f"{BASE}/measures/20270101T000000Z/download").status_code
            == 404
        )

    def test_rejected_by_an_admin(self, uploaded: TestClient) -> None:
        login("alice", admin=True)
        response = uploaded.put(
            f"{BASE}/measures/{MEASURE}", json={"state": "rejected"}
        )

        assert (response.status_code, response.json()["state"]) == (200, "rejected")
        assert uploaded.get("/radio").json() == {"items": []}

        uploaded.put(f"{BASE}/measures/{MEASURE}", json={"state": "published"})
        assert len(uploaded.get("/radio").json()["items"]) == 1

    def test_removed_by_an_admin(self, uploaded: TestClient) -> None:
        login("alice", admin=True)

        assert uploaded.delete(f"{BASE}/measures/{MEASURE}").status_code == 204
        assert uploaded.get(f"{BASE}/measures").json() == {"items": []}
        assert uploaded.get(f"{BASE}/links").status_code == 404
        assert uploaded.delete(f"{BASE}/measures/{MEASURE}").status_code == 404

    def test_changes_refused_to_the_other_users(self, uploaded: TestClient) -> None:
        change = {"state": "rejected"}
        assert (
            uploaded.put(f"{BASE}/measures/{MEASURE}", json=change).status_code == 401
        )
        assert uploaded.delete(f"{BASE}/measures/{MEASURE}").status_code == 401

        login("radiomap")
        assert (
            uploaded.put(f"{BASE}/measures/{MEASURE}", json=change).status_code == 403
        )
        assert uploaded.delete(f"{BASE}/measures/{MEASURE}").status_code == 403
        assert len(uploaded.get("/radio").json()["items"]) == 1

    def test_invalid_state(self, uploaded: TestClient) -> None:
        login("alice", admin=True)
        response = uploaded.put(f"{BASE}/measures/{MEASURE}", json={"state": "lost"})

        assert response.status_code == 422
