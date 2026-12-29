# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for ExperimentService and its pure helpers."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx

from app.schemas.experiment import (
    AliasNodesExperiment,
    FirmwareAssociation,
    PhysicalNodesExperiment,
    ProfileAssociation,
    ScriptAssociation,
    ScriptConfigAssociation,
    SiteAssociations,
)
from app.schemas.node import AliasNodes, AliasProperties
from app.services.experiment_service import (
    _check_lock,
    _create_experiment_sites,
    _create_lock,
    _delete_lock,
    _delete_wstoken,
    _get_exp_archive,
    _mime_type,
    _read_deployment,
    _read_experiment,
    _read_wstoken,
    _write_deployment,
    _write_experiment,
    _write_wstoken,
)

# ─── filesystem helper tests ──────────────────────────────────────────────────


class TestLockHelpers:
    def test_create_and_delete_lock(self, tmp_path):
        _create_lock(tmp_path)
        assert (tmp_path / ".lock").exists()
        _delete_lock(tmp_path)
        assert not (tmp_path / ".lock").exists()

    def test_check_lock_no_lock(self, tmp_path):
        _check_lock(tmp_path, timeout=0.1)  # should not raise

    def test_check_lock_raises_when_locked(self, tmp_path):
        _create_lock(tmp_path)
        with pytest.raises(OSError, match="Lock file"):
            _check_lock(tmp_path, timeout=0.01)
        _delete_lock(tmp_path)


class TestReadWriteExperiment:
    def test_round_trip_physical(self, tmp_path):
        exp = PhysicalNodesExperiment(
            name="test", duration=60, nodes=["m3-1.grenoble.iot-lab.info"]
        )
        _write_experiment(tmp_path, 42, exp)
        loaded = _read_experiment(tmp_path, 42)
        assert isinstance(loaded, PhysicalNodesExperiment)
        assert loaded.name == "test"

    def test_round_trip_alias(self, tmp_path):
        exp = AliasNodesExperiment(
            name="alias",
            duration=60,
            nodes=[
                AliasNodes(
                    alias="1",
                    nbnodes=1,
                    properties=AliasProperties(
                        archi="m3:at86rf231", site="grenoble", mobile=True
                    ),
                )
            ],
        )
        _write_experiment(tmp_path, 7, exp)
        loaded = _read_experiment(tmp_path, 7)
        assert isinstance(loaded, AliasNodesExperiment)

    def test_read_missing_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            _read_experiment(tmp_path, 999)


class TestReadWriteWstoken:
    def test_round_trip(self, tmp_path):
        _write_wstoken(tmp_path)
        token = _read_wstoken(tmp_path)
        assert token.token is not None
        assert len(token.token) == 36  # UUID format

    def test_delete(self, tmp_path):
        _write_wstoken(tmp_path)
        _delete_wstoken(tmp_path)
        assert not (tmp_path / "wstoken.json").exists()

    def test_delete_missing_is_noop(self, tmp_path):
        _delete_wstoken(tmp_path)  # should not raise

    def test_read_missing_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            _read_wstoken(tmp_path)


class TestReadWriteDeployment:
    def test_round_trip(self, tmp_path):
        data = {"site1": {"m3-1.g.i": "OK", "m3-2.g.i": "OK"}}
        _write_deployment(tmp_path, 1, data)
        loaded = _read_deployment(tmp_path, 1)
        assert "site1" in loaded
        assert "m3-1.g.i" in loaded["site1"]

    def test_read_missing_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            _read_deployment(tmp_path, 99)


class TestGetExpArchive:
    def test_creates_archive(self, tmp_path):
        (tmp_path / "42.json").write_text('{"name":"test"}')
        archive = _get_exp_archive(tmp_path, 42)
        assert archive.suffix == ".gz"
        assert archive.exists()

    def test_returns_existing_archive(self, tmp_path):
        existing = tmp_path / "42.tar.gz"
        existing.write_bytes(b"fake")
        result = _get_exp_archive(tmp_path, 42)
        assert result == existing

    def test_wstoken_excluded_from_archive(self, tmp_path):
        import tarfile

        (tmp_path / "42.json").write_text("{}")
        (tmp_path / "wstoken.json").write_text('{"token":"secret"}')
        archive = _get_exp_archive(tmp_path, 42)
        with tarfile.open(archive) as tar:
            names = tar.getnames()
        assert not any("wstoken" in n for n in names)


class TestMimeType:
    def test_json(self):
        assert _mime_type("file.json") == "application/json"

    def test_binary(self):
        assert _mime_type("fw.elf") == "application/octet-stream"


class TestDispatchHelpers:
    """Direct tests of the _dispatch_* pure async functions."""

    @pytest.mark.anyio
    async def test_dispatch_multipart_merges_results(self):
        from app.services.experiment_service import _dispatch_multipart

        with respx.mock:
            respx.post("http://grenoble/experiments/1").mock(
                return_value=httpx.Response(200, text='{"grenoble":{"m3-1":"OK"}}')
            )
            result = await _dispatch_multipart(
                {"grenoble": "http://grenoble"},
                "experiments/1",
                {"grenoble": [("file.json", b"{}", "application/json")]},
            )
        assert result["grenoble"]["m3-1"] == "OK"

    @pytest.mark.anyio
    async def test_dispatch_multipart_skips_unknown_site(self):
        from app.services.experiment_service import _dispatch_multipart

        result = await _dispatch_multipart(
            {},
            "experiments/1",
            {"unknown": [("f", b"", "application/octet-stream")]},
        )
        assert result == {}

    @pytest.mark.anyio
    async def test_dispatch_post_merges_results(self):
        from app.services.experiment_service import _dispatch_post

        with respx.mock:
            respx.post("http://grenoble/nodes").mock(
                return_value=httpx.Response(200, text='{"grenoble":{"m3-1":"OK"}}')
            )
            result = await _dispatch_post(
                {"grenoble": "http://grenoble"},
                "nodes",
                {"grenoble": '{"nodes":[]}'},
            )
        assert result["grenoble"]["m3-1"] == "OK"

    @pytest.mark.anyio
    async def test_dispatch_post_skips_unknown_site(self):
        from app.services.experiment_service import _dispatch_post

        result = await _dispatch_post({}, "nodes", {"unknown": "{}"})
        assert result == {}

    @pytest.mark.anyio
    async def test_dispatch_put_merges_results(self):
        from app.services.experiment_service import _dispatch_put

        with respx.mock:
            respx.put("http://grenoble/nodes").mock(
                return_value=httpx.Response(200, text='{"grenoble":{"m3-1":"OK"}}')
            )
            result = await _dispatch_put(
                {"grenoble": "http://grenoble"}, "nodes", {"grenoble"}
            )
        assert result["grenoble"]["m3-1"] == "OK"

    @pytest.mark.anyio
    async def test_dispatch_put_skips_unknown_site(self):
        from app.services.experiment_service import _dispatch_put

        result = await _dispatch_put({}, "nodes", {"unknown"})
        assert result == {}

    @pytest.mark.anyio
    async def test_dispatch_delete_merges_results(self):
        from app.services.experiment_service import _dispatch_delete

        with respx.mock:
            respx.delete("http://grenoble/experiments/1").mock(
                return_value=httpx.Response(200, text='{"grenoble":{"status":"OK"}}')
            )
            result = await _dispatch_delete(
                {"grenoble": "http://grenoble"}, "experiments/1", {"grenoble"}
            )
        assert result["grenoble"]["status"] == "OK"

    @pytest.mark.anyio
    async def test_dispatch_delete_skips_unknown_site(self):
        from app.services.experiment_service import _dispatch_delete

        result = await _dispatch_delete({}, "experiments/1", {"unknown"})
        assert result == {}

    @pytest.mark.anyio
    async def test_dispatch_get_merges_results(self):
        from app.services.experiment_service import _dispatch_get

        with respx.mock:
            respx.get("http://grenoble/experiments/1/script?status").mock(
                return_value=httpx.Response(
                    200, text='{"grenoble":{"status":"running"}}'
                )
            )
            result = await _dispatch_get(
                {"grenoble": "http://grenoble"},
                "experiments/1/script?status",
                {"grenoble"},
            )
        assert result["grenoble"]["status"] == "running"

    @pytest.mark.anyio
    async def test_dispatch_get_skips_unknown_site(self):
        from app.services.experiment_service import _dispatch_get

        result = await _dispatch_get({}, "path", {"unknown"})
        assert result == {}


