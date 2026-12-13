"""Client data models and URL construction tests (no network access)."""

from __future__ import annotations

from shuhpc.client import (
    _PREFIX_PATHS,
    GpuUsage,
    Notebook,
    ShuhpcClient,
    SysPodTemplate,
    volume_path,
)


def test_prefix_paths():
    assert _PREFIX_PATHS["api"] == "/api"
    assert _PREFIX_PATHS["kubegpu"] == "/kubegpu/api"
    assert _PREFIX_PATHS["go"] == "/kubegpu/go"


def test_request_url_building():
    client = ShuhpcClient()
    assert f"{client.base}{_PREFIX_PATHS['kubegpu']}/quota/gpu/usage" == (
        "https://hpc5000.shu.edu.cn/kubegpu/api/quota/gpu/usage"
    )
    assert f"{client.base}{_PREFIX_PATHS['api']}/quota" == ("https://hpc5000.shu.edu.cn/api/quota")


def test_gpu_usage_model():
    item = GpuUsage.model_validate({"gpuModel": "A100", "total": 52, "allocated": 28, "free": 24})
    assert item.gpuModel == "A100"
    assert item.free == 24


def test_notebook_model_with_float_pricing():
    nb = Notebook.model_validate(
        {
            "id": 42502,
            "showName": "22",
            "status": "Running",
            "namespace": "shu-ai",
            "sysPodTemplates": SysPodTemplate(
                name="PyTorch",
                cpu=4,
                gpu=1,
                memory="40Gi",
                pricing=0.4375,
            ),
            "pods": [{"namespace": "shu-ai", "podName": "pod-0"}],
        }
    )
    assert nb.id == 42502
    assert nb.sysPodTemplates.pricing == 0.4375
    assert nb.pods[0].podName == "pod-0"


def test_notebook_model_missing_pricing():
    nb = Notebook.model_validate(
        {
            "id": 1,
            "showName": "x",
            "status": "Running",
            "namespace": "ns",
            "sysPodTemplates": SysPodTemplate(name="x", cpu=1, gpu=1, memory="1Gi"),
            "pods": [],
        }
    )
    assert nb.sysPodTemplates.pricing is None


def test_pod_template_model():
    from shuhpc.client import PodTemplate

    tpl = PodTemplate.model_validate(
        {
            "id": 60,
            "name": "PyTorch",
            "gpuModel": "4090",
            "gpu": 1,
            "cpu": 4,
            "memory": "40Gi",
            "pricing": 0.4375,
            "enabled": True,
        }
    )
    assert tpl.id == 60
    assert tpl.enabled is True
    assert tpl.gpuModel == "4090"


def test_job_model():
    from shuhpc.client import Job

    job = Job.model_validate(
        {
            "jobId": "12345",
            "name": "test-job",
            "status": "statR",
            "jobProcNum": 8,
            "queueName": "queue1",
            "submitTime": "2026-10-01 00:00:00",
        }
    )
    assert job.jobId == "12345"
    assert job.status == "statR"
    assert job.queueName == "queue1"


def test_volume_model():
    from shuhpc.client import Volume

    vol = Volume.model_validate(
        {
            "id": 4478,
            "name": "vol-1",
            "namespace": "shu-ai",
            "volumeName": "pvc-abc",
            "storage": 50,
            "phase": "Bound",
            "pods": ["pod-0"],
        }
    )
    assert vol.id == 4478
    assert vol.storage == 50
    assert vol.pods == ["pod-0"]


def test_file_tree_model():
    from shuhpc.client import FileTree

    tree = FileTree.model_validate(
        {
            "Path": "/",
            "Nodes": [
                {"Name": "bin/", "IsDir": True},
                {
                    "Name": "a.txt",
                    "IsDir": False,
                    "Size": "10",
                    "Time": "Apr 1",
                    "Permission": "-rw-r--r--",
                },
            ],
        }
    )
    assert tree.Nodes[0].is_dir is True
    assert tree.Nodes[1].is_dir is False


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.status_code = 200


def test_get_json_tolerates_empty_body():
    from shuhpc.client import ShuhpcClient

    client = ShuhpcClient(token="t")
    client.request = lambda *a, **k: _FakeResponse("")  # type: ignore[method-assign]
    assert client.get_json("POST", "/pod/notebook", prefix="kubegpu") == {}


def test_pick_volume_prefers_idle(monkeypatch):
    from shuhpc.client import ShuhpcClient, Volume

    client = ShuhpcClient(token="t")
    volumes = [
        Volume(id=1, name="busy", namespace="ns", volumeName="p1", storage=50, pods=["a"]),
        Volume(id=2, name="idle", namespace="ns", volumeName="p2", storage=50, pods=[]),
    ]
    monkeypatch.setattr(client, "list_volumes", lambda *a, **k: volumes)
    assert client.pick_volume() == [2]
    assert client.pick_volume([9]) == [9]


def test_pick_volume_falls_back_to_least_mounted(monkeypatch):
    from shuhpc.client import ShuhpcClient, Volume

    client = ShuhpcClient(token="t")
    volumes = [
        Volume(id=1, name="a", namespace="ns", volumeName="p1", storage=50, pods=["x", "y"]),
        Volume(id=2, name="b", namespace="ns", volumeName="p2", storage=50, pods=["x"]),
    ]
    monkeypatch.setattr(client, "list_volumes", lambda *a, **k: volumes)
    assert client.pick_volume() == [2]


