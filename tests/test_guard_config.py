"""The free-tier guard's limits file: what is accepted, and what stops the server from starting."""
from pathlib import Path

import pytest

from app.core.config import settings
from app.services import guard

TEMPLATE = Path(__file__).resolve().parents[1] / "config" / "backend-limits.example.toml"

GOOD = """
unlisted_providers = "refuse"

[backends.r2]
stored_bytes = { limit = 1000, margin = 100 }
write_ops_per_month = { limit = 50, margin = 5 }
read_ops_per_month = { limit = 500, margin = 50 }

[backends.b2]
stored_bytes = { limit = 1000, margin = 100 }
write_ops_per_month = "unlimited"
read_ops_per_month = "unlimited"
"""


def write(tmp_path, text, name="limits.toml"):
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def test_a_cap_is_the_limit_minus_the_margin(tmp_path):
    config = guard.load_config(write(tmp_path, GOOD))
    assert config.refuse_unlisted is True
    assert config.backends["r2"].stored_bytes.cap == 900
    assert config.backends["r2"].write_ops.cap == 45
    assert config.backends["r2"].read_ops.cap == 450
    assert config.backends["b2"].write_ops is None


@pytest.mark.parametrize(("old", "new", "message"), [
    ('unlisted_providers = "refuse"', "", "unlisted_providers"),
    ('unlisted_providers = "refuse"', 'unlisted_providers = "maybe"', "unlisted_providers"),
    ("limit = 1000, margin = 100", "limit = 1000, margin = 0", "margin"),
    ("limit = 1000, margin = 100", "limit = 1000, margin = 1000", "margin"),
    ("limit = 1000, margin = 100", "limit = 1000", "margin"),
    ("limit = 1000, margin = 100", 'limit = "CHANGE_ME", margin = 100', "limit"),
    ("limit = 1000, margin = 100", "limit = 1000.5, margin = 100", "limit"),
    ("limit = 1000, margin = 100", "limit = true, margin = 1", "limit"),
    ("limit = 50, margin = 5", "limit = 50, margin = 5, extra = 1", "write_ops_per_month"),
    ('write_ops_per_month = "unlimited"', "", "write_ops_per_month"),
    ('write_ops_per_month = "unlimited"', 'write_ops_per_month = "none"', "write_ops_per_month"),
    ("[backends.b2]", "[backends.dropbox]", "dropbox"),
    ('write_ops_per_month = "unlimited"', 'write_ops_per_month = "unlimited"\nwrite_opps = 1', "write_opps"),
])
def test_a_wrong_file_is_refused_with_the_field_named(tmp_path, old, new, message):
    assert old in GOOD
    with pytest.raises(ValueError, match=message):
        guard.load_config(write(tmp_path, GOOD.replace(old, new, 1)))


def test_a_missing_file_is_refused(tmp_path):
    with pytest.raises(ValueError, match="BACKEND_LIMITS_FILE"):
        guard.load_config(str(tmp_path / "absent.toml"))


def test_no_file_means_no_guard(monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_LIMITS_FILE", "")
    assert guard.current_config() is None


def test_startup_refuses_a_broken_limits_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "a" * 40)
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", "b" * 40)
    monkeypatch.setattr(settings, "BACKEND_LIMITS_FILE", write(tmp_path, "nonsense ="))
    with pytest.raises(ValueError):
        settings.assert_safe()


def test_the_template_does_not_load_until_its_placeholders_are_replaced(tmp_path):
    with pytest.raises(ValueError, match="CHANGE_ME|limit"):
        guard.load_config(str(TEMPLATE))
    filled = TEMPLATE.read_text().replace('"CHANGE_ME_LIMIT"', "1000").replace('"CHANGE_ME_MARGIN"', "100")
    config = guard.load_config(write(tmp_path, filled))
    assert set(config.backends) == {"r2", "b2"}
    assert config.refuse_unlisted is True


def test_the_template_dates_its_figures_and_warns_that_they_change():
    text = TEMPLATE.read_text()
    for statement in (
        "2026-12-01", "Providers change their limits", "estimate",
        "developers.cloudflare.com/r2/pricing", "backblaze.com/cloud-storage/transaction-pricing",
        "10 GB-month", "1 million", "10 million", "10 GB",
    ):
        assert statement in text, statement


def test_the_accounts_behind_two_connections_decide_whether_they_share_counters():
    one = {"aws_access_key_id": "K1", "aws_secret_access_key": "s1", "account_id": "A" * 32}
    same_r2_account = {"aws_access_key_id": "K2", "aws_secret_access_key": "s2", "account_id": "a" * 32}
    assert guard.backend_key("r2", one) == guard.backend_key("r2", same_r2_account)
    assert guard.backend_key("b2", one) != guard.backend_key("b2", same_r2_account)
    # A rotated secret is the same account.
    assert guard.backend_key("aws", one) == guard.backend_key("aws", {**one, "aws_secret_access_key": "new"})
    assert guard.backend_key("aws", one) != guard.backend_key("r2", one)
    assert "K1" not in guard.backend_key("aws", one)