class TestCreateExperimentSites:
    def _nodes_by_na(self):
        return {
            "m3-1.grenoble.iot-lab.info": {"site": "grenoble"},
            "m3-2.grenoble.iot-lab.info": {"site": "grenoble"},
            "a8-1.paris.iot-lab.info": {"site": "paris"},
        }

    def test_groups_by_site(self):
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info", "a8-1.paris.iot-lab.info"],
        )
        sites = _create_experiment_sites(exp, "alice", self._nodes_by_na())
        assert "grenoble" in sites
        assert "paris" in sites

    def test_firmware_associations_split_by_site(self):
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info", "a8-1.paris.iot-lab.info"],
            firmwareassociations=[
                FirmwareAssociation(
                    firmwarename="fw.elf",
                    nodes=["m3-1.grenoble.iot-lab.info", "a8-1.paris.iot-lab.info"],
                )
            ],
        )
        sites = _create_experiment_sites(exp, "alice", self._nodes_by_na())
        grenoble_fw = sites["grenoble"].firmwareassociations
        assert any(fa.firmwarename == "fw.elf" for fa in grenoble_fw)

    def test_profile_associations_split_by_site(self):
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
            profileassociations=[
                ProfileAssociation(
                    profilename="p1",
                    nodes=["m3-1.grenoble.iot-lab.info"],
                )
            ],
        )
        sites = _create_experiment_sites(exp, "alice", self._nodes_by_na())
        pa = sites["grenoble"].profileassociations
        assert any(p.profilename == "p1" for p in pa)

    def test_script_associations_split_by_site(self):
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
            siteassociations=SiteAssociations(
                script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])]
            ),
        )
        sites = _create_experiment_sites(exp, "alice", self._nodes_by_na())
        sa = sites["grenoble"].siteassociations
        assert sa is not None
        assert any(s.scriptname == "run.sh" for s in (sa.script or []))

    def test_script_config_associations_split_by_site(self):
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
            siteassociations=SiteAssociations(
                script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])],
                scriptconfig=[
                    ScriptConfigAssociation(
                        scriptconfigname="cfg.json", sites=["grenoble"]
                    )
                ],
            ),
        )
        sites = _create_experiment_sites(exp, "alice", self._nodes_by_na())
        sa = sites["grenoble"].siteassociations
        assert sa is not None
        assert any(s.scriptconfigname == "cfg.json" for s in (sa.scriptconfig or []))

    def test_node_not_in_map_skipped(self):
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=["m3-99.unknown.iot-lab.info"],
        )
        sites = _create_experiment_sites(exp, "alice", self._nodes_by_na())
        assert sites == {}

    @pytest.mark.parametrize(
        ("image", "sent"),
        [
            ("docker.io/a/b:1", "docker.io/a/b:1"),
            ("oci:docker.io/a/b:1", "docker.io/a/b:1"),
            ("oci:alice/img", "alice/img"),
            ("oci:oci", "oci:oci"),
            ("oci:default", "oci:default"),
            ("oci:yocto:5000/a", "oci:yocto:5000/a"),
            ("oci:oci:5000/a", "oci:oci:5000/a"),
            ("oci", "oci"),
            ("yocto:dunfell", "yocto:dunfell"),
            ("default", "default"),
        ],
    )
    def test_image_sent_to_the_site(self, image, sent):
        """Images of the users as bare references (site managers before
        the image choice), oci:<reference> when ambiguous"""
        from app.schemas.experiment import Associations, ImageAssociation

        node = "a8-1.paris.iot-lab.info"
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=[node],
            associations=Associations(
                image=[ImageAssociation(imagename=image, nodes=[node])]
            ),
        )
        sites = _create_experiment_sites(exp, "alice", self._nodes_by_na())
        data = json.loads(sites["paris"].model_dump_json())
        assert data["imageassociations"] == [{"imagename": sent, "nodes": [node]}]

    def test_profile_with_inline_profile_data(self):
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
            profileassociations=[
                ProfileAssociation(
                    profilename="p1",
                    nodes=["m3-1.grenoble.iot-lab.info"],
                )
            ],
            profiles={"p1": {"profilename": "p1", "nodearch": "m3"}},
        )
        sites = _create_experiment_sites(exp, "alice", self._nodes_by_na())
        assert "p1" in sites["grenoble"].profiles


# ─── ExperimentService method tests ──────────────────────────────────────────


@pytest.fixture
def oar():
    return AsyncMock()


@pytest.fixture
def svc_settings(tmp_path):
    s = MagicMock()
    s.experiments_home_path = str(tmp_path)
    s.firmware_max_size_mb = 16
    s.site_manager_map = {"grenoble": "http://grenoble.iot-lab.info"}
    s.experiments_profiles_path = "profiles"
    s.streaming_destinations_file = ".streaming-destinations.json"
    s.streaming_max_nodes = 2
    s.max_images_per_site = 1
    return s


@pytest.fixture
def svc(oar, svc_settings):
    from app.services.experiment_service import ExperimentService

    return ExperimentService(oar, svc_settings)


def _make_job(user="alice", state="Running", nodes=None, exp_id=42):
    from app.schemas.oar import JobDetails

    job = JobDetails()
    job.user = user
    job.state = state
    job.nodes = set(nodes or ["m3-1.grenoble.iot-lab.info"])
    job.id = exp_id
    return job


def _write_exp_file(settings, user, exp_id, exp):
    base = Path(settings.experiments_home_path) / user / str(exp_id)
    base.mkdir(parents=True, exist_ok=True)
    _write_experiment(base, exp_id, exp)
    return base


class TestGetExperiment:
    async def test_returns_merged_data(self, svc, oar, svc_settings):
        job = _make_job()
        oar.get_job_details.return_value = job
        exp = PhysicalNodesExperiment(
            name="myexp", duration=60, nodes=["m3-1.grenoble.iot-lab.info"]
        )
        _write_exp_file(svc_settings, "alice", 42, exp)
        result = await svc.get_experiment(42, "alice", admin=False)
        assert result["name"] == "myexp"
        # the polled route: the shared details of the active jobs
        oar.get_job_details.assert_awaited_once_with(42, "alice", recent=True)

    async def test_non_owner_raises_permission_error(self, svc, oar):
        oar.get_job_details.return_value = _make_job(user="bob")
        with pytest.raises(PermissionError, match="not authorized"):
            await svc.get_experiment(42, "alice", admin=False)

    async def test_admin_can_access_any(self, svc, oar, svc_settings):
        job = _make_job(user="bob")
        oar.get_job_details.return_value = job
        exp = PhysicalNodesExperiment(name="x", duration=60)
        _write_exp_file(svc_settings, "bob", 42, exp)
        result = await svc.get_experiment(42, "alice", admin=True)
        assert "name" in result


