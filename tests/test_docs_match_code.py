"""The README must not drift from the code again, and CI must lint."""
import re
from pathlib import Path

from fastapi.routing import APIRoute

from app.main import app

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_the_api_reference_lists_exactly_the_real_routes():
    block = README.split("## 📡 API Reference", 1)[1].split("```", 2)[1]
    documented = set(re.findall(r"^\s+(GET|POST|PUT|PATCH|DELETE)\s+(/api/v1/\S+)", block, re.M))
    real = {(method, route.path) for route in app.routes if isinstance(route, APIRoute)
            and route.path.startswith("/api/v1/") for method in route.methods}
    assert documented == real, f"missing {sorted(real - documented)}; not real {sorted(documented - real)}"


def test_claims_the_code_does_not_back_are_gone():
    lowered = README.lower()
    # Statements of fact about the code only; how the product is described is the team's business.
    for claim in ("hashicorp vault", "no admin keys ever accepted", "one account per provider enforced",
                  "nightly quota polling", "deploy on push", "contributing.md", "/files/{id}/confirm"):
        assert claim not in lowered, claim


def test_the_readme_says_how_credentials_are_stored_and_what_is_not_checked():
    for statement in ("encrypted with AES-256-GCM in the application database",
                      "does not check what a key is allowed to do",
                      "does not limit you to one account per provider",
                      "estimates"):
        assert statement in README, statement


def test_ci_runs_the_backend_lint():
    workflow = (ROOT / ".github/workflows/verify-and-publish.yml").read_text(encoding="utf-8")
    assert "uvx ruff@0.15.0 check ." in workflow
    assert "[tool.ruff]" in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
