from pathlib import Path
import re
from unittest.mock import MagicMock

from bot import flask_app, run_flask

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_deploy_workflow_exposes_external_port_5000():
    content = (REPO_ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    assert re.search(r"-p\s+5000:5000\b", content), (
        "deploy.yml must publish port 5000 externally (-p 5000:5000) for legacy health checks and CI/CD webhooks"
    )
    assert "127.0.0.1:5000:5000" not in content, (
        "Binding port 5000 to 127.0.0.1 breaks external :5000 health checks and webhook callers"
    )


def test_docker_compose_exposes_external_port_5000_and_healthcheck():
    content = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert re.search(r'["\']?5000:5000["\']?', content)
    assert "127.0.0.1:5000:5000" not in content
    assert "http://localhost:5000/" in content


def test_dockerfile_exposes_port_5000_and_healthcheck():
    content = (REPO_ROOT / "bot.Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^\s*EXPOSE\s+5000\b", content, re.MULTILINE)
    assert "HEALTHCHECK" in content
    assert "http://localhost:5000/" in content


def test_deploy_workflow_verifies_external_endpoints_after_deploy():
    content = (REPO_ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    assert "Verify deployed endpoints" in content
    assert ":5000/health" in content
    assert "/ready" in content
    assert "/webhook/report/" in content


def test_flask_binds_all_interfaces_for_docker_and_caddy(monkeypatch):
    monkeypatch.delenv("PORT", raising=False)
    run_mock = MagicMock()
    monkeypatch.setattr(flask_app, "run", run_mock)

    run_flask()

    assert run_mock.called
    assert run_mock.call_args.kwargs["host"] == "0.0.0.0"
    assert run_mock.call_args.kwargs["port"] == 5000