class TestGetExperimentWstoken:
    async def test_returns_token(self, svc, oar, svc_settings):
        oar.get_job_details.return_value = _make_job()
        exp_dir = Path(svc_settings.experiments_home_path) / "alice" / "42"
        exp_dir.mkdir(parents=True, exist_ok=True)
        _write_wstoken(exp_dir)
        result = await svc.get_experiment_wstoken(42, "alice", admin=False)
        assert result.token is not None

    async def test_non_running_raises(self, svc, oar):
        oar.get_job_details.return_value = _make_job(state="Terminated")
        with pytest.raises(ValueError, match="not allowed"):
            await svc.get_experiment_wstoken(42, "alice", admin=False)

    async def test_non_owner_raises(self, svc, oar):
        oar.get_job_details.return_value = _make_job(user="bob")
        with pytest.raises(PermissionError):
            await svc.get_experiment_wstoken(42, "alice", admin=False)


class TestStopExperiment:
    async def test_running_experiment_stopped(self, svc, oar):
        oar.get_job_details.return_value = _make_job()
        oar.stop_job.return_value = {"id": 42}
        result = await svc.stop_experiment(42, "alice", admin=False)
        assert result["id"] == 42
        oar.get_job_details.assert_awaited_once_with(42, "alice", recent=True)

    async def test_non_owner_raises_permission_error(self, svc, oar):
        oar.get_job_details.return_value = _make_job(user="bob")
        with pytest.raises(PermissionError, match="not authorized"):
            await svc.stop_experiment(42, "alice", admin=False)

    async def test_terminated_state_raises(self, svc, oar):
        oar.get_job_details.return_value = _make_job(state="Terminated")
        with pytest.raises(ValueError, match="not allowed"):
            await svc.stop_experiment(42, "alice", admin=False)

    async def test_waiting_state_allowed(self, svc, oar):
        oar.get_job_details.return_value = _make_job(state="Waiting")
        oar.stop_job.return_value = {"id": 42}
        result = await svc.stop_experiment(42, "alice", admin=False)
        assert result["id"] == 42

    async def test_admin_can_stop_any(self, svc, oar):
        oar.get_job_details.return_value = _make_job(user="bob")
        oar.stop_job.return_value = {"id": 42}
        result = await svc.stop_experiment(42, "admin", admin=True)
        assert result["id"] == 42


class TestGetExperimentDeployment:
    async def test_returns_deployment_log(self, svc, oar, svc_settings):
        oar.get_job_details.return_value = _make_job(state="Terminated")
        exp_dir = Path(svc_settings.experiments_home_path) / "alice" / "42"
        exp_dir.mkdir(parents=True, exist_ok=True)
        _write_deployment(
            exp_dir, 42, {"grenoble": {"m3-1.grenoble.iot-lab.info": "OK"}}
        )
        result = await svc.get_experiment_deployment(42, "alice", admin=False)
        assert "grenoble" in result

    async def test_missing_log_falls_back_to_nodes(self, svc, oar):
        oar.get_job_details.return_value = _make_job(
            state="Running", nodes=["m3-1.grenoble.iot-lab.info"]
        )
        result = await svc.get_experiment_deployment(42, "alice", admin=False)
        assert "1" in result

    async def test_non_owner_raises_permission_error(self, svc, oar):
        oar.get_job_details.return_value = _make_job(user="bob", state="Terminated")
        with pytest.raises(PermissionError):
            await svc.get_experiment_deployment(42, "alice", admin=False)

    async def test_invalid_state_raises(self, svc, oar):
        oar.get_job_details.return_value = _make_job(state="Waiting")
        with pytest.raises(ValueError, match="not allowed"):
            await svc.get_experiment_deployment(42, "alice", admin=False)


class TestGetExperimentNodes:
    async def test_returns_node_properties(self, svc, oar):
        oar.get_job_details.return_value = _make_job(
            nodes=["m3-1.grenoble.iot-lab.info"]
        )
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {
                "network_address": "m3-1.grenoble.iot-lab.info",
                "site": "grenoble",
            }
        }
        result = await svc.get_experiment_nodes(42, "alice", admin=False)
        assert result[0]["network_address"] == "m3-1.grenoble.iot-lab.info"

    async def test_non_owner_raises_permission_error(self, svc, oar):
        oar.get_job_details.return_value = _make_job(user="bob")
        with pytest.raises(PermissionError):
            await svc.get_experiment_nodes(42, "alice", admin=False)

    async def test_node_not_in_map_skipped(self, svc, oar):
        oar.get_job_details.return_value = _make_job(
            nodes=["m3-99.unknown.iot-lab.info"]
        )
        oar.get_nodes_properties_by_na.return_value = {}
        result = await svc.get_experiment_nodes(42, "alice", admin=False)
        assert result == []


class TestGetExperimentArchive:
    async def test_returns_archive_path(self, svc, oar, svc_settings):
        oar.get_job_details.return_value = _make_job()
        exp_dir = Path(svc_settings.experiments_home_path) / "alice" / "42"
        exp_dir.mkdir(parents=True, exist_ok=True)
        (exp_dir / "42.json").write_text("{}")
        result = await svc.get_experiment_archive(42, "alice")
        assert result.exists()

    async def test_non_owner_raises_permission_error(self, svc, oar):
        oar.get_job_details.return_value = _make_job(user="bob")
        with pytest.raises(PermissionError):
            await svc.get_experiment_archive(42, "alice")


