import asyncio
import json
import re
import time
from datetime import UTC, datetime
from typing import Any

from app.clients.postgres_client import PostgresClient
from app.clients.rest_client import RestClient, RestClientError
from app.core.config import Settings
from app.core.node_cache import get_node_cache
from app.schemas.experiment import AliasNodesExperiment, PhysicalNodesExperiment
from app.schemas.node import PropertyName
from app.schemas.oar import JobDetails, NodeState, Resource

_OAR_LIMIT = 3072
_WALLTIME_DELAY = 480  # seconds, for prologue/epilogue

_JOBS_SQL = """
(
  SELECT
    jobs.job_id, jobs.job_name, jobs.state, jobs.job_user,
    jobs.submission_time, jobs.start_time, jobs.stop_time, jobs.command,
    resources.network_address
  FROM
    jobs, moldable_job_descriptions, gantt_jobs_resources_visu,
    gantt_jobs_predictions_visu, resources
  WHERE
    gantt_jobs_predictions_visu.moldable_job_id = gantt_jobs_resources_visu.moldable_job_id AND
    gantt_jobs_predictions_visu.moldable_job_id = moldable_job_descriptions.moldable_id AND
    jobs.job_id = moldable_job_descriptions.moldable_job_id AND
    gantt_jobs_predictions_visu.start_time + moldable_job_descriptions.moldable_walltime >= ? AND
    gantt_jobs_predictions_visu.start_time < ? AND
    resources.resource_id = gantt_jobs_resources_visu.resource_id
  ORDER BY jobs.job_id
)
UNION
(
  SELECT
    jobs.job_id, jobs.job_name, jobs.state, jobs.job_user,
    jobs.submission_time, jobs.start_time, jobs.stop_time, jobs.command,
    resources.network_address
  FROM
    jobs, assigned_resources, moldable_job_descriptions, resources
  WHERE
    (jobs.stop_time >= ? OR (jobs.stop_time = '0' AND
      (jobs.state = 'Running' OR jobs.state = 'Suspended' OR jobs.state = 'Resuming'))) AND
    jobs.start_time < ? AND
    jobs.assigned_moldable_job = assigned_resources.moldable_job_id AND
    moldable_job_descriptions.moldable_job_id = jobs.job_id AND
    resources.resource_id = assigned_resources.resource_id
  ORDER BY jobs.job_id
)
"""

_NODES_SQL = """
SELECT resource_id, date_start, date_stop, value
FROM resource_logs
WHERE
  date_start <= ? AND
  (date_stop = 0 OR date_stop >= ?) AND
  ((attribute = 'state' AND
    (value = 'Absent' OR value = 'Dead' OR value = 'Suspected')) OR
   (attribute = 'available_upto' AND value::int > ? AND date_stop = 0))
"""


# Node states for the submission checks: (loaded at, {node: state}), per
# worker process, kept _STATES_TTL_SECONDS
_STATES_TTL_SECONDS = 10.0
_states_cache: tuple[float, dict[str, str]] | None = None
# One load at a time, the concurrent requests waiting for it; per event
# loop, as an asyncio lock is bound to its loop
_states_locks: dict[int, asyncio.Lock] = {}

# The active jobs for the state polls: (loaded at, (api_timestamp, {job id:
# row of jobs/table})), per worker process. The table rows (one SQL query:
# 0.2 s for 500 jobs) instead of the details (several queries per job: 10 s
# for the same 500, the CPU of Postgres tripled; benchmarks of 2026-10-27)
_ACTIVE_JOBS_TTL_SECONDS = 10.0
_ACTIVE_STATES = (
    "Waiting,Hold,toLaunch,toError,toAckReservation,Launching,Running,"
    "Suspended,Resuming,Finishing"
)
# The jobs being launched or ended, in a list of their own kept 2 s: their
# start and their end seen at once (not up to _ACTIVE_JOBS_TTL_SECONDS
# late), at the cost of one light call per worker every 2 s. Their own
# details at each poll instead: 7 times the OAR API calls and 3 times the
# CPU of Postgres under S9 (benchmarks of 2026-10-27)
_TRANSITION_TTL_SECONDS = 2.0
_TRANSITION_STATES = ("toLaunch", "Launching", "Finishing", "Resuming", "toError")
# Lists of jobs from jobs/table: {name: (loaded at, (api_timestamp, {job id:
# row}))}, and their locks per event loop
_tables: dict[str, tuple[float, tuple[int, dict[int, dict]]]] = {}
_tables_locks: dict[str, dict[int, asyncio.Lock]] = {"active": {}, "transition": {}}

