"""Platform API client: uses the standard library urllib to connect directly to the platform's
three API prefixes, with no browser fingerprint spoofing.

Credentials come from ``config.get_token()`` in the CLI/doctor callers: either the ``SHUHPC_TOKEN``
environment variable (headless/CI/agent path) or, when that is unset, the saved browser-session
token from the profile config file (see ``shuhpc.auth``). Expiry is handled reactively: a 401/403
response maps to ``AuthError`` with a "run shuhpc login" hint rather than decoding the token
locally. The platform is not sensitive to User-Agent, so no TLS fingerprint-spoofing library like
curl_cffi is needed.
"""

from __future__ import annotations

import json as jsonlib
import mimetypes
import posixpath
import random
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, computed_field

from shuhpc.config import DEFAULT_BASE
from shuhpc.errors import APIError, AuthError, NotFoundError
from shuhpc.usage import YUAN_PER_CARD_HOUR, yuan_per_real_hour

# Idempotent methods: safe to retry
# The platform records destroyed/finished containers as Succeeded, and these records never go
# away: in one measurement, 51 of 53 entries were historical junk. Without filtering, every query
# has to fetch them and pass them to the caller (30KB of useless information in the agent's
# context).
FINISHED_STATUSES = frozenset({"Succeeded", "Failed", "Deleted"})

# Default mount path of the data volume inside a container; used when the container doesn't report
# a WorkingDir
DEFAULT_VOLUME_HOME = "/home/jovyan"


def volume_path(home: str, path: str) -> str:
    """Normalize a user-supplied path into an absolute path inside the container.

    Both forms must be accepted, because both are used on the platform:
    - a path relative to the volume (``/datasets``) — semantically the volume root
    - an absolute container path (``/home/jovyan/datasets``) — matches what's seen inside the
      container

    Without normalization you get a double prefix like ``/home/jovyan/home/jovyan/...``.
    """
    p = path if path.startswith("/") else f"/{path}"
    if p == home or p.startswith(f"{home}/"):
        return p
    # Strip the trailing slash: the volume root should be /home/jovyan, not /home/jovyan/
    return posixpath.join(home, p.lstrip("/")).rstrip("/")


_IDEMPOTENT = frozenset({"GET", "HEAD", "OPTIONS"})
# Transient status codes worth retrying: rate limiting and temporary gateway/service
# unavailability
_RETRY_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


def _jitter() -> float:
    return random.random()


# prefix argument -> URL path prefix
_PREFIX_PATHS = {
    "api": "/api",
    "kubegpu": "/kubegpu/api",
    "go": "/kubegpu/go",
}

# Real local Firefox UA (from Firefox 156.0.1 / Linux x86_64)
FIREFOX_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:156.0) Gecko/20100101 Firefox/156.0"

# Regular request headers matching same-origin XHR from the browser
BROWSER_HEADERS = {
    "User-Agent": FIREFOX_UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.5,en;q=0.3",
    "Origin": "https://hpc5000.shu.edu.cn",
    "Referer": "https://hpc5000.shu.edu.cn/",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "DNT": "1",
}


@dataclass
class Response:
    """Minimal HTTP response wrapper (replacing curl_cffi's Response)."""

    status_code: int
    content: bytes
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def json(self) -> Any:
        return jsonlib.loads(self.content)


def _encode_multipart(files: dict[str, str], fields: dict[str, str]) -> tuple[bytes, str]:
    """Encode file fields and regular fields into multipart/form-data."""
    boundary = f"----shuhpc{uuid.uuid4().hex}"
    buf = bytearray()
    for name, value in fields.items():
        buf += f"--{boundary}\r\n".encode()
        buf += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        buf += f"{value}\r\n".encode()
    for name, local_path in files.items():
        filename = Path(local_path).name
        ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        buf += f"--{boundary}\r\n".encode()
        buf += (
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
        ).encode()
        buf += f"Content-Type: {ctype}\r\n\r\n".encode()
        buf += Path(local_path).read_bytes()
        buf += b"\r\n"
    buf += f"--{boundary}--\r\n".encode()
    return bytes(buf), f"multipart/form-data; boundary={boundary}"