class TestSubmitExperiment:
    async def test_physical_experiment_submitted(self, svc, oar, svc_settings):
        oar.check_job_resources_state.return_value = None
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {"site": "grenoble", "archi": "m3:at86rf231"}
        }
        oar.submit_job.return_value = {"id": 99}
        exp = PhysicalNodesExperiment(
            name="myexp",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
        )
        result = await svc.submit_experiment(
            exp.model_dump_json().encode(), {}, {}, "alice"
        )
        assert result == {"id": 99}

    @staticmethod
    def _streaming_profile(name: str, destinations: list[str] | None = None):
        from app.schemas.profile import M3Profile, ProfileEvents, ProfileStreaming

        return M3Profile(
            profilename=name,
            outputs=["streaming"],
            streaming=ProfileStreaming(period=10, destinations=destinations),
            events=ProfileEvents(gpios=["gpio1"]),
        )

    async def test_streaming_nodes_limit(self, svc, oar, svc_settings):
        from app.schemas.experiment import ProfileAssociation

        nodes = [f"m3-{i}.grenoble.iot-lab.info" for i in (1, 2, 3)]
        oar.check_job_resources_state.return_value = None
        oar.get_nodes_properties_by_na.return_value = {
            n: {"site": "grenoble", "archi": "m3:at86rf231"} for n in nodes
        }
        oar.submit_job.return_value = {"id": 99}
        svc._profiles.save_profile(self._streaming_profile("stream"), "alice")

        def exp(streaming_nodes):
            return PhysicalNodesExperiment(
                name="myexp",
                duration=60,
                nodes=nodes,
                profileassociations=[
                    ProfileAssociation(profilename="stream", nodes=streaming_nodes)
                ],
            )

        # at most 2 streaming nodes (svc_settings)
        with pytest.raises(ValueError, match="3 nodes stream their measures"):
            await svc.submit_experiment(
                exp(nodes).model_dump_json().encode(), {}, {}, "alice"
            )
        oar.submit_job.assert_not_called()
        result = await svc.submit_experiment(
            exp(nodes[:2]).model_dump_json().encode(), {}, {}, "alice"
        )
        assert result == {"id": 99}

    async def test_streaming_nodes_limit_alias(self, svc, oar, svc_settings):
        from app.schemas.experiment import (
            AliasNodesExperiment,
            ProfileAssociation,
        )
        from app.schemas.node import AliasNodes, AliasProperties

        oar.get_nodes_properties_by_na.return_value = {}
        exp = AliasNodesExperiment(
            name="myexp",
            duration=60,
            nodes=[
                AliasNodes(
                    alias="1",
                    nbnodes=3,
                    properties=AliasProperties(archi="m3:at86rf231", site="grenoble"),
                )
            ],
            profileassociations=[ProfileAssociation(profilename="stream", nodes=["1"])],
            profiles={"stream": self._streaming_profile("stream")},
        )
        with pytest.raises(ValueError, match="3 nodes stream their measures"):
            await svc.submit_experiment(exp.model_dump_json().encode(), {}, {}, "alice")
        oar.submit_job.assert_not_called()

    async def test_streaming_destination_unknown(self, svc, oar, svc_settings):
        from app.schemas.experiment import ProfileAssociation

        node = "m3-1.grenoble.iot-lab.info"
        oar.get_nodes_properties_by_na.return_value = {
            node: {"site": "grenoble", "archi": "m3:at86rf231"}
        }
        # an inline profile names a destination the user doesn't have
        exp = PhysicalNodesExperiment(
            name="myexp",
            duration=60,
            nodes=[node],
            profileassociations=[ProfileAssociation(profilename="s", nodes=[node])],
            profiles={"s": self._streaming_profile("s", ["iotlab", "mylab"])},
        )
        with pytest.raises(ValueError, match="destination mylab doesn't exist"):
            await svc.submit_experiment(exp.model_dump_json().encode(), {}, {}, "alice")
        oar.submit_job.assert_not_called()

    async def test_unknown_node_rejected(self, svc, oar, svc_settings):
        oar.get_nodes_properties_by_na.return_value = {}
        exp = PhysicalNodesExperiment(
            name="myexp", duration=60, nodes=["m3-1.grenoble.iot-lab.info"]
        )
        with pytest.raises(ValueError, match="Invalid experiment nodes part"):
            await svc.submit_experiment(exp.model_dump_json().encode(), {}, {}, "alice")
        oar.submit_job.assert_not_called()

    async def test_firmware_association_without_file_rejected(
        self, svc, oar, svc_settings
    ):
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {"site": "grenoble", "archi": "m3:at86rf231"}
        }
        exp = PhysicalNodesExperiment(
            name="myexp",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
            firmwareassociations=[
                FirmwareAssociation(
                    firmwarename="fw.elf", nodes=["m3-1.grenoble.iot-lab.info"]
                )
            ],
        )
        with pytest.raises(ValueError, match="You must attach firmware"):
            await svc.submit_experiment(exp.model_dump_json().encode(), {}, {}, "alice")
        oar.submit_job.assert_not_called()

    async def test_library_firmware_saved_with_experiment(self, svc, oar, svc_settings):
        """An association naming a firmware of the user's library (not
        uploaded) is renamed to <md5>_<file> and saved in the experiment
        directory so that the start request can ship it to the sites."""
        import hashlib

        from app.schemas.firmware import Firmware

        content = b"\x7fELF" + b"\x01" * 40
        svc._firmwares.save_user_firmware(
            "alice",
            Firmware(name="tuto", filename="tutorial", archi="m3"),
            content,
        )
        oar.check_job_resources_state.return_value = None
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {"site": "grenoble", "archi": "m3:at86rf231"}
        }
        oar.submit_job.return_value = {"id": 77}
        exp = PhysicalNodesExperiment(
            name="myexp",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
            firmwareassociations=[
                FirmwareAssociation(
                    firmwarename="tuto", nodes=["m3-1.grenoble.iot-lab.info"]
                )
            ],
        )
        result = await svc.submit_experiment(
            exp.model_dump_json().encode(), {}, {}, "alice"
        )
        assert result == {"id": 77}
        md5_name = f"{hashlib.md5(content).hexdigest()}_tutorial"
        exp_dir = Path(svc_settings.experiments_home_path) / "alice" / "77"
        assert (exp_dir / md5_name).read_bytes() == content
        saved = json.loads((exp_dir / "77.json").read_text())
        assert saved["firmwareassociations"][0]["firmwarename"] == md5_name
        submitted = oar.submit_job.call_args[0][0]
        assert submitted.firmwareassociations[0].firmwarename == md5_name

    async def test_alias_experiment_submitted(self, svc, oar, svc_settings):
        oar.get_nodes_properties_by_na.return_value = {}
        oar.submit_job.return_value = {"id": 55}
        exp = AliasNodesExperiment(
            name="alias",
            duration=60,
            nodes=[
                AliasNodes(
                    alias="1",
                    nbnodes=1,
                    properties=AliasProperties(
                        archi="m3:at86rf231", site="grenoble", mobile=True
                    ),
                )
            ],
        )
        result = await svc.submit_experiment(
            exp.model_dump_json().encode(), {}, {}, "alice"
        )
        assert result == {"id": 55}

    async def test_invalid_json_raises(self, svc, oar):
        with pytest.raises(Exception):
            await svc.submit_experiment(b"not-json", {}, {}, "alice")

    async def test_files_written_to_exp_dir(self, svc, oar, svc_settings):
        oar.check_job_resources_state.return_value = None
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {"site": "grenoble", "archi": "m3:at86rf231"}
        }
        oar.submit_job.return_value = {"id": 77}
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
            firmwareassociations=[
                FirmwareAssociation(
                    firmwarename="fw.elf", nodes=["m3-1.grenoble.iot-lab.info"]
                )
            ],
        )
        fw_content = b"\x7fELF" + b"\x00" * 64
        await svc.submit_experiment(
            exp.model_dump_json().encode(),
            {"fw.elf": fw_content},
            {"run.sh": b"#!/bin/sh\n"},
            "alice",
        )
        exp_dir = Path(svc_settings.experiments_home_path) / "alice" / "77"
        # The firmware is stored under its md5-prefixed name.
        import hashlib

        md5 = hashlib.md5(fw_content).hexdigest()
        assert (exp_dir / f"{md5}_fw.elf").exists()
        assert (exp_dir / "run.sh").exists()
        # The stored experiment references the prefixed firmware name too.
        stored = _read_experiment(exp_dir, 77)
        assert stored.firmwareassociations[0].firmwarename == f"{md5}_fw.elf"


class TestStartExperiment:
    async def test_physical_experiment_dispatched(self, svc, oar, svc_settings):
        job = _make_job(nodes=["m3-1.grenoble.iot-lab.info"])
        oar.get_job_details.return_value = job
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {"site": "grenoble", "archi": "m3:at86rf231"}
        }
        exp = PhysicalNodesExperiment(
            name="t", duration=60, nodes=["m3-1.grenoble.iot-lab.info"]
        )
        _write_exp_file(svc_settings, "alice", 42, exp)

        with patch(
            "app.services.experiment_service._dispatch_multipart",
            new_callable=AsyncMock,
        ) as mock_dispatch:
            mock_dispatch.return_value = {
                "grenoble": {"m3-1.grenoble.iot-lab.info": "OK"}
            }
            await svc.start_experiment(42)

        mock_dispatch.assert_awaited_once()

    async def test_alias_experiment_converted_to_physical(self, svc, oar, svc_settings):
        job = _make_job(nodes=["m3-1.grenoble.iot-lab.info"])
        oar.get_job_details.return_value = job
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {
                "site": "grenoble",
                "archi": "m3:at86rf231",
                "network_address": "m3-1.grenoble.iot-lab.info",
                "mobile": "0",
            }
        }
        exp = AliasNodesExperiment(
            name="alias",
            duration=60,
            nodes=[
                AliasNodes(
                    alias="1",
                    nbnodes=1,
                    properties=AliasProperties(
                        archi="m3:at86rf231", site="grenoble", mobile=True
                    ),
                )
            ],
        )
        exp_dir = _write_exp_file(svc_settings, "alice", 42, exp)

        with patch(
            "app.services.experiment_service._dispatch_multipart",
            new_callable=AsyncMock,
        ) as mock_dispatch:
            mock_dispatch.return_value = {
                "grenoble": {"m3-1.grenoble.iot-lab.info": "OK"}
            }
            await svc.start_experiment(42)

        # The stored file should now be a PhysicalNodesExperiment
        reloaded = _read_experiment(exp_dir, 42)
        assert isinstance(reloaded, PhysicalNodesExperiment)