# The scheduled start of the jobs not started yet, only in their details:
# (loaded at, {job id: scheduled_start}), kept longer, an estimate anyway;
# loaded again sooner for a job not in it, but not more often than every
# _SCHEDULED_MIN_SECONDS
_WAITING_STATES = ("Waiting", "Hold", "toAckReservation")
_SCHEDULED_TTL_SECONDS = 60.0
_SCHEDULED_MIN_SECONDS = 10.0
_scheduled: tuple[float, dict[int, int]] | None = None
_scheduled_locks: dict[int, asyncio.Lock] = {}
# Resources asked by a job, in the message OAR gives it: "R=2,W=0:28:0,..."
_RESOURCES_ASKED = re.compile(r"(?:^|,)R=(\d+)")


def _loop_lock(locks: dict[int, asyncio.Lock]) -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    lock = locks.get(loop_id)
    if lock is None:
        lock = locks[loop_id] = asyncio.Lock()
    return lock


def reset_states_cache() -> None:
    """Forget the node states and the active jobs (tests)."""
    global _states_cache, _scheduled  # noqa: PLW0603
    _states_cache = None
    _tables.clear()
    _scheduled = None


class OarException(Exception):
    pass


class AdmissionRefused(OarException):
    """A submission refused by an admission rule of OAR (a limit of the
    user, not an error of the testbed)."""


class NodeException(Exception):
    pass