class GpuUsage(BaseModel):
    """GPU resource usage (public interface)."""

    gpuModel: str
    total: int
    allocated: int
    free: int


class SysPodTemplate(BaseModel):
    name: str | None = None
    cpu: int | None = None
    gpu: int | None = None
    memory: str | None = None
    gpuModel: str | None = None
    pricing: Any = None
    description: str | None = None


class PodRef(BaseModel):
    # The platform returns an empty object {} when a Pod is in an intermediate state like
    # Terminating, so all fields are optional
    namespace: str | None = None
    podName: str | None = None
    podShowName: str | None = None


class NodePort(BaseModel):
    id: int
    ip: str | None = None
    port: int | None = None
    targetPort: int | None = None


class Notebook(BaseModel):
    id: int
    showName: str
    status: str
    namespace: str
    platform: str | None = None
    sysPodTemplates: SysPodTemplate | None = None
    pods: list[PodRef] = []
    nodePorts: list[NodePort] = []
    lastProbeTime: str | None = None
    expenditureFormat: str | None = None
    # These fields are actually returned by the platform but weren't in the model early on, so
    # usage analysis couldn't get the time and consumption
    name: str | None = None
    uid: str | None = None
    createTime: str | None = None
    updateTime: str | None = None
    createBy: str | None = None
    updateBy: str | None = None
    lastDeductionTime: str | None = None
    deductionCompleted: bool | None = None
    expenditure: float | None = None  # card-seconds: the authoritative value of consumption

    @computed_field  # type: ignore[prop-decorator]
    @property
    def yuan_per_real_hour(self) -> float | None:
        """Cost per **real** GPU hour for this container = pricing × ¥3.84 (4090 → ¥1.68)."""
        tpl = self.sysPodTemplates
        return yuan_per_real_hour(tpl.pricing) if tpl and tpl.pricing else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def real_hours(self) -> float | None:
        """Real card-hours = weighted card-hours / pricing. The platform's "card-hours" are a
        weighted quantity, not time."""
        tpl = self.sysPodTemplates
        if not tpl or not tpl.pricing or not self.expenditure:
            return None
        return self.expenditure / 3600 / tpl.pricing

    @computed_field  # type: ignore[prop-decorator]
    @property
    def spent_yuan(self) -> float | None:
        """Money spent = weighted card-hours × ¥3.84 (equivalent to core-hours × ¥0.048,
        model-independent)."""
        if not self.expenditure:
            return None
        return self.expenditure / 3600 * YUAN_PER_CARD_HOUR


class ContainerInfo(BaseModel):
    Name: str
    Image: str | None = None
    WorkingDir: str | None = None


class UserInfo(BaseModel):
    userId: str | None = None
    name: str | None = None
    roles: list[str] = []
    yuanxi: str | None = None
    ptype: str | None = None
    email: str | None = None


class Quota(BaseModel):
    timeQuotaFormat: str | None = None
    usedTimeFormat: str | None = None
    unUsedTimeFormat: str | None = None


class PodTemplate(SysPodTemplate):
    """A GPU container template that can be created.

    ``icon`` uses ``exclude=True``: the platform supplies a ~8KB base64 PNG data URL, and keeping
    it would make ``model_dump()`` cause ``gpu templates --json`` to spit out 1.8MB of characters
    — pure waste for scripts and agents. Query the platform directly when the image is needed.
    """

    id: int
    enabled: bool = True
    icon: str | None = Field(default=None, exclude=True)


class NotebookDetail(BaseModel):
    """GPU container details (including SSH information)."""

    id: int | None = None
    showName: str | None = None
    namespace: str | None = None
    uuid: str | None = None
    status: str | None = None
    sysPodTemplates: SysPodTemplate | None = None
    plural: str | None = None
    version: str | None = None  # SSH password


class Job(BaseModel):
    """CPU job (gridview_job)."""

    id: int | None = None
    jobId: str | None = None
    name: str | None = None
    showName: str | None = None
    status: str | None = None
    jobProcNum: int | None = None
    queueName: str | None = None
    submitTime: str | None = None
    startTime: str | None = None
    endTime: str | None = None
    project: str | None = None
    account: str | None = None