class TestStartExperimentWithFiles:
    async def test_firmware_and_script_included_in_dispatch(
        self, svc, oar, svc_settings
    ):
        """Lines 380-394: firmware/script files present on disk are packaged."""
        job = _make_job(nodes=["m3-1.grenoble.iot-lab.info"])
        oar.get_job_details.return_value = job
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {"site": "grenoble", "archi": "m3:at86rf231"}
        }
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
            firmwareassociations=[
                FirmwareAssociation(
                    firmwarename="fw.elf",
                    nodes=["m3-1.grenoble.iot-lab.info"],
                )
            ],
            siteassociations=SiteAssociations(
                script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])],
                scriptconfig=[
                    ScriptConfigAssociation(
                        scriptconfigname="cfg.json", sites=["grenoble"]
                    )
                ],
            ),
        )
        exp_dir = _write_exp_file(svc_settings, "alice", 42, exp)
        (exp_dir / "fw.elf").write_bytes(b"\x7fELF" + b"\x00" * 64)
        (exp_dir / "run.sh").write_bytes(b"#!/bin/sh\n")
        (exp_dir / "cfg.json").write_bytes(b"{}")

        captured: list = []

        async def fake_dispatch(site_map, path, site_files, params=None):
            captured.append(site_files)
            return {"grenoble": {"m3-1.grenoble.iot-lab.info": "OK"}}

        with patch(
            "app.services.experiment_service._dispatch_multipart",
            side_effect=fake_dispatch,
        ):
            await svc.start_experiment(42)

        files_for_grenoble = {name for name, _, _ in captured[0]["grenoble"]}
        assert "fw.elf" in files_for_grenoble
        assert "run.sh" in files_for_grenoble
        assert "cfg.json" in files_for_grenoble

        # the site description has the experiment token
        site_json = next(
            data
            for name, data, _ in captured[0]["grenoble"]
            if name == "42grenoble.json"
        )
        assert json.loads(site_json)["token"] == _read_wstoken(exp_dir).token


class TestStopExperimentSites:
    async def test_dispatches_delete(self, svc, oar, svc_settings):
        job = _make_job(nodes=["m3-1.grenoble.iot-lab.info"])
        oar.get_job_details.return_value = job
        exp_dir = Path(svc_settings.experiments_home_path) / "alice" / "42"
        exp_dir.mkdir(parents=True, exist_ok=True)
        _write_wstoken(exp_dir)

        with patch(
            "app.services.experiment_service._dispatch_delete",
            new_callable=AsyncMock,
        ) as mock_delete:
            mock_delete.return_value = {}
            await svc.stop_experiment_sites(42)

        mock_delete.assert_awaited_once()
        assert not (exp_dir / "wstoken.json").exists()

    async def test_token_deleted_after_the_sites_stop(self, svc, oar, svc_settings):
        oar.get_job_details.return_value = _make_job()
        exp_dir = Path(svc_settings.experiments_home_path) / "alice" / "42"
        exp_dir.mkdir(parents=True, exist_ok=True)
        _write_wstoken(exp_dir)
        token_exists = []

        async def fake_delete(site_map, path, sites):
            # the gateways stream their last measures during their stop
            token_exists.append((exp_dir / "wstoken.json").exists())
            raise RuntimeError("site unreachable")

        with patch(
            "app.services.experiment_service._dispatch_delete", side_effect=fake_delete
        ):
            with pytest.raises(RuntimeError):
                await svc.stop_experiment_sites(42)

        assert token_exists == [True]
        # deleted even when a site fails
        assert not (exp_dir / "wstoken.json").exists()


class TestStartRefused:
    async def test_epilogue_of_a_refused_start_is_a_no_op(
        self, svc, oar, svc_settings, caplog
    ):
        import logging

        oar.get_job_details.return_value = _make_job()
        svc.refuse_start(42, "alice", "owner inactive at the start")
        with (
            patch(
                "app.services.experiment_service._dispatch_delete",
                new_callable=AsyncMock,
            ) as mock_delete,
            caplog.at_level(logging.INFO, logger="app.services.experiment_service"),
        ):
            await svc.stop_experiment_sites(42)
        mock_delete.assert_not_awaited()
        assert "never started on the sites (owner inactive" in caplog.text

    def test_refusal_not_recorded_is_logged(self, svc, svc_settings, caplog):
        import logging

        home = Path(svc_settings.experiments_home_path)
        (home / "alice").write_text("not a directory")
        with caplog.at_level(logging.ERROR, logger="app.services.experiment_service"):
            svc.refuse_start(42, "alice", "owner inactive at the start")
        assert "Start refusal of experiment 42 not recorded" in caplog.text


class TestGetExperimentStreamingToken:
    async def test_returns_token_and_owner(self, svc, oar, svc_settings):
        # the job may be finishing: the token file is the reference
        oar.get_job_details.return_value = _make_job(user="bob", state="Finishing")
        exp_dir = Path(svc_settings.experiments_home_path) / "bob" / "42"
        exp_dir.mkdir(parents=True, exist_ok=True)
        _write_wstoken(exp_dir)
        token, owner = await svc.get_experiment_streaming_token(42)
        assert token == _read_wstoken(exp_dir).token
        assert owner == "bob"

    async def test_no_token(self, svc, oar):
        oar.get_job_details.return_value = _make_job(state="Terminated")
        with pytest.raises(FileNotFoundError):
            await svc.get_experiment_streaming_token(42)