def _fmt_walltime(seconds: int) -> str:
    h = seconds // 3600
    m = (seconds // 60) % 60
    s = seconds % 60
    return f",walltime={h}:{m}:{s}"


def _parse_oar_error(message: str) -> str:
    if "[ADMISSION RULE]" in message:
        start = message.index("[ADMISSION RULE]") + 17
        end = message.index("Cmd:") if "Cmd:" in message else len(message)
        return message[start:end].replace("\\n", "").strip()
    return message


def _submission_error(message: str) -> OarException:
    """The exception of a refused submission: AdmissionRefused when an
    admission rule refused it."""
    if "[ADMISSION RULE]" in message:
        return AdmissionRefused(_parse_oar_error(message))
    return OarException(_parse_oar_error(message))


def _format_reservation(reservation: int | str) -> str:
    """OAR wants "YYYY-MM-DD HH:MM:SS" in the OAR server's local time.

    The clients send epoch seconds; the Java service formatted them with the
    JVM default zone, i.e. UTC in the containers, which is also the zone of
    the oar-server container. Strings are passed through unchanged.
    """
    if isinstance(reservation, int):
        return datetime.fromtimestamp(reservation, tz=UTC).strftime("%Y-%m-%d %H:%M:%S")
    return reservation


def _iso8601(epoch_seconds: int) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_job_nodes(item: dict, by_id: dict[int, dict[str, str]]) -> list[str]:
    """Map the job's OAR resource ids to network addresses.

    Resources unknown to the inventory (ghost resources of old OAR jobs) are
    skipped, as the Java service did.
    """
    nodes: list[str] = []
    for r in item.get("resources") or []:
        if not isinstance(r, dict):
            continue
        try:
            res_id = int(r.get("id") or 0)
        except (TypeError, ValueError):
            continue
        props = by_id.get(res_id)
        if props and "network_address" in props:
            nodes.append(props["network_address"])
    return nodes


def _build_job_details(
    item: dict, api_time: int, by_id: dict[int, dict[str, str]] | None
) -> JobDetails:
    """Build a JobDetails from an OAR job payload.

    When `by_id` (resources properties keyed by OAR resource id) is given, the
    job's nodes are resolved to network addresses and counted; otherwise
    `nodes` is left unset.
    """
    state = item.get("state", "")
    if state == "Error":
        state = "Stopped"

    start_time = int(item.get("start_time") or 0)
    stop_time = int(item.get("stop_time") or 0)

    if state in ("Waiting", "Launching") or start_time == 0:
        effective_duration = 0
    elif stop_time != 0:
        effective_duration = (stop_time - start_time) // 60
    else:
        effective_duration = (api_time - start_time) // 60

    command = item.get("command") or ""
    try:
        submitted_duration = int(command[11:]) // 60
    except (ValueError, IndexError):
        submitted_duration = 0

    # Count nodes for alias experiments with no resources yet
    nb_nodes = 0
    nodes_list: list[str] | None = None
    resources = item.get("resources") or []
    if by_id is not None:
        nodes_list = _resolve_job_nodes(item, by_id)
        nb_nodes = len(nodes_list)
    elif resources:
        nb_nodes = len(resources)
    else:
        wanted = item.get("wanted_resources") or ""
        for m in re.finditer(r"network_address=(\d+)[,+]", wanted):
            nb_nodes += int(m.group(1))

    return JobDetails(
        id=int(item.get("id") or 0),
        name=item.get("name") or "",
        user=item.get("owner") or "",
        state=state,
        nb_nodes=nb_nodes,
        nodes=nodes_list,
        submission_date=_iso8601(int(item.get("submission_time") or 0)),
        start_date=_iso8601(start_time),
        stop_date=_iso8601(stop_time),
        scheduled_date=_iso8601(int(item.get("scheduled_start") or 0)),
        effective_duration=effective_duration,
        submitted_duration=submitted_duration,
    )


def _job_from_row(row: dict, api_time: int, scheduled: int | None) -> JobDetails | None:
    """JobDetails of a row of jobs/table, as _build_job_details gives for
    the details of the job (nodes left unset); None when the row lacks what
    it needs (the resources of a started job not in its message)."""
    state = row.get("state") or ""
    if state in _WAITING_STATES:
        # no resources assigned yet: 0 nodes, as from the details
        nb_nodes = 0
        if scheduled is None:
            return None
    else:
        asked = _RESOURCES_ASKED.search(row.get("message") or "")
        if asked is None:
            return None
        nb_nodes = int(asked.group(1))
        # started: the details give its start
        scheduled = int(row.get("start_time") or 0)
    item = {
        "id": row.get("job_id") or row.get("id"),
        "name": row.get("job_name"),
        "owner": row.get("job_user"),
        "state": state,
        "submission_time": row.get("submission_time"),
        "start_time": row.get("start_time"),
        "stop_time": row.get("stop_time"),
        "command": row.get("command"),
        "scheduled_start": scheduled,
    }
    return _build_job_details(item, api_time, None).model_copy(
        update={"nb_nodes": nb_nodes}
    )


def _compute_cluster_size(nb_nodes: int, cluster_sizes: list[int]) -> int | None:
    if not cluster_sizes:
        return None
    max_size = cluster_sizes[-1]
    if nb_nodes >= max_size:
        return max_size
    for size in cluster_sizes:
        if size >= nb_nodes:
            return size
    return max_size


class OarClient:
    def __init__(self, settings: Settings):
        self._rest = RestClient(
            settings.oar_api_url, max_requests=settings.oar_api_max_requests
        )
        self._pg = PostgresClient(
            host=settings.oar_db_host,
            dbname=settings.oar_db_name,
            user=settings.oar_db_user,
            password=settings.oar_db_password,
        )
        self._resources_by_id: dict[int, dict[str, str]] | None = None

    # ─── private helpers ────────────────────────────────────────────────────

    async def _get_resources_by_id(self) -> dict[int, dict[str, str]]:
        if self._resources_by_id is None:
            self._resources_by_id = await self.get_resources_properties()
        return self._resources_by_id

    async def _get_api_timestamp(self) -> int:
        val = await self._pg.fetchval("SELECT EXTRACT(EPOCH FROM current_timestamp)")
        return int(val or 0)

    # ─── REST API methods ────────────────────────────────────────────────────

    async def submit_job(
        self,
        exp: PhysicalNodesExperiment | AliasNodesExperiment,
        user_login: str,
    ) -> dict:
        duration_s = (exp.duration or 0) * 60
        walltime = _fmt_walltime(duration_s + _WALLTIME_DELAY)

        if isinstance(exp, AliasNodesExperiment):
            cluster_sizes = sorted(await self.get_cluster_size(user_login))
            resource = exp.get_nodes_string(
                {
                    (node.alias or ""): _compute_cluster_size(
                        node.nbnodes or 0, cluster_sizes
                    )
                    for node in (exp.nodes or [])
                }
            )
        else:
            resource = exp.get_nodes_string()

        resource += walltime

        body: dict[str, Any] = {
            "resource": resource,
            "command": f"/bin/sleep {duration_s}",
            "workdir": "/tmp",
            "type": ["deploy"],
        }
        if exp.name:
            body["name"] = exp.name
        if exp.reservation:
            body["reservation"] = _format_reservation(exp.reservation)

        try:
            raw = await self._rest.post(
                "jobs",
                json.dumps(body),
                headers={"X_REMOTE_IDENT": user_login},
            )
            data = json.loads(raw)
            return {"id": int(data["id"])}
        except RestClientError as exc:
            raise _submission_error(exc.body) from exc
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            raise OarException(_parse_oar_error(str(exc))) from exc

    async def stop_job(self, exp_id: int, user_login: str) -> dict:
        try:
            raw = await self._rest.delete(
                f"jobs/{exp_id}.json",
                headers={"X_REMOTE_IDENT": user_login},
            )
            data = json.loads(raw)
            return {"id": int(data["id"]), "status": data["status"]}
        except (RestClientError, KeyError, ValueError, json.JSONDecodeError) as exc:
            raise OarException("OAR stop job error") from exc

    async def _fetch_resources_properties(self) -> dict[int, dict[str, str]]:
        try:
            raw = await self._rest.get(f"resources/full.json?limit={_OAR_LIMIT}")
            data = json.loads(raw)
        except (RestClientError, json.JSONDecodeError) as exc:
            raise OarException("OAR get resources properties error") from exc

        result: dict[int, dict[str, str]] = {}
        for item in data.get("items", []):
            res_id = int(item.get("id") or 0)
            props: dict[str, str] = {}
            for p in PropertyName:
                val = item.get(p.value)
                if val is not None:
                    props[p.value] = str(val)
            if props.get("production") != "NO":
                result[res_id] = props
        return result

    async def get_resources_properties(self) -> dict[int, dict[str, str]]:
        """Return resources-by-id, served from the process-wide TTL cache.

        The testbed inventory rarely changes, so it is fetched from OAR once and
        shared across requests until it expires or an admin updates the nodes.
        """
        return await get_node_cache().get(self._fetch_resources_properties)

    async def refresh_resources_properties(self) -> None:
        """Force a reload of the node-properties cache from OAR."""
        await get_node_cache().refresh(self._fetch_resources_properties)

    async def get_nodes_properties_by_na(self) -> dict[str, dict[str, str]]:
        by_id = await self.get_resources_properties()
        return {
            props["network_address"]: props
            for props in by_id.values()
            if "network_address" in props
        }

    async def get_cluster_size(self, user_login: str) -> list[int]:
        try:
            raw = await self._rest.get("resources/full.json?limit=1")
            data = json.loads(raw)
            item = data["items"][0]
            sizes = []
            for key in item:
                if key.startswith("cluster_"):
                    try:
                        sizes.append(int(key[8:]))
                    except ValueError:
                        pass
            return sorted(sizes)
        except (RestClientError, json.JSONDecodeError, KeyError, IndexError) as exc:
            raise OarException("Get OAR resource cluster size error") from exc

    async def get_jobs_total(self, user_login: str | None = None) -> dict:
        states_map = {
            "terminated": "Terminated,Error",
            "upcoming": "Waiting,Launching",
            "running": "Running,Finishing",
        }
        result: dict[str, int] = {}
        for key, states in states_map.items():
            if user_login:
                path = f"jobs.json?state={states}&user={user_login}&limit=0"
            else:
                path = f"jobs.json?state={states}&limit=1"
            try:
                raw = await self._rest.get(path)
                data = json.loads(raw)
                if user_login:
                    result[key] = len(data.get("items", []))
                else:
                    result[key] = int(data.get("total", 0))
            except (RestClientError, json.JSONDecodeError, ValueError) as exc:
                raise OarException("Get OAR jobs total error") from exc
        return result

    async def get_job_details(
        self, exp_id: int, user_login: str = "hardcoding", recent: bool = False
    ) -> JobDetails:
        """Details of a job. recent: from the list of the active jobs,
        fetched by one OAR API call every few seconds (_ACTIVE_JOBS_TTL_SECONDS)
        and shared by the requests of this worker, when the job is among them;
        its nodes are then left unset (their count is given).

        For the state polls of the clients (`iotlab-experiment wait` asks
        every 5 s): one OAR API call per poll saturated the OAR API with
        500 clients (benchmarks of 2026-10-27). A job being launched or
        ended is taken from the list of those, more recent; a job not in the
        lists (just submitted, ended, or out of a transition since) gets its
        own call, so its start and its end are not late.
        """
        if recent:
            api_time, rows = await self._get_active_jobs()
            row = rows.get(exp_id)
            if row is not None:
                moving_time, moving = await self._get_transition_jobs()
                if exp_id in moving:
                    api_time, row = moving_time, moving[exp_id]
                elif row.get("state") in _TRANSITION_STATES:
                    row = None
            if row is not None:
                scheduled = None
                if row.get("state") in _WAITING_STATES:
                    scheduled = await self._get_scheduled_start(exp_id)
                job = _job_from_row(row, api_time, scheduled)
                if job is not None:
                    return job
        try:
            raw = await self._rest.get(
                f"jobs/{exp_id}/details.json",
                headers={"X_REMOTE_IDENT": user_login},
            )
            data = json.loads(raw)
        except (RestClientError, json.JSONDecodeError) as exc:
            raise OarException("Get OAR job details error") from exc

        api_time = int(data.get("api_timestamp") or 0)
        by_id = await self._get_resources_by_id()
        return _build_job_details(data, api_time, by_id)

    async def _get_active_jobs(self) -> tuple[int, dict[int, dict]]:
        """(api_timestamp, {job id: row of jobs/table}) of the active jobs,
        kept _ACTIVE_JOBS_TTL_SECONDS per worker, one load at a time."""
        return await self._get_table("active", _ACTIVE_STATES, _ACTIVE_JOBS_TTL_SECONDS)

    async def _get_transition_jobs(self) -> tuple[int, dict[int, dict]]:
        """The same for the jobs being launched or ended, kept
        _TRANSITION_TTL_SECONDS."""
        return await self._get_table(
            "transition", ",".join(_TRANSITION_STATES), _TRANSITION_TTL_SECONDS
        )

    async def _get_table(
        self, name: str, states: str, ttl: float
    ) -> tuple[int, dict[int, dict]]:
        """(api_timestamp, {job id: row of jobs/table}) of the jobs in these
        states, kept ttl seconds per worker under name, one load at a time."""
        now = time.monotonic()
        kept = _tables.get(name)
        if kept and now - kept[0] < ttl:
            return kept[1]
        async with _loop_lock(_tables_locks[name]):
            kept = _tables.get(name)
            if kept and now - kept[0] < ttl:
                return kept[1]
            path = f"jobs/table.json?state={states}&offset=0&limit={_OAR_LIMIT}"
            try:
                data = json.loads(await self._rest.get(path))
            except (RestClientError, json.JSONDecodeError) as exc:
                raise OarException("Get OAR jobs list error") from exc
            jobs = {
                int(item["id"]): item
                for item in data.get("items") or []
                if item.get("id") is not None
            }
            table = (int(data.get("api_timestamp") or 0), jobs)
            _tables[name] = (time.monotonic(), table)
            return table

    async def _get_scheduled_start(self, exp_id: int) -> int | None:
        """Scheduled start of a job not started yet, from the details of all
        of them, kept _SCHEDULED_TTL_SECONDS per worker; None when the job
        is not there (submitted since the last load)."""
        global _scheduled  # noqa: PLW0603 - shared by the OarClient instances

        def known(now: float) -> bool:
            if not _scheduled:
                return False
            age = now - _scheduled[0]
            return age < _SCHEDULED_MIN_SECONDS or (
                age < _SCHEDULED_TTL_SECONDS and exp_id in _scheduled[1]
            )

        now = time.monotonic()
        if known(now):
            return _scheduled[1].get(exp_id)
        async with _loop_lock(_scheduled_locks):
            if known(now):
                return _scheduled[1].get(exp_id)
            states = ",".join(_WAITING_STATES)
            path = f"jobs/details.json?state={states}&offset=0&limit={_OAR_LIMIT}"
            try:
                data = json.loads(await self._rest.get(path))
            except (RestClientError, json.JSONDecodeError) as exc:
                raise OarException("Get OAR jobs details error") from exc
            starts = {
                int(item["id"]): int(item.get("scheduled_start") or 0)
                for item in data.get("items") or []
                if item.get("id") is not None
            }
            _scheduled = (time.monotonic(), starts)
            return starts.get(exp_id)

    async def get_jobs_details(
        self,
        states: str,
        limit: str,
        offset: str,
        include_nodes: bool,
        user_login: str | None = None,
    ) -> list[JobDetails]:
        path = f"jobs/details.json?state={states}&offset={offset}&limit={limit}"
        if user_login:
            path += f"&user={user_login}"
        try:
            raw = await self._rest.get(path)
            data = json.loads(raw)
        except (RestClientError, json.JSONDecodeError) as exc:
            raise OarException("Get OAR jobs details error") from exc

        by_id = await self._get_resources_by_id() if include_nodes else None
        api_time = int(data.get("api_timestamp") or 0)
        return [
            _build_job_details(item, api_time, by_id)
            for item in data.get("items") or []
        ]

    async def get_resources(
        self,
        user_login: str,
        site: str,
        archi: str,
        state: str,
    ) -> list[Resource]:
        busy = await self._get_busy_resources()
        try:
            raw = await self._rest.get(f"resources/full.json?limit={_OAR_LIMIT}")
            data = json.loads(raw)
        except (RestClientError, json.JSONDecodeError) as exc:
            raise OarException("Get OAR resources error") from exc

        resources = []
        for item in data.get("items") or []:
            address = item.get("network_address") or ""
            site_node = item.get("site") or ""
            state_node = "Busy" if address in busy else (item.get("state") or "")
            prod = item.get("production") or ""
            archi_node = item.get("archi") or ""

            if prod == "NO":
                continue
            if site != "all" and site != site_node:
                continue
            if (
                archi != "all"
                and archi != archi_node
                and archi != archi_node.split(":")[0]
            ):
                continue
            if state != "all" and state != state_node:
                continue

            resources.append(
                Resource(
                    uid=item.get("uid"),
                    network_address=address,
                    site=site_node,
                    archi=archi_node,
                    state=state_node,
                    mobile=int(item.get("mobile") or 0),
                    mobility_type=item.get("mobility_type"),
                    x=item.get("x"),
                    y=item.get("y"),
                    z=item.get("z"),
                    camera=int(item.get("camera") or 0),
                    power_control=int(item.get("power_control") or 0),
                    power_consumption=int(item.get("power_consumption") or 0),
                    radio_sniffing=int(item.get("radio_sniffing") or 0),
                )
            )
        return resources

    async def check_job_resources_state(
        self, user_login: str, exp_nodes: set[str]
    ) -> None:
        """Refuse an experiment on Suspected or Dead nodes."""
        if not exp_nodes:
            return
        states = await self._get_resources_states()
        invalid = sorted(
            node for node in exp_nodes if states.get(node) in ("Suspected", "Dead")
        )
        if invalid:
            raise NodeException(f"Invalid nodes state: {invalid}")

    async def _get_resources_states(self) -> dict[str, str]:
        """State of every node, from the OAR API, kept a few seconds.

        Every submission checks its nodes: the full resources listing (and
        the running jobs, for the busy nodes) on each one made a burst of
        submissions saturate the OAR API (benchmarks of 2026-10-27). One
        listing serves the submissions of the next seconds; a node turning
        Suspected meanwhile fails at the start of its experiment instead of
        at its submission.
        """
        global _states_cache  # noqa: PLW0603 - shared by the OarClient instances
        now = time.monotonic()
        if _states_cache and now - _states_cache[0] < _STATES_TTL_SECONDS:
            return _states_cache[1]
        async with _loop_lock(_states_locks):
            if _states_cache and now - _states_cache[0] < _STATES_TTL_SECONDS:
                return _states_cache[1]
            try:
                raw = await self._rest.get(f"resources/full.json?limit={_OAR_LIMIT}")
                data = json.loads(raw)
            except (RestClientError, json.JSONDecodeError) as exc:
                raise OarException("Get OAR resources error") from exc
            states = {
                item["network_address"]: item.get("state") or ""
                for item in data.get("items") or []
                if item.get("network_address")
            }
            _states_cache = (time.monotonic(), states)
            return states

    async def _get_busy_resources(self) -> set[str]:
        jobs = await self.get_jobs_details(
            "Running,Launching", "0", "0", include_nodes=True
        )
        busy: set[str] = set()
        for job in jobs:
            busy.update(job.nodes or [])
        return busy

    # ─── Drawgantt (PostgreSQL) methods ─────────────────────────────────────

    async def get_jobs_details_db(
        self, start: datetime, stop: datetime
    ) -> list[JobDetails]:
        start_s = int(start.timestamp())
        stop_s = int(stop.timestamp())
        try:
            rows = await self._pg.fetch(_JOBS_SQL, start_s, stop_s, start_s, stop_s)
        except Exception as exc:
            raise OarException(f"PostgresqlClient DB error: {exc}") from exc

        api_time = await self._get_api_timestamp()
        await self._get_resources_by_id()
        jobs: dict[int, JobDetails] = {}

        for row in rows:
            job_id = int(row["job_id"])
            if job_id not in jobs:
                start_time = int(row["start_time"] or 0)
                stop_time = int(row["stop_time"] or 0)
                state = row["state"] or ""
                if state in ("Waiting", "Launching") or start_time == 0:
                    eff = 0
                elif stop_time != 0:
                    eff = (stop_time - start_time) // 60
                else:
                    eff = (api_time - start_time) // 60

                command = row["command"] or ""
                try:
                    sub_dur = int(command[11:]) // 60
                except (ValueError, IndexError):
                    sub_dur = 0

                jobs[job_id] = JobDetails(
                    id=job_id,
                    name=row["job_name"] or "",
                    user=row["job_user"] or "",
                    state=state,
                    nb_nodes=0,
                    nodes=[],
                    submission_date=_iso8601(int(row["submission_time"] or 0)),
                    start_date=_iso8601(start_time),
                    stop_date=_iso8601(stop_time),
                    scheduled_date=None,
                    effective_duration=eff,
                    submitted_duration=sub_dur,
                )

            na = row["network_address"]
            if na and jobs[job_id].nodes is not None:
                jobs[job_id].nodes.add(na)  # type: ignore[union-attr]

        for job in jobs.values():
            job.nb_nodes = len(job.nodes or [])

        return list(jobs.values())

    async def get_resources_states_db(
        self, start: datetime, stop: datetime
    ) -> list[NodeState]:
        start_s = int(start.timestamp())
        stop_s = int(stop.timestamp())
        now_s = await self._get_api_timestamp()
        by_id = await self._get_resources_by_id()

        try:
            rows = await self._pg.fetch(_NODES_SQL, stop_s, start_s, now_s)
        except Exception as exc:
            raise OarException(f"PostgresqlClient DB error: {exc}") from exc

        result = []
        for row in rows:
            res_id = int(row["resource_id"])
            props = by_id.get(res_id, {})
            na = props.get("network_address")
            if not na:
                continue
            result.append(
                NodeState(
                    network_address=na,
                    state=row["value"],
                    start_date=_iso8601(int(row["date_start"] or 0)),
                    stop_date=_iso8601(int(row["date_stop"] or 0)),
                )
            )
        return result