class Volume(BaseModel):
    """GPU data volume."""

    id: int
    name: str
    namespace: str
    volumeName: str
    storage: int
    phase: str | None = None
    accessModes: str | None = None
    pods: list[str] = []
    createTime: str | None = None


class FileNode(BaseModel):
    """File tree node."""

    Name: str
    IsDir: bool
    Size: str | None = None
    Time: str | None = None
    Permission: str | None = None
    Owner: str | None = None
    Group: str | None = None
    Link: str | None = None

    @property
    def is_dir(self) -> bool:
        return self.IsDir or self.Name.endswith("/")


class FileTree(BaseModel):
    Path: str
    Nodes: list[FileNode] = []


class ShuhpcClient:
    """Wraps the three prefixes: main API / GPU API / file proxy."""

    def __init__(
        self,
        token: str | None = None,
        base: str = DEFAULT_BASE,
        timeout: float = 30.0,
        retries: int = 2,
    ) -> None:
        self.token = token
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.retries = max(0, retries)
        self._opener = urllib.request.build_opener()

    # ------------------------------------------------------------------ #
    # Low-level requests
    # ------------------------------------------------------------------ #
    def request(
        self,
        method: str,
        path: str,
        prefix: str = "api",
        *,
        auth: bool = True,
        params: dict[str, Any] | None = None,
        json: Any = None,
        data: bytes | str | None = None,
        files: dict[str, str] | None = None,
        fields: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Response:
        """Send a request.

        prefix: api -> /api, kubegpu -> /kubegpu/api, go -> /kubegpu/go
        """
        url = f"{self.base}{_PREFIX_PATHS.get(prefix, prefix)}{path}"
        req_headers = dict(BROWSER_HEADERS)
        if headers:
            req_headers.update(headers)
        if auth and self.token:
            req_headers["Authorization"] = self.token

        body: bytes | None = None
        if files or fields:
            body, content_type = _encode_multipart(files or {}, fields or {})
            req_headers["Content-Type"] = content_type
        elif json is not None:
            body = jsonlib.dumps(json).encode()
            req_headers["Content-Type"] = "application/json"
        elif data is not None:
            body = data.encode() if isinstance(data, str) else data
            req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

        if params:
            sep = "&" if urllib.parse.urlparse(url).query else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(params, doseq=True)}"

        req = urllib.request.Request(url, data=body, headers=req_headers, method=method.upper())
        # Only retry idempotent methods: POST/DELETE may mean "create/destroy", and retrying would
        # cause duplicate side effects
        attempts = self.retries + 1 if method.upper() in _IDEMPOTENT else 1
        resp: Response | None = None
        for attempt in range(attempts):
            try:
                with self._opener.open(req, timeout=self.timeout) as raw:
                    resp = Response(
                        status_code=raw.status,
                        content=raw.read(),
                        headers={k.lower(): v for k, v in raw.headers.items()},
                    )
            except urllib.error.HTTPError as exc:
                resp = Response(
                    status_code=exc.code,
                    content=exc.read(),
                    headers={k.lower(): v for k, v in (exc.headers or {}).items()},
                )
                if exc.code not in _RETRY_STATUS or attempt == attempts - 1:
                    break
            except (urllib.error.URLError, OSError, ValueError) as exc:
                if attempt == attempts - 1:
                    raise APIError(
                        f"network request failed: {exc} ({method.upper()} {path})"
                    ) from exc
                resp = None
            if resp is None or resp.status_code not in _RETRY_STATUS:
                break
            # Exponential backoff + jitter, so multiple clients retrying at once don't overwhelm
            # the server
            delay = min(0.5 * (2**attempt), 5.0) * (0.75 + 0.5 * _jitter())
            time.sleep(delay)
        if resp is None:
            raise APIError(f"network request failed: {method.upper()} {path}")

        if resp.status_code in (401, 403):
            raise AuthError(
                f"invalid or missing credentials (HTTP {resp.status_code}); run shuhpc login"
            )
        if resp.status_code >= 400:
            detail = self._error_detail(resp)
            raise APIError(
                f"{method.upper()} {path} failed (HTTP {resp.status_code}): {detail}",
                status_code=resp.status_code,
            )
        return resp

    def get_json(self, method: str, path: str, prefix: str = "api", **kwargs: Any) -> Any:
        resp = self.request(method, path, prefix=prefix, **kwargs)
        if not resp.text.strip():
            return {}
        try:
            return resp.json()
        except ValueError as exc:
            raise APIError(f"response is not valid JSON: {resp.text[:200]}") from exc

    @staticmethod
    def _error_detail(resp: Response) -> str:
        try:
            data = resp.json()
        except ValueError:
            return resp.text[:200]
        return data.get("message") or data.get("error") or str(data)[:200]

    # ------------------------------------------------------------------ #
    # Authentication and user
    # ------------------------------------------------------------------ #
    def get_user_info(self) -> UserInfo:
        return UserInfo.model_validate(self.get_json("GET", "/getUserLoginInfo"))

    def get_quota(self) -> Quota:
        return Quota.model_validate(self.get_json("GET", "/quota"))

    # ------------------------------------------------------------------ #
    # GPU resources
    # ------------------------------------------------------------------ #
    def gpu_usage(self) -> list[GpuUsage]:
        data = self.get_json("GET", "/quota/gpu/usage", prefix="kubegpu", auth=False)
        return [GpuUsage.model_validate(item) for item in data]

    def list_notebooks(
        self,
        status: str | None = None,
        size: int = 100,
        page: int = 0,
        include_finished: bool = True,
    ) -> list[Notebook]:
        """List GPU containers.

        With ``include_finished=False``, filter out finished containers (recorded as Succeeded by
        the platform). Defaults to True: looking up a historical container by ID (e.g.
        ``gpu detail``) still needs to find them; only user-facing lists filter by default.
        """
        params: dict[str, Any] = {"size": size, "page": page}
        if status:
            params["status"] = status
        data = self.get_json("GET", "/pod/notebook", prefix="kubegpu", params=params)
        items = [Notebook.model_validate(item) for item in data.get("content", [])]
        if status is None and not include_finished:
            items = [nb for nb in items if str(nb.status) not in FINISHED_STATUSES]
        return items

    def find_notebook(self, notebook_id: int) -> Notebook | None:
        page = 0
        while True:
            items = self.list_notebooks(page=page)
            for nb in items:
                if nb.id == notebook_id:
                    return nb
            if len(items) < 100:
                return None
            page += 1

    def get_containers(self, namespace: str, pod: str) -> list[ContainerInfo]:
        data = self.get_json(
            "GET",
            "/containers",
            prefix="go",
            params={"namespace": namespace, "podName": pod},
        )
        return [ContainerInfo.model_validate(item) for item in data]

    def resolve_container(
        self,
        notebook_id: int,
        pod_name: str | None = None,
        container_name: str | None = None,
    ) -> tuple[str, str, str, str]:
        """Resolve a container: return (namespace, pod, containerName, description).

        By default the first Pod and first container are used; in multi-Pod/multi-container cases,
        specify pod_name / container_name explicitly to avoid picking the wrong target.
        """
        nb = self.find_notebook(notebook_id)
        if nb is None:
            raise APIError(f"container ID {notebook_id} not found")
        pod_names = [p.podName for p in nb.pods if p.podName]
        if not pod_names:
            raise APIError(f"container {notebook_id} has no available Pod yet (status {nb.status})")
        namespace = nb.namespace or next((p.namespace for p in nb.pods if p.namespace), "")
        if pod_name:
            if pod_name not in pod_names:
                raise NotFoundError(
                    f"no Pod {pod_name} under container {notebook_id} (available: {', '.join(pod_names)})"
                )
            pod = pod_name
        else:
            pod = pod_names[0]
        containers = self.get_containers(namespace, pod)
        if not containers:
            raise APIError("could not retrieve the container list")
        names = [c.Name for c in containers if c.Name]
        if container_name:
            if container_name not in names:
                raise NotFoundError(
                    f"no container {container_name} under Pod {pod} (available: {', '.join(names)})"
                )
            container = container_name
        else:
            container = containers[0].Name
        return namespace, pod, container, f"{nb.showName} (id={notebook_id})"

    # Files inside a container
    def list_container_files(self, notebook_id: int, path: str = "/") -> FileTree:
        namespace, pod, container, _ = self.resolve_container(notebook_id)
        data = self.get_json(
            "GET",
            "/fileTree",
            prefix="go",
            params={
                "path": path,
                "namespace": namespace,
                "podName": pod,
                "containerName": container,
            },
        )
        if not data:
            return FileTree(Path=path, Nodes=[])
        return FileTree.model_validate(data)

    def download_container_file(self, notebook_id: int, path: str, local_file: str) -> None:
        namespace, pod, container, _ = self.resolve_container(notebook_id)
        resp = self.request(
            "GET",
            "/download",
            prefix="go",
            params={
                "path": path,
                "namespace": namespace,
                "podName": pod,
                "containerName": container,
            },
        )
        Path(local_file).write_bytes(resp.content)

    def upload_container_file(self, notebook_id: int, path: str, local_file: str) -> None:
        namespace, pod, container, _ = self.resolve_container(notebook_id)
        self.request(
            "POST",
            "/upload",
            prefix="go",
            files={"file": local_file},
            fields={
                "path": path,
                "namespace": namespace,
                "podName": pod,
                "containerName": container,
            },
        )

    def delete_notebook(self, notebook_id: int) -> None:
        self.request("DELETE", "/pod/notebook", prefix="kubegpu", json={"id": notebook_id})

    def list_templates(self, gpu_model: str | None = None) -> list[PodTemplate]:
        data = self.get_json("GET", "/sys-pod-templates", prefix="kubegpu")
        templates = [PodTemplate.model_validate(item) for item in data]
        if gpu_model:
            templates = [t for t in templates if t.gpuModel == gpu_model]
        return templates

    def get_notebook_detail(self, notebook_id: int) -> NotebookDetail:
        data = self.get_json(
            "GET", "/pod/notebook/details", prefix="kubegpu", params={"id": notebook_id}
        )
        return NotebookDetail.model_validate(data)

    def create_notebook(
        self,
        template_id: int,
        name: str,
        gpu_model: str,
        volume_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "templateId": template_id,
            "attachedVolumeId": volume_ids or [],
            "showName": name,
            "gpuModel": gpu_model,
        }
        return self.get_json("POST", "/pod/notebook", prefix="kubegpu", json=payload)

    def pick_volume(self, volume_ids: list[int] | None = None) -> list[int]:
        """Resolve the volume IDs to mount when creating a container.

        The platform requires ``attachedVolumeId`` to be non-empty (otherwise it reports a
        "select a volume" error). When not specified explicitly, pick automatically: prefer
        volumes not mounted by any container, otherwise take the one with the fewest mounts.

        A non-empty ``volume_ids`` is returned as-is.
        """
        if volume_ids:
            return volume_ids
        volumes = self.list_volumes()
        if not volumes:
            raise APIError(
                "No volumes available: creating a container requires mounting a volume, but this "
                "account's volume list is empty. The platform does not expose a create-volume "
                "endpoint (POST /kubegpu/api/volume returns 'Request method POST not supported'); "
                "an administrator must create one in the web UI under 'GPU volume management' and "
                "then you can specify it with --volume."
            )
        idle = [v for v in volumes if not v.pods]
        pool = idle or volumes
        chosen = min(pool, key=lambda v: (len(v.pods), -v.storage))
        return [chosen.id]

    def add_port(self, notebook_id: int, target_port: int) -> dict[str, Any]:
        return self.get_json(
            "POST",
            "/ports",
            prefix="kubegpu",
            json={"notebookId": notebook_id, "targetPort": target_port},
        )

    def delete_port(self, node_port_id: int) -> None:
        self.request("DELETE", "/ports", prefix="kubegpu", json={"nodePortId": node_port_id})

    # ------------------------------------------------------------------ #
    # CPU jobs
    # ------------------------------------------------------------------ #
    def list_jobs(
        self,
        statuses: list[str] | None = None,
        size: int = 100,
        page: int = 0,
    ) -> list[Job]:
        params: dict[str, Any] = {"size": size, "page": page}
        if statuses:
            params["jobStatusIn"] = statuses
        data = self.get_json("GET", "/gridview_job", prefix="api", params=params)
        return [Job.model_validate(item) for item in data.get("content", [])]

    def job_action(self, action: str, job_id: str) -> None:
        self.request("POST", f"/gridview_job/{action}", json={"jobId": job_id})

    def cancel_job(self, job_id: str) -> None:
        self.job_action("cancel", job_id)

    def suspend_job(self, job_id: str) -> None:
        self.job_action("suspend", job_id)

    def resume_job(self, job_id: str) -> None:
        self.job_action("resume", job_id)

    # ------------------------------------------------------------------ #
    # Volumes and files
    # ------------------------------------------------------------------ #
    def list_volumes(self, size: int = 100, page: int = 0) -> list[Volume]:
        data = self.get_json(
            "GET", "/volume", prefix="kubegpu", params={"size": size, "page": page}
        )
        return [Volume.model_validate(item) for item in data.get("content", [])]

    def find_volume(self, volume_id: int) -> Volume | None:
        page = 0
        while True:
            items = self.list_volumes(page=page)
            for v in items:
                if v.id == volume_id:
                    return v
            if len(items) < 100:
                return None
            page += 1

    def list_pv_files(self, volume_id: int, path: str = "/") -> FileTree:
        volume = self.find_volume(volume_id)
        if volume is None:
            raise APIError(f"volume ID {volume_id} not found")
        data = self.get_json(
            "GET",
            "/pv/fileTree",
            prefix="go",
            params={
                "name": volume.name,
                "namespace": volume.namespace,
                "volumeName": volume.volumeName,
                "path": path,
            },
        )
        if not data:
            return FileTree(Path=path, Nodes=[])
        return FileTree.model_validate(data)

    def resolve_volume_target(self, volume_id: int) -> tuple[str, str, str, str]:
        """Resolve the read/write target for a volume, returning (namespace, pod, container, mount
        path inside the container).

        The platform's ``/pv/*`` upload/download endpoints are broken server-side (they always
        look for a nonexistent ``nfs-pod`` and return HTTP 500), so volume reads/writes always go
        through the container-scoped ``/kubegpu/go/{upload,download}`` — the same path the FUSE
        channel uses.
        """
        volume = self.find_volume(volume_id)
        if volume is None:
            raise NotFoundError(f"volume ID {volume_id} not found")
        if not volume.pods:
            raise APIError(f"volume {volume_id} has no mounted Pod")
        pod = volume.pods[0]
        containers = self.get_containers(volume.namespace, pod)
        if not containers:
            raise APIError(f"Pod {pod} has no available container")
        container = containers[0]
        home = container.WorkingDir or DEFAULT_VOLUME_HOME
        return volume.namespace, pod, container.Name, home

    def upload_pv_file(self, volume_id: int, path: str, local_file: str) -> None:
        """Upload to a data volume.

        ``path`` is the **target directory**; the filename is taken from the local file — that's
        the semantics of the platform's endpoint.
        """
        namespace, pod, container, home = self.resolve_volume_target(volume_id)
        self.request(
            "POST",
            "/upload",
            prefix="go",
            files={"file": local_file},
            fields={
                "path": volume_path(home, path),
                "namespace": namespace,
                "podName": pod,
                "containerName": container,
            },
        )

    def download_pv_file(self, volume_id: int, path: str, local_file: str) -> None:
        namespace, pod, container, home = self.resolve_volume_target(volume_id)
        resp = self.request(
            "GET",
            "/download",
            prefix="go",
            params={
                "path": volume_path(home, path),
                "namespace": namespace,
                "podName": pod,
                "containerName": container,
            },
        )
        Path(local_file).write_bytes(resp.content)

    # ------------------------------------------------------------------ #
    # Session management
    # ------------------------------------------------------------------ #
    def close(self) -> None:
        self._opener.close()

    def __enter__(self) -> ShuhpcClient:  # noqa: PYI034
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