def test_pick_volume_raises_when_empty(monkeypatch):
    import pytest

    from shuhpc.client import ShuhpcClient
    from shuhpc.errors import APIError

    client = ShuhpcClient(token="t")
    monkeypatch.setattr(client, "list_volumes", lambda *a, **k: [])
    with pytest.raises(APIError, match="No volumes available"):
        client.pick_volume()


def test_probe_ssh_detects_banner(monkeypatch):
    import socket

    from shuhpc import cli

    class FakeSock:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload

        def settimeout(self, _t: float) -> None:
            pass

        def recv(self, _n: int) -> bytes:
            return self.payload

        def __enter__(self):
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    monkeypatch.setattr(
        socket, "create_connection", lambda *a, **k: FakeSock(b"SSH-2.0-OpenSSH_10.3\r\n")
    )
    ok, banner = cli._probe_ssh("1.2.3.4", 8100)
    assert ok is True
    assert banner == "SSH-2.0-OpenSSH_10.3"


def test_probe_ssh_handles_refused(monkeypatch):
    import socket

    from shuhpc import cli

    def boom(*_a: object, **_k: object) -> None:
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(socket, "create_connection", boom)
    ok, detail = cli._probe_ssh("1.2.3.4", 8080)
    assert ok is False
    assert "ConnectionRefusedError" in detail


class TestVolumePath:
    """Path normalization: accept both in-volume relative paths and absolute container paths,
    and never produce a doubled prefix."""

    HOME = "/home/jovyan"

    def test_relative_path_mounts_at_volume_root(self) -> None:
        assert volume_path(self.HOME, "/datasets") == "/home/jovyan/datasets"

    def test_absolute_container_path_is_preserved(self) -> None:
        assert volume_path(self.HOME, "/home/jovyan/datasets") == "/home/jovyan/datasets"

    def test_volume_root_itself(self) -> None:
        assert volume_path(self.HOME, "/") == "/home/jovyan"

    def test_no_double_prefix(self) -> None:
        # A real bug in the past: /home/jovyan + /home/jovyan/x -> /home/jovyan/home/jovyan/x
        assert "jovyan/jovyan" not in volume_path(self.HOME, self.HOME + "/a/b")

    def test_without_leading_slash(self) -> None:
        assert volume_path(self.HOME, "datasets/a") == "/home/jovyan/datasets/a"

    def test_other_mount_points(self) -> None:
        assert volume_path("/data", "/a/b") == "/data/a/b"


class TestFinishedContainerFilter:
    """The platform marks destroyed containers as Succeeded and keeps those records around;
    they must be filtered out by default."""

    @staticmethod
    def _client(monkeypatch, statuses):
        client = ShuhpcClient(token="t")
        monkeypatch.setattr(
            client,
            "get_json",
            lambda *a, **k: {
                "content": [
                    {"id": i, "status": s, "showName": f"c{i}", "namespace": "shu-ai"}
                    for i, s in enumerate(statuses)
                ]
            },
        )
        return client

    def test_finished_containers_are_kept_by_default(self, monkeypatch) -> None:
        # include_finished defaults to True: looking up a historical container by ID must find it
        client = self._client(monkeypatch, ["Running", "Succeeded"])
        assert len(client.list_notebooks()) == 2

    def test_can_filter_out_finished_containers(self, monkeypatch) -> None:
        client = self._client(monkeypatch, ["Running", "Succeeded", "Running", "Succeeded"])
        items = client.list_notebooks(include_finished=False)
        assert [i.status for i in items] == ["Running", "Running"]

    def test_no_filtering_when_status_is_explicit(self, monkeypatch) -> None:
        # --status Succeeded means we want to see those records; the client must not add its own
        # filter on top
        client = self._client(monkeypatch, ["Running", "Succeeded"])
        items = client.list_notebooks(status="Succeeded", include_finished=False)
        assert len(items) == 2

    def test_unknown_statuses_are_not_dropped(self, monkeypatch) -> None:
        client = self._client(monkeypatch, ["Running", "Pending", "Creating"])
        items = client.list_notebooks(include_finished=False)
        assert len(items) == 3


# ---------------------------------------------------------------------- #
# Expired / invalid credentials surface as AuthError with a relogin hint
# ---------------------------------------------------------------------- #
def test_401_and_403_map_to_auth_error_with_login_hint(monkeypatch):
    import io
    import urllib.error

    import pytest

    from shuhpc.client import ShuhpcClient
    from shuhpc.errors import AuthError

    for status in (401, 403):
        client = ShuhpcClient(token="fake-token-under-test")

        def reject(*_a: object, code: int = status, **_k: object) -> None:
            raise urllib.error.HTTPError(
                "https://example.test", code, "denied", {}, io.BytesIO(b"denied")
            )

        monkeypatch.setattr(client._opener, "open", reject)
        with pytest.raises(AuthError, match="run shuhpc login"):
            client.request("GET", "/quota")
        client.close()
