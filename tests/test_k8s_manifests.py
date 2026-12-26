"""Static checks for deploy/k8s.

Full rendering and schema validation run in CI (kustomize + kubeconform) and the
kind job deploys for real; these tests catch drift between the manifests and the
code/config they depend on, without needing any Kubernetes tooling.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from fastapi.routing import APIRoute

from pulsewatch.api import create_app
from pulsewatch.config import Settings, load_targets

ROOT = Path(__file__).resolve().parent.parent
K8S = ROOT / "deploy" / "k8s"
BASE = K8S / "base"
MONITORING = K8S / "monitoring"
OVERLAY = K8S / "overlays" / "kind"
PROM_CONFIG = ROOT / "deploy" / "prometheus" / "prometheus.yml"
PROM_K8S_CONFIG = ROOT / "deploy" / "prometheus" / "prometheus-k8s.yml"
MULTI = K8S / "overlays" / "multi-region"
CLUSTER_SCOPED = {"Namespace", "ClusterRole", "ClusterRoleBinding"}
GRAFANA_DATASOURCE = ROOT / "deploy" / "grafana" / "provisioning" / "datasources" / "prometheus.yml"


def _docs(path: Path) -> list[dict]:
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


def _find(kind: str, name: str) -> dict:
    for path in [*BASE.glob("*.yaml"), *MONITORING.glob("*.yaml")]:
        for doc in _docs(path):
            if doc.get("kind") == kind and doc["metadata"]["name"] == name:
                return doc
    raise AssertionError(f"{kind}/{name} not found")


def _container(deployment: dict) -> dict:
    [c] = deployment["spec"]["template"]["spec"]["containers"]
    return c


def _env(container: dict) -> dict[str, str]:
    return {e["name"]: e["value"] for e in container.get("env", [])}


def test_in_cluster_targets_file_is_valid():
    assert load_targets(BASE / "targets.yaml")


def test_pulsewatch_container_matches_app_settings(tmp_path):
    c = _container(_find("Deployment", "pulsewatch"))
    env = _env(c)
    # Every PULSEWATCH_* var must be a real setting, or it is silently ignored.
    known = {f"PULSEWATCH_{name.upper()}" for name in Settings.model_fields}
    unknown = {k for k in env if k.startswith("PULSEWATCH_")} - known
    assert not unknown, f"unknown settings in deployment env: {unknown}"

    assert c["ports"][0]["containerPort"] == Settings().port
    mounts = {m["name"]: m["mountPath"] for m in c["volumeMounts"]}
    assert env["PULSEWATCH_TARGETS_FILE"].startswith(mounts["targets"] + "/")
    assert env["PULSEWATCH_DB_PATH"].startswith(mounts["data"] + "/")

    # Probe path must exist in the app.
    app = create_app(
        Settings(db_path=tmp_path / "x.db", scheduler_enabled=False),
        targets=load_targets(BASE / "targets.yaml"),
    )
    routes = {r.path for r in app.routes if isinstance(r, APIRoute)}
    for probe in ("startupProbe", "readinessProbe", "livenessProbe"):
        assert c[probe]["httpGet"]["path"] in routes


def test_settings_reject_injected_service_env(monkeypatch):
    """Documents why enableServiceLinks must stay false: Kubernetes would inject this."""
    from pydantic import ValidationError

    monkeypatch.setenv("PULSEWATCH_PORT", "tcp://10.96.0.10:8000")
    with pytest.raises(ValidationError):
        Settings()


def test_pulsewatch_runs_as_dockerfile_user():
    dockerfile = (ROOT / "Dockerfile").read_text()
    pod = _find("Deployment", "pulsewatch")["spec"]["template"]["spec"]
    assert f"--uid {pod['securityContext']['runAsUser']}" in dockerfile


def test_single_writer_for_sqlite():
    spec = _find("Deployment", "pulsewatch")["spec"]
    assert spec["replicas"] == 1
    assert spec["strategy"]["type"] == "Recreate"


@pytest.mark.parametrize(
    "name", ["pulsewatch", "prometheus", "grafana", "alertmanager", "alert-sink", "dashboard"]
)
def test_containers_are_hardened(name):
    dep = _find("Deployment", name)
    pod = dep["spec"]["template"]["spec"]
    c = _container(dep)
    assert pod["securityContext"]["runAsNonRoot"] is True
    # Only Prometheus gets an API token, for pod discovery.
    assert pod["automountServiceAccountToken"] is (name == "prometheus")
    # Service env injection would set PULSEWATCH_PORT=tcp://... and crash Settings().
    assert pod["enableServiceLinks"] is False
    assert c["securityContext"]["allowPrivilegeEscalation"] is False
    assert c["securityContext"]["readOnlyRootFilesystem"] is True
    assert c["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert "memory" in c["resources"]["limits"]
    assert "readinessProbe" in c


def test_services_match_shared_config_hostnames():
    """The compose scrape target and the Grafana datasource URL are hostnames; in k8s they
    resolve to these Services, so names and ports must line up."""
    prom = yaml.safe_load(PROM_CONFIG.read_text())
    [scrape_target] = prom["scrape_configs"][0]["static_configs"][0]["targets"]
    host, port = scrape_target.split(":")
    svc = _find("Service", host)
    assert svc["spec"]["ports"][0]["port"] == int(port)

    ds = yaml.safe_load(GRAFANA_DATASOURCE.read_text())["datasources"][0]
    host, port = ds["url"].removeprefix("http://").split(":")
    assert _find("Service", host)["spec"]["ports"][0]["port"] == int(port)


def test_images_pinned_like_compose():
    # Dependabot bumps docker-compose.yml only; the manifests and CI must follow on its branch.
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    ci_env = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["env"]
    stale = [
        f"{name}: {where} has {got}, docker-compose.yml has {compose[name]['image']}"
        for name in ("prometheus", "grafana", "alertmanager")
        for where, got in (
            (f"deploy/k8s/monitoring/{name}.yaml", _container(_find("Deployment", name))["image"]),
            ("ci.yml env", ci_env.get(f"{name.upper()}_IMAGE", compose[name]["image"])),
        )
        if got != compose[name]["image"]
    ]
    assert not stale, "run `make sync-images` and commit:\n" + "\n".join(stale)


def test_overlay_pins_local_image():
    k = yaml.safe_load((OVERLAY / "kustomization.yaml").read_text())
    [img] = k["images"]
    # The alert sink and the dashboard run from the same locally built image as the agents.
    for name in ("pulsewatch", "alert-sink", "dashboard"):
        assert img["name"] == _container(_find("Deployment", name))["image"]
        assert _container(_find("Deployment", name))["imagePullPolicy"] == "IfNotPresent"
    multi = yaml.safe_load((MULTI / "monitoring" / "kustomization.yaml").read_text())
    assert multi["images"] == k["images"]


@pytest.mark.parametrize(
    ("name", "module"), [("alert-sink", "alertsink"), ("dashboard", "dashboard")]
)
def test_image_tools_run_as_dockerfile_user_and_entry_point(name, module):
    dockerfile = (ROOT / "Dockerfile").read_text()
    pyproject = (ROOT / "pyproject.toml").read_text()
    dep = _find("Deployment", name)
    pod = dep["spec"]["template"]["spec"]
    assert f"--uid {pod['securityContext']['runAsUser']}" in dockerfile
    [cmd] = _container(dep)["command"]
    assert f'{cmd} = "pulsewatch.{module}:run"' in pyproject


@pytest.mark.skipif(
    not (shutil.which("kustomize") or shutil.which("kubectl")), reason="no kustomize/kubectl"
)
def test_overlay_renders():
    cmd = ["kustomize", "build"] if shutil.which("kustomize") else ["kubectl", "kustomize"]
    out = subprocess.run([*cmd, str(OVERLAY)], check=True, capture_output=True, text=True).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    workloads = {d["metadata"]["name"] for d in docs if d["kind"] == "Deployment"}
    assert workloads == {
        "pulsewatch",
        "prometheus",
        "grafana",
        "alertmanager",
        "alert-sink",
        "dashboard",
    }
    assert all(
        d["metadata"].get("namespace") == "pulsewatch"
        for d in docs
        if d["kind"] not in CLUSTER_SCOPED
    )


def _kustomize() -> list[str] | None:
    if shutil.which("kustomize"):
        return ["kustomize", "build"]
    if shutil.which("kubectl"):
        return ["kubectl", "kustomize"]
    return None


def test_k8s_service_discovery_matches_pod_template():
    sd = yaml.safe_load(PROM_K8S_CONFIG.read_text())["scrape_configs"][0]
    [selector] = sd["kubernetes_sd_configs"][0]["selectors"]
    key, value = selector["label"].split("=")
    template = _find("Deployment", "pulsewatch")["spec"]["template"]
    assert template["metadata"]["labels"][key] == value
    ann = template["metadata"]["annotations"]
    assert ann["prometheus.io/scrape"] == "true"
    assert (
        int(ann["prometheus.io/port"])
        == _container(_find("Deployment", "pulsewatch"))["ports"][0]["containerPort"]
    )
    assert sd["job_name"] == "pulsewatch"  # dashboard and CI query up{job="pulsewatch"}


def test_prometheus_rbac_is_read_only():
    docs = _docs(MONITORING / "prometheus-rbac.yaml")
    [role] = [d for d in docs if d["kind"] == "ClusterRole"]
    for rule in role["rules"]:
        assert set(rule["verbs"]) <= {"get", "list", "watch"}
        assert "secrets" not in rule["resources"]
    pod = _find("Deployment", "prometheus")["spec"]["template"]["spec"]
    [sa] = [d for d in docs if d["kind"] == "ServiceAccount"]
    assert pod["serviceAccountName"] == sa["metadata"]["name"]


@pytest.mark.skipif(_kustomize() is None, reason="no kustomize/kubectl")
def test_multi_region_overlay():
    kustomize = _kustomize()
    assert kustomize is not None  # skipif above
    out = subprocess.run(
        [*kustomize, str(MULTI)], check=True, capture_output=True, text=True
    ).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    agents = [
        d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "pulsewatch"
    ]
    regions = {_env(_container(d))["PULSEWATCH_REGION"] for d in agents}
    namespaces = {d["metadata"]["namespace"] for d in agents}
    assert len(agents) >= 2
    assert len(regions) == len(agents), "each agent needs a distinct region"
    assert len(namespaces) == len(agents), "one namespace per region"
    assert "pulsewatch" not in namespaces  # monitoring namespace stays separate

    monitoring = [
        d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] != "pulsewatch"
    ]
    assert {d["metadata"]["namespace"] for d in monitoring} == {"pulsewatch"}
    [binding] = [d for d in docs if d["kind"] == "ClusterRoleBinding"]
    assert binding["subjects"][0]["namespace"] == "pulsewatch"


def test_prometheus_tsdb_is_on_a_pvc_with_a_size_cap():
    dep = _find("Deployment", "prometheus")
    spec = dep["spec"]["template"]["spec"]
    data = next(v for v in spec["volumes"] if v["name"] == "data")
    assert "emptyDir" not in data
    pvc = _find("PersistentVolumeClaim", data["persistentVolumeClaim"]["claimName"])
    assert pvc["spec"]["accessModes"] == ["ReadWriteOnce"]
    # One writer on a ReadWriteOnce volume: never two pods at once.
    assert dep["spec"]["replicas"] == 1
    assert dep["spec"]["strategy"]["type"] == "Recreate"
    args = _container(dep)["args"]
    assert "--storage.tsdb.path=/prometheus" in args
    mounts = {m["name"]: m["mountPath"] for m in _container(dep)["volumeMounts"]}
    assert mounts["data"] == "/prometheus"
    # Retention by size stays below the volume, so a full disk drops old blocks, not writes.
    [size] = [a.split("=", 1)[1] for a in args if a.startswith("--storage.tsdb.retention.size=")]
    assert size.endswith("MB")
    gib = int(pvc["spec"]["resources"]["requests"]["storage"].removesuffix("Gi"))
    assert int(size.removesuffix("MB")) < gib * 1024
    # Compose keeps the same retention and its own named volume.
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    prom = compose["services"]["prometheus"]
    assert [a for a in prom["command"] if a.startswith("--storage.tsdb.retention")] == [
        a for a in args if a.startswith("--storage.tsdb.retention")
    ]
    assert "prometheus-data:/prometheus" in prom["volumes"]
    assert "prometheus-data" in compose["volumes"]


def test_ci_proves_slo_history_survives_a_prometheus_restart():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    steps = [s.get("run", "") for s in ci["jobs"]["kind"]["steps"]]
    [run] = [r for r in steps if "history-check" in r]
    order = [
        "history-save 'pulsewatch:slo_error_ratio:5m'",
        "rollout restart deployment/prometheus",
        "rollout status deployment/prometheus",
        "history-check",
    ]
    assert [run.index(x) for x in order] == sorted(run.index(x) for x in order)
    rules = (ROOT / "deploy" / "prometheus" / "rules.yml").read_text()
    assert "record: pulsewatch:slo_error_ratio:5m" in rules