class TestReloadExperiment:
    async def test_reloads_and_submits(self, svc, oar, svc_settings):
        oar.get_job_details.return_value = _make_job(state="Terminated")
        oar.submit_job.return_value = {"id": 88}
        exp = PhysicalNodesExperiment(
            name="t", duration=60, nodes=["m3-1.grenoble.iot-lab.info"]
        )
        _write_exp_file(svc_settings, "alice", 42, exp)
        result = await svc.reload_experiment(42, "alice", {})
        assert result == {"id": 88}

    async def test_non_owner_raises_permission_error(self, svc, oar):
        oar.get_job_details.return_value = _make_job(user="bob", state="Terminated")
        with pytest.raises(PermissionError):
            await svc.reload_experiment(42, "alice", {})

    async def test_invalid_state_raises(self, svc, oar):
        oar.get_job_details.return_value = _make_job(state="Running")
        with pytest.raises(ValueError, match="not allowed"):
            await svc.reload_experiment(42, "alice", {})

    async def test_duration_override_applied(self, svc, oar, svc_settings):
        oar.get_job_details.return_value = _make_job(state="Stopped")
        oar.submit_job.return_value = {"id": 89}
        exp = PhysicalNodesExperiment(
            name="t", duration=60, nodes=["m3-1.grenoble.iot-lab.info"]
        )
        _write_exp_file(svc_settings, "alice", 42, exp)
        await svc.reload_experiment(42, "alice", {"duration": "120"})
        call_exp = oar.submit_job.call_args[0][0]
        assert call_exp.duration == 120

    async def test_script_and_config_files_copied(self, svc, oar, svc_settings):
        oar.get_job_details.return_value = _make_job(state="Terminated")
        oar.submit_job.return_value = {"id": 91}
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
            siteassociations=SiteAssociations(
                script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])],
                scriptconfig=[
                    ScriptConfigAssociation(
                        scriptconfigname="cfg.json", sites=["grenoble"]
                    )
                ],
            ),
        )
        exp_dir = _write_exp_file(svc_settings, "alice", 42, exp)
        (exp_dir / "run.sh").write_bytes(b"#!/bin/sh\n")
        (exp_dir / "cfg.json").write_bytes(b"{}")
        await svc.reload_experiment(42, "alice", {})
        new_dir = Path(svc_settings.experiments_home_path) / "alice" / "91"
        assert (new_dir / "run.sh").exists()
        assert (new_dir / "cfg.json").exists()

    async def test_firmware_files_copied(self, svc, oar, svc_settings):
        oar.get_job_details.return_value = _make_job(state="Terminated")
        oar.submit_job.return_value = {"id": 90}
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
            firmwareassociations=[
                FirmwareAssociation(
                    firmwarename="fw.elf",
                    nodes=["m3-1.grenoble.iot-lab.info"],
                )
            ],
        )
        exp_dir = _write_exp_file(svc_settings, "alice", 42, exp)
        (exp_dir / "fw.elf").write_bytes(b"\x7fELF" + b"\x00" * 64)
        await svc.reload_experiment(42, "alice", {})
        new_dir = Path(svc_settings.experiments_home_path) / "alice" / "90"
        assert (new_dir / "fw.elf").exists()

    @pytest.mark.parametrize(
        ("scheduled", "reservation"),
        [({}, None), ({"reservation": "1789475940"}, "1789475940")],
        ids=["as soon as possible", "another date"],
    )
    async def test_old_reservation_not_sent_again(
        self, svc, oar, svc_settings, scheduled, reservation
    ):
        oar.get_job_details.return_value = _make_job(state="Terminated")
        oar.submit_job.return_value = {"id": 92}
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            reservation=1704103200,
            nodes=["m3-1.grenoble.iot-lab.info"],
        )
        _write_exp_file(svc_settings, "alice", 42, exp)
        await svc.reload_experiment(42, "alice", scheduled)
        assert oar.submit_job.call_args[0][0].reservation == reservation
        new_dir = Path(svc_settings.experiments_home_path) / "alice" / "92"
        stored = json.loads((new_dir / "92.json").read_text())
        assert stored.get("reservation") == reservation


class TestRunExperimentScripts:
    async def test_dispatches_script(self, svc, oar, svc_settings):

        oar.get_job_details.return_value = _make_job(
            nodes=["m3-1.grenoble.iot-lab.info"]
        )
        sa = SiteAssociations(
            script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])]
        )

        with patch(
            "app.services.experiment_service._dispatch_multipart",
            new_callable=AsyncMock,
        ) as mock_dispatch:
            mock_dispatch.return_value = {"grenoble": {"status": "OK"}}
            result = await svc.run_experiment_scripts(
                42,
                sa.model_dump_json().encode(),
                {"run.sh": b"#!/bin/sh\n"},
                "alice",
            )

        mock_dispatch.assert_awaited_once()
        assert result == {"grenoble": {"status": "OK"}}

    async def test_non_owner_raises_permission_error(self, svc, oar):
        oar.get_job_details.return_value = _make_job(user="bob")
        sa = SiteAssociations(
            script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])]
        )
        with pytest.raises(PermissionError):
            await svc.run_experiment_scripts(
                42, sa.model_dump_json().encode(), {}, "alice"
            )

    async def test_non_running_raises(self, svc, oar):
        oar.get_job_details.return_value = _make_job(state="Terminated")
        sa = SiteAssociations(
            script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])]
        )
        with pytest.raises(ValueError, match="not allowed"):
            await svc.run_experiment_scripts(
                42, sa.model_dump_json().encode(), {}, "alice"
            )

    async def test_with_script_config(self, svc, oar, svc_settings):
        oar.get_job_details.return_value = _make_job(
            nodes=["m3-1.grenoble.iot-lab.info"]
        )
        sa = SiteAssociations(
            script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])],
            scriptconfig=[
                ScriptConfigAssociation(scriptconfigname="cfg.json", sites=["grenoble"])
            ],
        )
        with patch(
            "app.services.experiment_service._dispatch_multipart",
            new_callable=AsyncMock,
        ) as mock_dispatch:
            mock_dispatch.return_value = {}
            await svc.run_experiment_scripts(
                42,
                sa.model_dump_json().encode(),
                {"run.sh": b"#!/bin/sh\n", "cfg.json": b"{}"},
                "alice",
            )
        mock_dispatch.assert_awaited_once()


class TestKillExperimentScripts:
    async def test_dispatches_put(self, svc, oar):
        oar.get_job_details.return_value = _make_job()
        with patch(
            "app.services.experiment_service._dispatch_put",
            new_callable=AsyncMock,
        ) as mock_put:
            mock_put.return_value = {"grenoble": {"status": "OK"}}
            result = await svc.kill_experiment_scripts(42, ["grenoble"], "alice")
        mock_put.assert_awaited_once()
        assert result == {"grenoble": {"status": "OK"}}

    async def test_non_owner_raises(self, svc, oar):
        oar.get_job_details.return_value = _make_job(user="bob")
        with pytest.raises(PermissionError):
            await svc.kill_experiment_scripts(42, ["grenoble"], "alice")

    async def test_non_running_raises(self, svc, oar):
        oar.get_job_details.return_value = _make_job(state="Waiting")
        with pytest.raises(ValueError, match="not allowed"):
            await svc.kill_experiment_scripts(42, ["grenoble"], "alice")


class TestScriptSites:
    """An empty sites list targets every site of the experiment (Java
    checkSiteAssociations); given sites must belong to it."""

    async def test_empty_sites_means_all_experiment_sites(self, svc, oar):
        oar.get_job_details.return_value = _make_job(
            nodes=["m3-1.grenoble.iot-lab.info", "m3-1.lille.iot-lab.info"]
        )
        with patch(
            "app.services.experiment_service._dispatch_get",
            new_callable=AsyncMock,
        ) as mock_get:
            mock_get.return_value = {}
            await svc.get_experiment_scripts_status(42, [], "alice")
        assert mock_get.await_args[0][2] == {"grenoble", "lille"}

    async def test_site_given_with_domain(self, svc, oar):
        oar.get_job_details.return_value = _make_job(
            nodes=["m3-1.grenoble.iot-lab.info", "m3-1.lille.iot-lab.info"]
        )
        with patch(
            "app.services.experiment_service._dispatch_put",
            new_callable=AsyncMock,
        ) as mock_put:
            mock_put.return_value = {}
            await svc.kill_experiment_scripts(42, ["lille.iot-lab.info"], "alice")
        assert mock_put.await_args[0][2] == {"lille"}

    async def test_unknown_site_rejected(self, svc, oar):
        oar.get_job_details.return_value = _make_job()
        with pytest.raises(ValueError, match="Invalid sites"):
            await svc.get_experiment_scripts_status(42, ["paris"], "alice")


