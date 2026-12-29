# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for OarClient and its pure helpers."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.clients.oar_client import (
    NodeException,
    OarClient,
    OarException,
    _build_job_details,
    _compute_cluster_size,
    _fmt_walltime,
    _iso8601,
    _parse_oar_error,
)
from app.clients.rest_client import RestClientError


@pytest.fixture
def oar_settings():
    s = MagicMock()
    s.oar_api_url = "http://oar/api"
    s.oar_db_host = "localhost"
    s.oar_db_name = "oar"
    s.oar_db_user = "oar"
    s.oar_db_password = "oar"
    return s


class TestOarHelpers:
    def test_fmt_walltime(self):
        assert _fmt_walltime(3661) == ",walltime=1:1:1"
        assert _fmt_walltime(3600) == ",walltime=1:0:0"
        assert _fmt_walltime(0) == ",walltime=0:0:0"

    def test_iso8601(self):
        result = _iso8601(0)
        assert result == "1970-01-01T00:00:00Z"

    def test_parse_oar_error_admission(self):
        msg = "blah [ADMISSION RULE] quota exceeded Cmd: /bin/sleep"
        result = _parse_oar_error(msg)
        assert "quota exceeded" in result
        assert "[ADMISSION RULE]" not in result

    def test_parse_oar_error_plain(self):
        msg = "generic error"
        assert _parse_oar_error(msg) == "generic error"

    def test_compute_cluster_size_empty(self):
        assert _compute_cluster_size(5, []) is None

    def test_compute_cluster_size_fits(self):
        assert _compute_cluster_size(3, [2, 4, 8]) == 4

    def test_compute_cluster_size_exceeds(self):
        assert _compute_cluster_size(10, [2, 4, 8]) == 8

    def test_build_job_details_running(self):
        item = {
            "id": 1,
            "name": "myexp",
            "owner": "alice",
            "state": "Running",
            "submission_time": 1000,
            "start_time": 2000,
            "stop_time": 0,
            "command": "/bin/sleep 3600",
            "resources": [],
            "scheduled_start": 2000,
            "wanted_resources": "",
        }
        job = _build_job_details(item, api_time=5000, by_id=None)
        assert job.id == 1
        assert job.user == "alice"
        assert job.state == "Running"
        assert job.effective_duration == (5000 - 2000) // 60

    def test_build_job_details_terminated(self):
        item = {
            "id": 2,
            "name": "done",
            "owner": "bob",
            "state": "Terminated",
            "submission_time": 100,
            "start_time": 200,
            "stop_time": 500,
            "command": "/bin/sleep 600",
            "resources": [],
            "scheduled_start": 200,
            "wanted_resources": "",
        }
        job = _build_job_details(item, api_time=600, by_id=None)
        assert job.effective_duration == (500 - 200) // 60

    def test_build_job_details_error_mapped_to_stopped(self):
        item = {
            "id": 3,
            "name": "err",
            "owner": "c",
            "state": "Error",
            "submission_time": 0,
            "start_time": 0,
            "stop_time": 0,
            "command": "/bin/sleep 0",
            "resources": [],
            "wanted_resources": "",
            "scheduled_start": 0,
        }
        job = _build_job_details(item, api_time=0, by_id=None)
        assert job.state == "Stopped"

    def test_build_job_details_waiting_zero_duration(self):
        item = {
            "id": 4,
            "name": "w",
            "owner": "d",
            "state": "Waiting",
            "submission_time": 100,
            "start_time": 0,
            "stop_time": 0,
            "command": "/bin/sleep 300",
            "resources": [],
            "wanted_resources": "",
            "scheduled_start": 0,
        }
        job = _build_job_details(item, api_time=200, by_id=None)
        assert job.effective_duration == 0

    def test_build_job_details_include_nodes(self):
        item = {
            "id": 5,
            "name": "n",
            "owner": "e",
            "state": "Running",
            "submission_time": 0,
            "start_time": 0,
            "stop_time": 0,
            "command": "/bin/sleep 0",
            "resources": [{"id": 1}, {"id": 2}, {"id": 999}],
            "wanted_resources": "",
            "scheduled_start": 0,
        }
        by_id = {
            1: {"network_address": "m3-1.grenoble.iot-lab.info"},
            2: {"network_address": "m3-2.grenoble.iot-lab.info"},
        }
        job = _build_job_details(item, api_time=0, by_id=by_id)
        # Resource 999 is unknown to the inventory (ghost resource): skipped
        assert job.nb_nodes == 2
        assert job.nodes == {
            "m3-1.grenoble.iot-lab.info",
            "m3-2.grenoble.iot-lab.info",
        }

    def test_build_job_details_without_inventory_counts_resources(self):
        item = {
            "id": 5,
            "name": "n",
            "owner": "e",
            "state": "Running",
            "submission_time": 0,
            "start_time": 0,
            "stop_time": 0,
            "command": "/bin/sleep 0",
            "resources": [{"id": 1}, {"id": 2}],
            "wanted_resources": "",
            "scheduled_start": 0,
        }
        job = _build_job_details(item, api_time=0, by_id=None)
        assert job.nb_nodes == 2
        assert job.nodes is None

    def test_build_job_details_alias_nb_nodes(self):
        item = {
            "id": 6,
            "name": "a",
            "owner": "f",
            "state": "Waiting",
            "submission_time": 0,
            "start_time": 0,
            "stop_time": 0,
            "command": "/bin/sleep 0",
            "resources": [],
            "wanted_resources": "network_address=3,network_address=2+",
            "scheduled_start": 0,
        }
        job = _build_job_details(item, api_time=0, by_id=None)
        assert job.nb_nodes == 5