class TestGetExperimentScriptsStatus:
    async def test_dispatches_get(self, svc, oar):
        oar.get_job_details.return_value = _make_job()
        with patch(
            "app.services.experiment_service._dispatch_get",
            new_callable=AsyncMock,
        ) as mock_get:
            mock_get.return_value = {"grenoble": {"status": "running"}}
            result = await svc.get_experiment_scripts_status(42, ["grenoble"], "alice")
        mock_get.assert_awaited_once()
        assert result == {"grenoble": {"status": "running"}}

    async def test_non_owner_raises(self, svc, oar):
        oar.get_job_details.return_value = _make_job(user="bob")
        with pytest.raises(PermissionError):
            await svc.get_experiment_scripts_status(42, ["grenoble"], "alice")

    async def test_non_running_raises(self, svc, oar):
        oar.get_job_details.return_value = _make_job(state="Terminated")
        with pytest.raises(ValueError, match="not allowed"):
            await svc.get_experiment_scripts_status(42, ["grenoble"], "alice")


class TestSiteManagerErrors:
    """A failing site manager call names the site and the cause."""

    async def test_dispatch_put_names_the_site(self):
        import httpx

        from app.services.experiment_service import SiteManagerError, _dispatch_put

        with patch("app.services.experiment_service._site_client") as client:
            client.return_value.put = AsyncMock(side_effect=httpx.ReadTimeout(""))
            with pytest.raises(SiteManagerError, match="grenoble") as excinfo:
                await _dispatch_put(
                    {"grenoble": "http://grenoble:8080/eh"}, "nodes", {"grenoble"}
                )
        # the timeout carries no message: the type must show up
        assert "ReadTimeout" in str(excinfo.value)

    async def test_dispatch_get_reports_an_invalid_answer(self):
        from app.services.experiment_service import SiteManagerError, _dispatch_get

        with patch("app.services.experiment_service._site_client") as client:
            client.return_value.get = AsyncMock(return_value="not json")
            with pytest.raises(SiteManagerError, match="lille"):
                await _dispatch_get(
                    {"lille": "http://lille:8080/eh"}, "nodes", {"lille"}
                )


class TestDispatchParallel:
    """The sites are called at once, each with its own files."""

    @staticmethod
    def _sites(*names):
        return {name: f"http://{name}:8080/eh" for name in names}

    async def test_sites_called_concurrently(self):
        import asyncio

        from app.services.experiment_service import _dispatch_multipart

        in_flight = 0
        peak = 0

        def client_for(url):
            site = url.split("//")[1].split(":")[0]

            async def post_multipart(path, files, params=None):
                nonlocal in_flight, peak
                in_flight += 1
                peak = max(peak, in_flight)
                await asyncio.sleep(0.05)
                in_flight -= 1
                assert files == [(site, b"", "")]
                return json.dumps({"0": {f"m3-1.{site}": ""}})

            client = MagicMock()
            client.post_multipart = post_multipart
            return client

        sites = ["grenoble", "lille", "saclay"]
        with patch(
            "app.services.experiment_service._site_client", side_effect=client_for
        ):
            ret = await _dispatch_multipart(
                self._sites(*sites),
                "experiments/1",
                {site: [(site, b"", "")] for site in sites},
            )
        assert peak == 3
        assert ret == {"0": {f"m3-1.{site}": "" for site in sites}}

    async def test_post_bodies_bound_per_site(self):
        from app.services.experiment_service import _dispatch_post

        def client_for(url):
            client = MagicMock()
            client.post = AsyncMock(
                side_effect=lambda path, body: json.dumps({"0": {body: ""}})
            )
            return client

        with patch(
            "app.services.experiment_service._site_client", side_effect=client_for
        ):
            ret = await _dispatch_post(
                self._sites("grenoble", "lille"),
                "nodes?start",
                {"grenoble": "g-body", "lille": "l-body"},
            )
        assert ret == {"0": {"g-body": "", "l-body": ""}}

    async def test_failing_site_does_not_stop_the_others(self):
        import httpx

        from app.services.experiment_service import SiteManagerError, _dispatch_delete

        called = []

        def client_for(url):
            site = url.split("//")[1].split(":")[0]

            async def delete(path):
                called.append(site)
                if site == "lille":
                    raise httpx.ConnectError("refused")
                return json.dumps({"0": {site: ""}})

            client = MagicMock()
            client.delete = delete
            return client

        with patch(
            "app.services.experiment_service._site_client", side_effect=client_for
        ):
            with pytest.raises(SiteManagerError, match="lille"):
                await _dispatch_delete(
                    self._sites("grenoble", "lille", "saclay"),
                    "experiments/1",
                    {"grenoble", "lille", "saclay"},
                )
        assert sorted(called) == ["grenoble", "lille", "saclay"]


class TestDispatchLogging:
    @pytest.mark.anyio
    async def test_unknown_site_is_warned(self, caplog):
        import logging

        from app.services.experiment_service import _dispatch_delete

        with caplog.at_level(logging.WARNING, logger="app.services.experiment_service"):
            await _dispatch_delete({}, "experiments/1", {"lille"})
        assert "No site manager configured for lille" in caplog.text

    def test_nodes_result_counts_and_warns_failed(self, caplog):
        import logging

        from app.services.experiment_service import _log_nodes_result

        with caplog.at_level(logging.INFO, logger="app.services.experiment_service"):
            _log_nodes_result(
                "Start experiment 1",
                {"0": {"m3-1": ""}, "1": {"m3-2": "", "m3-3": ""}},
            )
        infos = [r for r in caplog.records if r.levelno == logging.INFO]
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert "1 node(s) ok, 2 failed" in infos[0].getMessage()
        assert "['m3-2', 'm3-3']" in warnings[0].getMessage()

    def test_nodes_result_all_ok_has_no_warning(self, caplog):
        import logging

        from app.services.experiment_service import _log_nodes_result

        with caplog.at_level(logging.INFO, logger="app.services.experiment_service"):
            _log_nodes_result("Stop experiment 1", {"0": {"m3-1": ""}})
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_nodes_result_ignores_unexpected_shapes(self, caplog):
        from app.services.experiment_service import _log_nodes_result

        _log_nodes_result("x", {"status": "ok"})


class TestActionLogging:
    async def test_submission_is_logged(self, svc, oar, svc_settings, caplog):
        import logging

        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {"site": "grenoble", "archi": "m3:at86rf231"}
        }
        oar.submit_job.return_value = {"id": 99}
        exp = PhysicalNodesExperiment(
            name="myexp", duration=60, nodes=["m3-1.grenoble.iot-lab.info"]
        )
        with caplog.at_level(logging.INFO, logger="app.services.experiment_service"):
            await svc.submit_experiment(exp.model_dump_json().encode(), {}, {}, "alice")
        assert "Experiment 99 submitted by alice: 1 node(s), 60 min" in caplog.text

    async def test_start_logs_nodes_and_sites(self, svc, oar, svc_settings, caplog):
        import logging

        oar.get_job_details.return_value = _make_job(
            nodes=["m3-1.grenoble.iot-lab.info"]
        )
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {"site": "grenoble", "archi": "m3:at86rf231"}
        }
        exp = PhysicalNodesExperiment(
            name="t", duration=60, nodes=["m3-1.grenoble.iot-lab.info"]
        )
        _write_exp_file(svc_settings, "alice", 42, exp)
        with (
            patch(
                "app.services.experiment_service._dispatch_multipart",
                new_callable=AsyncMock,
                return_value={"1": {"m3-1.grenoble.iot-lab.info": ""}},
            ),
            caplog.at_level(logging.INFO, logger="app.services.experiment_service"),
        ):
            await svc.start_experiment(42)
        assert "Start experiment 42 (alice): 1 node(s) on ['grenoble']" in caplog.text
        assert "failed nodes ['m3-1.grenoble.iot-lab.info']" in caplog.text

    async def test_user_stop_is_logged(self, svc, oar, caplog):
        import logging

        oar.get_job_details.return_value = _make_job()
        oar.stop_job.return_value = {"id": 42, "status": "Delete in progress"}
        with caplog.at_level(logging.INFO, logger="app.services.experiment_service"):
            await svc.stop_experiment(42, "admin", admin=True)
        assert "Stop requested for experiment 42 of alice by admin" in caplog.text