class TestOarClient:
    @pytest.mark.anyio
    async def test_submit_job_physical(self, oar_settings):
        from app.schemas.experiment import PhysicalNodesExperiment

        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.post.return_value = '{"id": 42}'
        exp = MagicMock(spec=PhysicalNodesExperiment)
        exp.duration = 10
        exp.name = "myexp"
        exp.reservation = None
        exp.get_nodes_string.return_value = (
            "network_address in (m3-1.grenoble.iot-lab.info)"
        )
        result = await client.submit_job(exp, "alice")
        assert result == {"id": 42}

    @pytest.mark.anyio
    async def test_submit_job_rest_error_raises_oar_exception(self, oar_settings):
        from app.schemas.experiment import PhysicalNodesExperiment

        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.post.side_effect = RestClientError("quota exceeded")
        exp = MagicMock(spec=PhysicalNodesExperiment)
        exp.duration = 5
        exp.name = None
        exp.reservation = None
        exp.get_nodes_string.return_value = "n"
        with pytest.raises(OarException):
            await client.submit_job(exp, "alice")

    @pytest.mark.anyio
    async def test_submit_job_error_reports_the_oar_body(self, oar_settings):
        """The user sees OAR's reason, not the method/URL/status of the log."""
        from app.schemas.experiment import PhysicalNodesExperiment

        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.post.side_effect = RestClientError(
            "POST http://oar/jobs -> 400 Bad Request: quota exceeded",
            status_code=400,
            body="quota exceeded",
        )
        exp = MagicMock(spec=PhysicalNodesExperiment)
        exp.duration = 5
        exp.name = None
        exp.reservation = None
        exp.get_nodes_string.return_value = "n"
        with pytest.raises(OarException, match="^quota exceeded$"):
            await client.submit_job(exp, "alice")

    @pytest.mark.anyio
    async def test_submit_job_admission_rule_refusal(self, oar_settings):
        """A refusal of an admission rule is AdmissionRefused, with the
        reason of the rule only."""
        from app.clients.oar_client import AdmissionRefused
        from app.schemas.experiment import PhysicalNodesExperiment

        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.post.side_effect = RestClientError(
            "POST http://oar/jobs -> 400 Bad Request",
            status_code=400,
            body="[ADMISSION RULE] Error: you cannot have more than 2 waiting "
            "advance reservations.\\n Cmd: oarsub",
        )
        exp = MagicMock(spec=PhysicalNodesExperiment)
        exp.duration = 5
        exp.name = None
        exp.reservation = None
        exp.get_nodes_string.return_value = "n"
        with pytest.raises(
            AdmissionRefused,
            match="^Error: you cannot have more than 2 waiting advance reservations.$",
        ):
            await client.submit_job(exp, "alice")

    @pytest.mark.anyio
    async def test_submit_job_other_error_not_a_refusal(self, oar_settings):
        from app.clients.oar_client import AdmissionRefused
        from app.schemas.experiment import PhysicalNodesExperiment

        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.post.side_effect = RestClientError("down", body="Bad gateway")
        exp = MagicMock(spec=PhysicalNodesExperiment)
        exp.duration = 5
        exp.name = None
        exp.reservation = None
        exp.get_nodes_string.return_value = "n"
        with pytest.raises(OarException) as info:
            await client.submit_job(exp, "alice")
        assert not isinstance(info.value, AdmissionRefused)

    @pytest.mark.anyio
    async def test_stop_job_success(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.delete.return_value = '{"id": 42, "status": "Delete in progress"}'
        result = await client.stop_job(42, "alice")
        assert result["id"] == 42

    @pytest.mark.anyio
    async def test_stop_job_error_raises(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.delete.side_effect = RestClientError("not found")
        with pytest.raises(OarException):
            await client.stop_job(99, "alice")

    @pytest.mark.anyio
    async def test_get_resources_properties(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "items": [
                    {
                        "id": 1,
                        "network_address": "m3-1.grenoble.iot-lab.info",
                        "site": "grenoble",
                        "archi": "m3:at86rf231",
                        "uid": "aaaa",
                        "production": "YES",
                        "state": "Alive",
                        "mobile": 0,
                        "camera": 0,
                        "power_control": 0,
                        "power_consumption": 0,
                        "radio_sniffing": 0,
                    },
                ]
            }
        )
        result = await client.get_resources_properties()
        assert 1 in result
        assert result[1]["network_address"] == "m3-1.grenoble.iot-lab.info"

    @pytest.mark.anyio
    async def test_get_resources_properties_excludes_non_production(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "items": [
                    {
                        "id": 1,
                        "network_address": "m3-1.grenoble.iot-lab.info",
                        "production": "NO",
                    },
                ]
            }
        )
        result = await client.get_resources_properties()
        assert 1 not in result

    @pytest.mark.anyio
    async def test_get_resources_properties_rest_error(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.side_effect = RestClientError("fail")
        with pytest.raises(OarException):
            await client.get_resources_properties()

    @pytest.mark.anyio
    async def test_get_cluster_size(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "items": [
                    {"id": 1, "cluster_4": True, "cluster_8": True, "cluster_16": True},
                ]
            }
        )
        result = await client.get_cluster_size("alice")
        assert result == [4, 8, 16]

    @pytest.mark.anyio
    async def test_get_cluster_size_error(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.side_effect = RestClientError("fail")
        with pytest.raises(OarException):
            await client.get_cluster_size("alice")

    @pytest.mark.anyio
    async def test_get_jobs_total(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps({"total": 5, "items": []})
        result = await client.get_jobs_total()
        assert "terminated" in result

    @pytest.mark.anyio
    async def test_get_jobs_total_per_user(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps({"items": [{"id": 1}, {"id": 2}]})
        result = await client.get_jobs_total("alice")
        assert result["terminated"] == 2

    @pytest.mark.anyio
    async def test_get_job_details(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "id": 42,
                "name": "e",
                "owner": "alice",
                "state": "Running",
                "submission_time": 0,
                "start_time": 1000,
                "stop_time": 0,
                "command": "/bin/sleep 600",
                "resources": [{"id": 1}],
                "scheduled_start": 1000,
                "wanted_resources": "",
                "api_timestamp": 2000,
            }
        )
        client._resources_by_id = {1: {"network_address": "m3-1.grenoble.iot-lab.info"}}
        result = await client.get_job_details(42, "alice")
        assert result.id == 42
        assert "m3-1.grenoble.iot-lab.info" in (result.nodes or [])

    @staticmethod
    def _job(job_id, state="Running"):
        return {
            "id": job_id,
            "name": "e",
            "owner": "alice",
            "state": state,
            "submission_time": 0,
            "start_time": 1000,
            "stop_time": 0,
            "command": "/bin/sleep 600",
            "resources": [{"id": 1}],
            "scheduled_start": 1000,
            "wanted_resources": "",
        }

    @staticmethod
    def _row(job_id, state="Running"):
        """A row of jobs/table, as the OAR API gives it."""
        return {
            "id": job_id,
            "job_id": job_id,
            "job_name": "e",
            "job_user": "alice",
            "state": state,
            "submission_time": 0,
            "start_time": 1000 if state == "Running" else 0,
            "stop_time": 0,
            "command": "/bin/sleep 600",
            "message": "R=2,W=0:28:0,J=B,N=e,T=deploy (Karma=0.000,quota_ok)",
        }

    def _client_with_active(self, oar_settings, *rows, scheduled=None, moving=None):
        """A client whose OAR API lists rows; moving: the rows of the list
        of the jobs in transition, those of rows in these states by default."""
        client = OarClient(oar_settings)
        client._rest = AsyncMock()

        async def get(path, headers=None):
            if path.startswith("jobs/table.json"):
                states = path.split("state=")[1].split("&")[0].split(",")
                items = [r for r in rows if r["state"] in states]
                if moving is not None and "Running" not in states:
                    items = list(moving)
                return json.dumps({"api_timestamp": 2000, "items": items})
            if path.startswith("jobs/details.json"):
                items = [
                    {"id": i, "scheduled_start": start}
                    for i, start in (scheduled or {}).items()
                ]
                return json.dumps({"api_timestamp": 2000, "items": items})
            job_id = int(path.split("/")[1])
            return json.dumps(
                {**self._job(job_id, "Terminated"), "api_timestamp": 2000}
            )

        client._rest.get.side_effect = get
        client._resources_by_id = {1: {"network_address": "m3-1.grenoble.iot-lab.info"}}
        return client

    def _paths(self, client):
        return [c.args[0] for c in client._rest.get.call_args_list]

    @pytest.mark.anyio
    async def test_recent_job_details_shared_by_the_polls(self, oar_settings):
        client = self._client_with_active(oar_settings, self._row(42), self._row(43))
        first = await client.get_job_details(42, "alice", recent=True)
        second = await client.get_job_details(43, "bob", recent=True)
        assert (first.id, first.state, first.user) == (42, "Running", "alice")
        assert (first.nb_nodes, first.nodes) == (2, None)
        assert first.start_date == first.scheduled_date
        assert second.id == 43
        # two OAR API calls for both polls: the lists of the active jobs and
        # of the jobs in transition
        active, moving = self._paths(client)
        assert active.startswith("jobs/table.json?state=Waiting,")
        assert "Terminated" not in active
        assert moving.startswith("jobs/table.json?state=toLaunch,Launching,")
        assert "Running" not in moving

    @pytest.mark.anyio
    async def test_recent_waiting_job_scheduled_from_the_details(self, oar_settings):
        client = self._client_with_active(
            oar_settings,
            self._row(42, "Waiting"),
            self._row(43, "Waiting"),
            scheduled={42: 5000, 43: 6000},
        )
        first = await client.get_job_details(42, "alice", recent=True)
        second = await client.get_job_details(43, "alice", recent=True)
        assert (first.state, first.nb_nodes) == ("Waiting", 0)
        assert first.scheduled_date == _iso8601(5000)
        assert second.scheduled_date == _iso8601(6000)
        paths = self._paths(client)
        assert len(paths) == 3
        assert paths[2].startswith("jobs/details.json?state=Waiting,Hold,")

    @pytest.mark.anyio
    async def test_recent_waiting_job_unknown_asked_alone(self, oar_settings):
        client = self._client_with_active(oar_settings, self._row(42, "Waiting"))
        result = await client.get_job_details(42, "alice", recent=True)
        assert result.state == "Terminated"
        assert self._paths(client)[-1] == "jobs/42/details.json"

    @pytest.mark.anyio
    async def test_recent_started_job_without_resources_asked_alone(self, oar_settings):
        row = {**self._row(42), "message": ""}
        client = self._client_with_active(oar_settings, row)
        result = await client.get_job_details(42, "alice", recent=True)
        assert result.state == "Terminated"
        assert self._paths(client)[-1] == "jobs/42/details.json"

    @pytest.mark.anyio
    async def test_recent_job_details_ended_job_asked_alone(self, oar_settings):
        client = self._client_with_active(oar_settings, self._row(42))
        result = await client.get_job_details(44, "alice", recent=True)
        assert result.state == "Terminated"
        assert self._paths(client)[-1] == "jobs/44/details.json"

    @pytest.mark.anyio
    @pytest.mark.parametrize("state", ["Launching", "Finishing"])
    async def test_recent_job_in_transition_from_its_list(self, oar_settings, state):
        client = self._client_with_active(oar_settings, self._row(42, state))
        result = await client.get_job_details(42, "alice", recent=True)
        assert result.state == state
        assert len(self._paths(client)) == 2

    @pytest.mark.anyio
    async def test_recent_job_ending_seen_before_the_active_list(self, oar_settings):
        client = self._client_with_active(
            oar_settings, self._row(42), moving=[self._row(42, "Finishing")]
        )
        result = await client.get_job_details(42, "alice", recent=True)
        assert result.state == "Finishing"

    @pytest.mark.anyio
    async def test_recent_job_out_of_transition_asked_alone(self, oar_settings):
        client = self._client_with_active(
            oar_settings, self._row(42, "Launching"), moving=[]
        )
        result = await client.get_job_details(42, "alice", recent=True)
        assert result.state == "Terminated"
        assert self._paths(client)[-1] == "jobs/42/details.json"

    @pytest.mark.anyio
    async def test_recent_transition_list_reloaded_sooner(
        self, oar_settings, monkeypatch
    ):
        from app.clients import oar_client

        clock = [100.0]
        monkeypatch.setattr(oar_client.time, "monotonic", lambda: clock[0])
        client = self._client_with_active(oar_settings, self._row(42))
        await client.get_job_details(42, "alice", recent=True)
        clock[0] += oar_client._TRANSITION_TTL_SECONDS
        await client.get_job_details(42, "alice", recent=True)
        assert ["Running" in p for p in self._paths(client)] == [True, False, False]

    @pytest.mark.anyio
    async def test_recent_job_details_reloaded_after_ttl(
        self, oar_settings, monkeypatch
    ):
        from app.clients import oar_client

        clock = [100.0]
        monkeypatch.setattr(oar_client.time, "monotonic", lambda: clock[0])
        client = self._client_with_active(oar_settings, self._row(42))
        await client.get_job_details(42, "alice", recent=True)
        clock[0] += oar_client._ACTIVE_JOBS_TTL_SECONDS
        await client.get_job_details(42, "alice", recent=True)
        # both lists loaded again
        assert client._rest.get.call_count == 4

    @pytest.mark.anyio
    async def test_job_details_not_recent_always_asked(self, oar_settings):
        client = self._client_with_active(oar_settings, self._job(42))
        result = await client.get_job_details(42, "alice")
        assert result.state == "Terminated"
        assert client._rest.get.call_args.args[0] == "jobs/42/details.json"

    @pytest.mark.anyio
    async def test_get_job_details_error(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.side_effect = RestClientError("fail")
        with pytest.raises(OarException):
            await client.get_job_details(99, "alice")

    @pytest.mark.anyio
    async def test_get_jobs_details(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "api_timestamp": 0,
                "items": [
                    {
                        "id": 1,
                        "name": "e",
                        "owner": "alice",
                        "state": "Terminated",
                        "submission_time": 0,
                        "start_time": 100,
                        "stop_time": 200,
                        "command": "/bin/sleep 600",
                        "resources": [],
                        "wanted_resources": "",
                        "scheduled_start": 100,
                    }
                ],
            }
        )
        client._resources_by_id = {}
        result = await client.get_jobs_details("Terminated", "10", "0", False)
        assert len(result) == 1

    @pytest.mark.anyio
    async def test_get_resources(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "api_timestamp": 0,
                "items": [
                    {
                        "id": 1,
                        "network_address": "m3-1.grenoble.iot-lab.info",
                        "site": "grenoble",
                        "archi": "m3:at86rf231",
                        "state": "Alive",
                        "production": "YES",
                        "uid": "1",
                        "mobile": 0,
                        "camera": 0,
                        "power_control": 0,
                        "power_consumption": 0,
                        "radio_sniffing": 0,
                    }
                ],
            }
        )
        client._resources_by_id = {}
        result = await client.get_resources("alice", "all", "all", "all")
        assert any(r.network_address == "m3-1.grenoble.iot-lab.info" for r in result)

    @pytest.mark.anyio
    async def test_get_resources_gpio(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "api_timestamp": 0,
                "items": [
                    {
                        "id": 1,
                        "network_address": "m3-1.grenoble.iot-lab.info",
                        "site": "grenoble",
                        "archi": "m3:at86rf231",
                        "state": "Alive",
                        "production": "YES",
                        "gpio": "2",
                    },
                    {
                        "id": 2,
                        "network_address": "m3-2.grenoble.iot-lab.info",
                        "site": "grenoble",
                        "archi": "m3:at86rf231",
                        "state": "Alive",
                        "production": "YES",
                    },
                ],
            }
        )
        client._resources_by_id = {}
        result = await client.get_resources("alice", "all", "all", "all")
        assert {r.network_address: r.gpio for r in result} == {
            "m3-1.grenoble.iot-lab.info": 2,
            "m3-2.grenoble.iot-lab.info": 0,
        }

    @pytest.mark.anyio
    async def test_get_resources_filters_site(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "api_timestamp": 0,
                "items": [
                    {
                        "id": 1,
                        "network_address": "m3-1.grenoble.iot-lab.info",
                        "site": "grenoble",
                        "archi": "m3:at86rf231",
                        "state": "Alive",
                        "production": "YES",
                        "uid": "1",
                        "mobile": 0,
                        "camera": 0,
                        "power_control": 0,
                        "power_consumption": 0,
                        "radio_sniffing": 0,
                    },
                    {
                        "id": 2,
                        "network_address": "a8-1.paris.iot-lab.info",
                        "site": "paris",
                        "archi": "a8:a8",
                        "state": "Alive",
                        "production": "YES",
                        "uid": "2",
                        "mobile": 0,
                        "camera": 0,
                        "power_control": 0,
                        "power_consumption": 0,
                        "radio_sniffing": 0,
                    },
                ],
            }
        )
        client._resources_by_id = {}
        result = await client.get_resources("alice", "grenoble", "all", "all")
        assert all(r.site == "grenoble" for r in result)

    @pytest.mark.anyio
    async def test_get_resources_by_id_lazy_loads(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps({"items": []})
        # _resources_by_id is None initially; calling triggers lazy load
        assert client._resources_by_id is None
        result = await client._get_resources_by_id()
        assert result == {}
        assert client._resources_by_id == {}

    @pytest.mark.anyio
    async def test_get_resources_by_id_cached(self, oar_settings):
        client = OarClient(oar_settings)
        client._resources_by_id = {1: {"network_address": "m3-1.grenoble"}}
        result = await client._get_resources_by_id()
        assert result == {1: {"network_address": "m3-1.grenoble"}}

    @pytest.mark.anyio
    async def test_get_api_timestamp(self, oar_settings):
        client = OarClient(oar_settings)
        client._pg = AsyncMock()
        client._pg.fetchval.return_value = 1704067200.0
        result = await client._get_api_timestamp()
        assert result == 1704067200

    @pytest.mark.anyio
    async def test_get_nodes_properties_by_na(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "items": [
                    {
                        "id": 1,
                        "network_address": "m3-1.grenoble.iot-lab.info",
                        "site": "grenoble",
                        "archi": "m3:at86rf231",
                        "production": "YES",
                        "state": "Alive",
                        "uid": "1",
                        "mobile": 0,
                        "camera": 0,
                        "power_control": 0,
                        "power_consumption": 0,
                        "radio_sniffing": 0,
                    }
                ]
            }
        )
        result = await client.get_nodes_properties_by_na()
        assert "m3-1.grenoble.iot-lab.info" in result

    @pytest.mark.anyio
    async def test_submit_job_alias_experiment(self, oar_settings):
        from app.schemas.experiment import AliasNodesExperiment

        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {"items": [{"id": 1, "cluster_4": True, "cluster_8": True}]}
        )
        client._rest.post.return_value = '{"id": 99}'

        exp = MagicMock(spec=AliasNodesExperiment)
        exp.duration = 10
        exp.name = "aliasexp"
        exp.reservation = None
        exp.nodes = []
        exp.get_nodes_string.return_value = "network_address=4+"
        result = await client.submit_job(exp, "alice")
        assert result == {"id": 99}

    @pytest.mark.anyio
    async def test_submit_job_with_reservation(self, oar_settings):
        from app.schemas.experiment import PhysicalNodesExperiment

        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.post.return_value = '{"id": 77}'
        exp = MagicMock(spec=PhysicalNodesExperiment)
        exp.duration = 10
        exp.name = "reserved"
        exp.reservation = "2024-01-01T10:00:00"
        exp.get_nodes_string.return_value = "network_address in (m3-1.grenoble)"
        result = await client.submit_job(exp, "alice")
        assert result == {"id": 77}
        call_body = json.loads(client._rest.post.call_args[0][1])
        assert call_body["reservation"] == "2024-01-01T10:00:00"

    @pytest.mark.anyio
    @pytest.mark.parametrize("reservation", [1704103200, "1704103200"])
    async def test_submit_job_with_epoch_reservation(self, oar_settings, reservation):
        """Clients send epoch seconds; OAR gets "YYYY-MM-DD HH:MM:SS" (UTC).

        iotlab-experiment reload sends them as a string.
        """
        from app.schemas.experiment import PhysicalNodesExperiment

        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.post.return_value = '{"id": 78}'
        exp = MagicMock(spec=PhysicalNodesExperiment)
        exp.duration = 10
        exp.name = "reserved"
        exp.reservation = reservation  # 2024-01-01T10:00:00Z
        exp.get_nodes_string.return_value = "network_address in (m3-1.grenoble)"
        await client.submit_job(exp, "alice")
        call_body = json.loads(client._rest.post.call_args[0][1])
        assert call_body["reservation"] == "2024-01-01 10:00:00"

    @pytest.mark.anyio
    async def test_get_jobs_total_error_raises(self, oar_settings):
        from app.clients.rest_client import RestClientError

        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.side_effect = RestClientError("fail")
        with pytest.raises(OarException):
            await client.get_jobs_total()

    @pytest.mark.anyio
    async def test_get_jobs_details_with_user_login(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "api_timestamp": 0,
                "items": [
                    {
                        "id": 1,
                        "name": "e",
                        "owner": "alice",
                        "state": "Terminated",
                        "submission_time": 0,
                        "start_time": 100,
                        "stop_time": 200,
                        "command": "/bin/sleep 600",
                        "resources": [],
                        "wanted_resources": "",
                        "scheduled_start": 100,
                    }
                ],
            }
        )
        client._resources_by_id = {}
        result = await client.get_jobs_details(
            "Terminated", "10", "0", False, user_login="alice"
        )
        assert len(result) == 1
        call_path = client._rest.get.call_args[0][0]
        assert "user=alice" in call_path

    @pytest.mark.anyio
    async def test_get_jobs_details_error_raises(self, oar_settings):
        from app.clients.rest_client import RestClientError

        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.side_effect = RestClientError("fail")
        client._resources_by_id = {}
        with pytest.raises(OarException):
            await client.get_jobs_details("Running", "10", "0", False)

    @pytest.mark.anyio
    async def test_get_jobs_details_include_nodes_resolves(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "api_timestamp": 0,
                "items": [
                    {
                        "id": 1,
                        "name": "e",
                        "owner": "alice",
                        "state": "Running",
                        "submission_time": 0,
                        "start_time": 100,
                        "stop_time": 0,
                        "command": "/bin/sleep 600",
                        "resources": [{"id": "5"}],
                        "wanted_resources": "",
                        "scheduled_start": 100,
                    }
                ],
            }
        )
        client._resources_by_id = {5: {"network_address": "m3-5.grenoble.iot-lab.info"}}
        result = await client.get_jobs_details("Running", "10", "0", include_nodes=True)
        assert result[0].nb_nodes == 1
        assert "m3-5.grenoble.iot-lab.info" in (result[0].nodes or [])

    @pytest.mark.anyio
    async def test_get_resources_error_raises(self, oar_settings):
        from app.clients.rest_client import RestClientError

        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        # _get_busy_resources uses get_jobs_details which also uses _rest.get
        # Make first call (busy resources) succeed, second fail
        client._rest.get.side_effect = [
            json.dumps({"api_timestamp": 0, "items": []}),  # busy resources
            RestClientError("fail"),  # resources/full.json
        ]
        client._resources_by_id = {}
        with pytest.raises(OarException):
            await client.get_resources("alice", "all", "all", "all")

    @pytest.mark.anyio
    async def test_get_resources_filters_non_production(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        items_payload = json.dumps(
            {
                "api_timestamp": 0,
                "items": [
                    {
                        "id": 1,
                        "network_address": "m3-1.grenoble.iot-lab.info",
                        "site": "grenoble",
                        "archi": "m3:at86rf231",
                        "state": "Alive",
                        "production": "NO",
                        "uid": "1",
                        "mobile": 0,
                        "camera": 0,
                        "power_control": 0,
                        "power_consumption": 0,
                        "radio_sniffing": 0,
                    }
                ],
            }
        )
        client._rest.get.return_value = items_payload
        client._resources_by_id = {}
        result = await client.get_resources("alice", "all", "all", "all")
        assert result == []

    @pytest.mark.anyio
    async def test_get_resources_filters_archi(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        items_payload = json.dumps(
            {
                "api_timestamp": 0,
                "items": [
                    {
                        "id": 1,
                        "network_address": "a8-1.grenoble.iot-lab.info",
                        "site": "grenoble",
                        "archi": "a8:a8",
                        "state": "Alive",
                        "production": "YES",
                        "uid": "1",
                        "mobile": 0,
                        "camera": 0,
                        "power_control": 0,
                        "power_consumption": 0,
                        "radio_sniffing": 0,
                    }
                ],
            }
        )
        client._rest.get.return_value = items_payload
        client._resources_by_id = {}
        result = await client.get_resources("alice", "all", "m3", "all")
        assert result == []

    @pytest.mark.anyio
    async def test_get_resources_filters_state(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        items_payload = json.dumps(
            {
                "api_timestamp": 0,
                "items": [
                    {
                        "id": 1,
                        "network_address": "m3-1.grenoble.iot-lab.info",
                        "site": "grenoble",
                        "archi": "m3:at86rf231",
                        "state": "Dead",
                        "production": "YES",
                        "uid": "1",
                        "mobile": 0,
                        "camera": 0,
                        "power_control": 0,
                        "power_consumption": 0,
                        "radio_sniffing": 0,
                    }
                ],
            }
        )
        client._rest.get.return_value = items_payload
        client._resources_by_id = {}
        result = await client.get_resources("alice", "all", "all", "Alive")
        assert result == []

    @staticmethod
    def _listing(*nodes):
        return json.dumps(
            {
                "items": [
                    {"id": i, "network_address": address, "state": state}
                    for i, (address, state) in enumerate(nodes, 1)
                ]
            }
        )

    @pytest.mark.anyio
    async def test_check_job_resources_state_all_alive(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = self._listing(
            ("m3-1.grenoble.iot-lab.info", "Alive")
        )
        # Should NOT raise when no node is Suspected or Dead
        await client.check_job_resources_state("alice", {"m3-1.grenoble.iot-lab.info"})
        # the resources listing only: not the running jobs too
        client._rest.get.assert_called_once()
        assert "resources/full.json" in client._rest.get.call_args.args[0]

    @pytest.mark.anyio
    async def test_check_job_resources_state_listing_reused(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = self._listing(
            ("m3-1.grenoble.iot-lab.info", "Alive")
        )
        for _ in range(3):
            await client.check_job_resources_state(
                "alice", {"m3-1.grenoble.iot-lab.info"}
            )
        client._rest.get.assert_called_once()

    @pytest.mark.anyio
    async def test_check_job_resources_state_concurrent_one_load(self, oar_settings):
        import asyncio

        client = OarClient(oar_settings)
        client._rest = AsyncMock()

        async def slow_get(path):
            await asyncio.sleep(0.01)
            return self._listing(("m3-1.grenoble.iot-lab.info", "Alive"))

        client._rest.get.side_effect = slow_get
        await asyncio.gather(
            *(
                client.check_job_resources_state(
                    "alice", {"m3-1.grenoble.iot-lab.info"}
                )
                for _ in range(10)
            )
        )
        assert client._rest.get.call_count == 1

    @pytest.mark.anyio
    async def test_check_job_resources_state_no_nodes(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        await client.check_job_resources_state("alice", set())
        client._rest.get.assert_not_called()

    @pytest.mark.anyio
    async def test_get_cluster_size_non_int_key_skipped(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {"items": [{"id": 1, "cluster_4": True, "cluster_abc": True}]}
        )
        result = await client.get_cluster_size("alice")
        assert result == [4]

    @pytest.mark.anyio
    async def test_check_job_resources_state_raises_on_dead(self, oar_settings):
        client = OarClient(oar_settings)
        client._rest = AsyncMock()
        client._rest.get.return_value = json.dumps(
            {
                "items": [
                    {"network_address": "m3-1.grenoble.iot-lab.info", "state": "Dead"},
                    {
                        "network_address": "m3-2.grenoble.iot-lab.info",
                        "state": "Suspected",
                    },
                    {"network_address": "m3-3.grenoble.iot-lab.info", "state": "Alive"},
                ]
            }
        )
        with pytest.raises(NodeException, match=r"m3-1.*m3-2"):
            await client.check_job_resources_state(
                "alice",
                {
                    "m3-1.grenoble.iot-lab.info",
                    "m3-2.grenoble.iot-lab.info",
                    "m3-3.grenoble.iot-lab.info",
                },
            )


class TestOarClientDB:
    """Tests for PostgreSQL-backed drawgantt methods."""

    def _make_pg(self):
        pg = AsyncMock()
        pg.fetchval.return_value = 1704067200.0
        return pg

    @pytest.mark.anyio
    async def test_get_jobs_details_db_returns_jobs_no_nodes(self, oar_settings):
        """Row with network_address=None — job is created, no node appended."""
        from datetime import datetime

        client = OarClient(oar_settings)
        client._resources_by_id = {}
        client._pg = self._make_pg()
        client._pg.fetch.return_value = [
            {
                "job_id": 42,
                "job_name": "myexp",
                "state": "Terminated",
                "job_user": "alice",
                "submission_time": 1000,
                "start_time": 2000,
                "stop_time": 3000,
                "command": "/bin/sleep 3600",
                "network_address": None,
            }
        ]
        result = await client.get_jobs_details_db(
            datetime.fromtimestamp(0), datetime.fromtimestamp(3600)
        )
        assert len(result) == 1
        assert result[0].id == 42
        assert result[0].nb_nodes == 0

    @pytest.mark.anyio
    async def test_get_jobs_details_db_collects_nodes(self, oar_settings):
        """One row per (job, resource): nodes are gathered on the job."""
        from datetime import datetime

        client = OarClient(oar_settings)
        client._resources_by_id = {}
        client._pg = self._make_pg()
        base = {
            "job_id": 42,
            "job_name": "myexp",
            "state": "Running",
            "job_user": "alice",
            "submission_time": 1000,
            "start_time": 2000,
            "stop_time": 0,
            "command": "/bin/sleep 3600",
        }
        client._pg.fetch.return_value = [
            {**base, "network_address": "m3-1.grenoble.iot-lab.info"},
            {**base, "network_address": "m3-2.grenoble.iot-lab.info"},
            {**base, "network_address": "m3-1.grenoble.iot-lab.info"},
        ]
        result = await client.get_jobs_details_db(
            datetime.fromtimestamp(0), datetime.fromtimestamp(3600)
        )
        assert len(result) == 1
        assert result[0].nodes == {
            "m3-1.grenoble.iot-lab.info",
            "m3-2.grenoble.iot-lab.info",
        }
        assert result[0].nb_nodes == 2

    @pytest.mark.anyio
    async def test_get_jobs_details_db_multiple_jobs(self, oar_settings):
        """Two distinct job IDs → two separate JobDetails returned."""
        from datetime import datetime

        client = OarClient(oar_settings)
        client._resources_by_id = {}
        client._pg = self._make_pg()
        client._pg.fetch.return_value = [
            {
                "job_id": 1,
                "job_name": "e1",
                "state": "Terminated",
                "job_user": "alice",
                "submission_time": 0,
                "start_time": 100,
                "stop_time": 200,
                "command": "/bin/sleep 600",
                "network_address": None,
            },
            {
                "job_id": 2,
                "job_name": "e2",
                "state": "Running",
                "job_user": "bob",
                "submission_time": 0,
                "start_time": 0,
                "stop_time": 0,
                "command": "/bin/sleep 600",
                "network_address": None,
            },
        ]
        result = await client.get_jobs_details_db(
            datetime.fromtimestamp(0), datetime.fromtimestamp(3600)
        )
        assert len(result) == 2

    @pytest.mark.anyio
    async def test_get_jobs_details_db_waiting_zero_duration(self, oar_settings):
        from datetime import datetime

        client = OarClient(oar_settings)
        client._resources_by_id = {}
        client._pg = self._make_pg()
        client._pg.fetch.return_value = [
            {
                "job_id": 1,
                "job_name": "w",
                "state": "Waiting",
                "job_user": "alice",
                "submission_time": 0,
                "start_time": 0,
                "stop_time": 0,
                "command": "/bin/sleep 600",
                "network_address": None,
            }
        ]
        result = await client.get_jobs_details_db(
            datetime.fromtimestamp(0), datetime.fromtimestamp(3600)
        )
        assert result[0].effective_duration == 0

    @pytest.mark.anyio
    async def test_get_jobs_details_db_terminated_duration(self, oar_settings):
        """Line 461: stop_time != 0 → eff = (stop - start) // 60."""
        from datetime import datetime

        client = OarClient(oar_settings)
        client._resources_by_id = {}
        client._pg = self._make_pg()
        client._pg.fetch.return_value = [
            {
                "job_id": 1,
                "job_name": "e",
                "state": "Terminated",
                "job_user": "alice",
                "submission_time": 0,
                "start_time": 1000,
                "stop_time": 4600,
                "command": "/bin/sleep 3600",
                "network_address": None,
            }
        ]
        result = await client.get_jobs_details_db(
            datetime.fromtimestamp(0), datetime.fromtimestamp(7200)
        )
        assert result[0].effective_duration == (4600 - 1000) // 60
        assert result[0].submitted_duration == 3600 // 60

    @pytest.mark.anyio
    async def test_get_jobs_details_db_running_duration(self, oar_settings):
        """Line 463: stop_time == 0 and Running → eff = (api_time - start) // 60."""
        from datetime import datetime

        client = OarClient(oar_settings)
        client._resources_by_id = {}
        pg = self._make_pg()
        pg.fetchval.return_value = 3000.0  # api_time = 3000
        client._pg = pg
        client._pg.fetch.return_value = [
            {
                "job_id": 1,
                "job_name": "e",
                "state": "Running",
                "job_user": "alice",
                "submission_time": 0,
                "start_time": 1000,
                "stop_time": 0,
                "command": "/bin/sleep 0invalid",  # triggers ValueError → sub_dur=0
                "network_address": None,
            }
        ]
        result = await client.get_jobs_details_db(
            datetime.fromtimestamp(0), datetime.fromtimestamp(7200)
        )
        assert result[0].effective_duration == (3000 - 1000) // 60
        assert result[0].submitted_duration == 0

    @pytest.mark.anyio
    async def test_get_jobs_details_db_error_raises(self, oar_settings):
        from datetime import datetime

        client = OarClient(oar_settings)
        client._resources_by_id = {}
        client._pg = self._make_pg()
        client._pg.fetch.side_effect = RuntimeError("db error")
        with pytest.raises(OarException):
            await client.get_jobs_details_db(
                datetime.fromtimestamp(0), datetime.fromtimestamp(3600)
            )

    @pytest.mark.anyio
    async def test_get_resources_states_db_returns_states(self, oar_settings):
        from datetime import datetime

        client = OarClient(oar_settings)
        client._resources_by_id = {5: {"network_address": "m3-5.grenoble.iot-lab.info"}}
        client._pg = self._make_pg()
        client._pg.fetch.return_value = [
            {
                "resource_id": 5,
                "value": "Dead",
                "date_start": 1000,
                "date_stop": 2000,
            }
        ]
        result = await client.get_resources_states_db(
            datetime.fromtimestamp(0), datetime.fromtimestamp(3600)
        )
        assert len(result) == 1
        assert result[0].network_address == "m3-5.grenoble.iot-lab.info"

    @pytest.mark.anyio
    async def test_get_resources_states_db_skips_unknown_resource(self, oar_settings):
        from datetime import datetime

        client = OarClient(oar_settings)
        client._resources_by_id = {}  # empty — resource ID won't be found
        client._pg = self._make_pg()
        client._pg.fetch.return_value = [
            {"resource_id": 999, "value": "Dead", "date_start": 0, "date_stop": 0}
        ]
        result = await client.get_resources_states_db(
            datetime.fromtimestamp(0), datetime.fromtimestamp(3600)
        )
        assert result == []

    @pytest.mark.anyio
    async def test_get_resources_states_db_error_raises(self, oar_settings):
        from datetime import datetime

        client = OarClient(oar_settings)
        client._resources_by_id = {}
        client._pg = self._make_pg()
        client._pg.fetch.side_effect = RuntimeError("db error")
        with pytest.raises(OarException):
            await client.get_resources_states_db(
                datetime.fromtimestamp(0), datetime.fromtimestamp(3600)
            )