_A8 = "a8-1.grenoble.iot-lab.info"
_GRENOBLE_IMAGES = (
    '{"a8": {"default": "yocto:walnascar", "yocto": ["walnascar", "dunfell"],'
    ' "oci": false}}'
)


class TestSubmitImages:
    """Images chosen at submission against the offers of the sites"""

    @staticmethod
    def _exp(image: str | None) -> bytes:
        from app.schemas.experiment import Associations, ImageAssociation

        exp = PhysicalNodesExperiment(name="e", duration=20, nodes=[_A8])
        if image is not None:
            exp.associations = Associations(
                image=[ImageAssociation(imagename=image, nodes=[_A8])]
            )
        return exp.model_dump_json().encode()

    @pytest.fixture
    def a8_oar(self, oar):
        oar.get_nodes_properties_by_na.return_value = {
            _A8: {"site": "grenoble", "archi": "a8:at86rf231"}
        }
        oar.check_job_resources_state.return_value = None
        oar.submit_job.return_value = {"id": 99}
        return oar

    async def test_submit_without_image_does_not_read_offers(self, svc, a8_oar):
        with respx.mock(assert_all_called=False) as mock:
            route = mock.get("http://grenoble.iot-lab.info/images")
            assert await svc.submit_experiment(self._exp(None), {}, {}, "a") == {
                "id": 99
            }
            assert not route.called

    async def test_submit_offered_image(self, svc, a8_oar):
        with respx.mock:
            route = respx.get("http://grenoble.iot-lab.info/images").mock(
                return_value=httpx.Response(200, text=_GRENOBLE_IMAGES)
            )
            await svc.submit_experiment(self._exp("yocto:dunfell"), {}, {}, "a")
            # second submission served from the cache
            await svc.submit_experiment(self._exp("yocto:walnascar"), {}, {}, "a")
        assert route.call_count == 1
        saved = json.loads(
            (
                Path(svc._settings.experiments_home_path) / "a" / "99" / "99.json"
            ).read_text()
        )
        assert saved["associations"]["image"][0]["imagename"] == "yocto:walnascar"

    async def test_submit_image_not_offered(self, svc, a8_oar):
        with respx.mock:
            respx.get("http://grenoble.iot-lab.info/images").mock(
                return_value=httpx.Response(200, text=_GRENOBLE_IMAGES)
            )
            with pytest.raises(ValueError, match="image oci not offered on grenoble"):
                await svc.submit_experiment(self._exp("oci"), {}, {}, "a")
        a8_oar.submit_job.assert_not_called()

    @pytest.mark.parametrize("image", ["yocto:dunfell", "oci"])
    async def test_submit_site_manager_unreachable(self, svc, a8_oar, image):
        with respx.mock:
            respx.get("http://grenoble.iot-lab.info/images").mock(
                side_effect=httpx.ConnectError("refused")
            )
            with pytest.raises(ValueError) as exc:
                await svc.submit_experiment(self._exp(image), {}, {}, "a")
        assert str(exc.value) == (
            f"{_A8}: image {image} refused, images of site grenoble unavailable"
        )
        a8_oar.submit_job.assert_not_called()

    @pytest.mark.parametrize("image", ["docker.io/a/b:1", "oci:docker.io/a/b:1"])
    async def test_submit_user_image_offers_unknown(self, svc, a8_oar, image):
        """Offers never read: the images of the users accepted as before"""
        with respx.mock:
            respx.get("http://grenoble.iot-lab.info/images").mock(
                side_effect=httpx.ConnectError("refused")
            )
            assert await svc.submit_experiment(self._exp(image), {}, {}, "a") == {
                "id": 99
            }

    async def test_submit_stale_offers(self, svc, a8_oar, caplog):
        clock = [1000.0]
        svc._site_images._clock = lambda: clock[0]
        with respx.mock:
            route = respx.get("http://grenoble.iot-lab.info/images").mock(
                side_effect=[
                    httpx.Response(200, text=_GRENOBLE_IMAGES),
                    httpx.ConnectError("refused"),
                ]
            )
            await svc.submit_experiment(self._exp("yocto:dunfell"), {}, {}, "a")
            clock[0] += 301
            # the refresh fails: the last good read decides
            await svc.submit_experiment(self._exp("yocto:walnascar"), {}, {}, "a")
            with pytest.raises(ValueError, match="image oci not offered"):
                await svc.submit_experiment(self._exp("oci"), {}, {}, "a")
        assert route.call_count == 2
        assert "Images of grenoble unreadable" in caplog.text
        assert "offers of 301 s ago kept" in caplog.text

    async def test_submit_site_without_site_manager(self, svc, oar, svc_settings):
        svc_settings.site_manager_map = {}
        oar.get_nodes_properties_by_na.return_value = {
            _A8: {"site": "grenoble", "archi": "a8:at86rf231"}
        }
        with pytest.raises(ValueError, match="images of site grenoble unavailable"):
            await svc.submit_experiment(self._exp("oci"), {}, {}, "a")
        oar.submit_job.assert_not_called()

    async def test_reload_image_not_offered(self, svc, a8_oar, svc_settings):
        a8_oar.get_job_details.return_value = _make_job(state="Terminated")
        exp = PhysicalNodesExperiment.model_validate_json(self._exp("yocto:dunfell"))
        _write_exp_file(svc_settings, "alice", 42, exp)
        offers = _GRENOBLE_IMAGES.replace(', "dunfell"', "")
        with respx.mock:
            respx.get("http://grenoble.iot-lab.info/images").mock(
                return_value=httpx.Response(200, text=offers)
            )
            with pytest.raises(ValueError) as exc:
                await svc.reload_experiment(42, "alice", {})
        assert str(exc.value) == (
            f"{_A8}: image yocto:dunfell not offered on grenoble for a8 nodes "
            "(offered: yocto:walnascar)"
        )
        a8_oar.submit_job.assert_not_called()

    async def test_reload_image_offered(self, svc, a8_oar, svc_settings):
        a8_oar.get_job_details.return_value = _make_job(state="Terminated")
        exp = PhysicalNodesExperiment.model_validate_json(self._exp("yocto:dunfell"))
        _write_exp_file(svc_settings, "alice", 42, exp)
        with respx.mock:
            respx.get("http://grenoble.iot-lab.info/images").mock(
                return_value=httpx.Response(200, text=_GRENOBLE_IMAGES)
            )
            assert await svc.reload_experiment(42, "alice", {}) == {"id": 99}

    async def test_submit_images_per_site(self, svc, oar):
        from app.schemas.experiment import Associations, ImageAssociation

        a8_2 = "a8-2.grenoble.iot-lab.info"
        oar.get_nodes_properties_by_na.return_value = {
            n: {"site": "grenoble", "archi": "a8:at86rf231"} for n in (_A8, a8_2)
        }
        # at most 1 image per site (svc_settings)
        exp = PhysicalNodesExperiment(
            name="e",
            duration=20,
            nodes=[_A8, a8_2],
            associations=Associations(
                image=[
                    ImageAssociation(imagename="oci", nodes=[_A8]),
                    ImageAssociation(imagename="yocto:dunfell", nodes=[a8_2]),
                ]
            ),
        )
        with respx.mock(assert_all_called=False) as mock:
            route = mock.get("http://grenoble.iot-lab.info/images")
            with pytest.raises(ValueError, match="at most 1 different images"):
                await svc.submit_experiment(exp.model_dump_json().encode(), {}, {}, "a")
            assert not route.called
        oar.submit_job.assert_not_called()
