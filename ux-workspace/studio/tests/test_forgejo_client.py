"""Tests for the Forgejo client, the app.ini template and the bootstrap script (T-B04).

Fast and offline: the client runs against the fake Forgejo; app.ini and bootstrap.sh are read as
files. The same settings are asserted again against the *rendered* config of the running pinned
image in ``test_forgejo_integration.py``.
"""

from __future__ import annotations

import configparser
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

STUDIO = Path(__file__).resolve().parents[1]
for _p in (STUDIO / "projects", Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from fake_forgejo import FORGE_TOKEN, FakeForgejo
from forge_client import ForgeClient, ForgeConfig, ForgeError, ForgeUnavailable

FORGEJO_DIR = STUDIO / "forgejo"
APP_INI = FORGEJO_DIR / "app.ini"
BOOTSTRAP = FORGEJO_DIR / "bootstrap.sh"

# (section, key, value) that must hold in the rendered app.ini (research R10, contracts §10).
REQUIRED_SETTINGS = (
    ("security", "INSTALL_LOCK", "true"),
    ("security", "DISABLE_WEBHOOKS", "true"),
    ("security", "DISABLE_GIT_HOOKS", "true"),
    ("server", "OFFLINE_MODE", "true"),
    ("server", "DISABLE_SSH", "true"),
    ("server", "START_SSH_SERVER", "false"),
    ("server", "LFS_START_SERVER", "false"),
    ("server", "HTTP_PORT", "3000"),
    ("server", "ROOT_URL", "http://127.0.0.1:8788/"),
    ("database", "DB_TYPE", "sqlite3"),
    ("service", "DISABLE_REGISTRATION", "true"),
    ("service", "REQUIRE_SIGNIN_VIEW", "true"),
    ("service", "ENABLE_NOTIFY_MAIL", "false"),
    ("service", "DEFAULT_ALLOW_CREATE_ORGANIZATION", "false"),
    ("service", "ENABLE_BASIC_AUTHENTICATION", "false"),
    ("service.explore", "REQUIRE_SIGNIN_VIEW", "true"),
    ("repository", "DISABLE_MIGRATIONS", "true"),
    ("repository", "ENABLE_PUSH_CREATE_USER", "false"),
    ("repository", "ENABLE_PUSH_CREATE_ORG", "false"),
    ("repository", "FORCE_PRIVATE", "true"),
    ("mirror", "ENABLED", "false"),
    ("packages", "ENABLED", "false"),
    ("actions", "ENABLED", "false"),
    ("federation", "ENABLED", "false"),
    ("openid", "ENABLE_OPENID_SIGNIN", "false"),
    ("openid", "ENABLE_OPENID_SIGNUP", "false"),
    ("oauth2", "ENABLED", "false"),
    ("mailer", "ENABLED", "false"),
    ("api", "ENABLE_SWAGGER", "false"),
    ("cron.update_checker", "ENABLED", "false"),
    ("picture", "DISABLE_GRAVATAR", "true"),
    ("picture", "ENABLE_FEDERATED_AVATAR", "false"),
    ("session", "COOKIE_NAME", "aw_forge_session"),
    ("security", "COOKIE_REMEMBER_NAME", "aw_forge_remember"),
)


def parse_ini(text: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=True,
                                       comment_prefixes=(";", "#"))
    parser.optionxform = str  # keep key case
    parser.read_string("[__root__]\n" + text)
    return parser


def assert_settings(parser: configparser.ConfigParser) -> None:
    for section, key, value in REQUIRED_SETTINGS:
        assert parser.get(section, key).strip().lower() == value.lower(), (section, key)
    # The webhook host allowlist matches nothing (TEST-NET-1 /32), on top of DISABLE_WEBHOOKS.
    assert parser.get("webhook", "ALLOWED_HOST_LIST").strip() == "192.0.2.1/32"
    # Cookie names must not collide with WebUI (hermes_*) or code-server.
    for section, key in (("session", "COOKIE_NAME"), ("security", "COOKIE_REMEMBER_NAME")):
        assert not parser.get(section, key).startswith(("hermes", "code-server", "i_like"))


@pytest.fixture
def fake(tmp_path: Path) -> Iterator[FakeForgejo]:
    forge = FakeForgejo(tmp_path / "forge").start()
    yield forge
    forge.stop()


def client_for(fake: FakeForgejo, tmp: Path, token: str = FORGE_TOKEN) -> ForgeClient:
    token_file = tmp / "projects-token"
    token_file.write_text(token, encoding="utf-8")
    return ForgeClient(ForgeConfig(base_url=fake.url, token_file=token_file,
                                   git_base_url=fake.git_base_url))


# ---- client --------------------------------------------------------------------------------

def test_client_org_repo_and_protection_calls(fake: FakeForgejo, tmp_path: Path) -> None:
    client = client_for(fake, tmp_path)
    assert client.whoami()["login"] == "studio-projects"
    assert client.org_exists("starters") and not client.org_exists("nope")
    repo = client.create_org_repo("learners", "prj-0123456789ab", "x")
    assert repo["private"] is True
    assert client.get_repo("learners", "prj-0123456789ab")["archived"] is False
    assert client.branch_head("learners", "prj-0123456789ab") is None
    client.protect_branch("learners", "prj-0123456789ab")
    rule = client.get_protection("learners", "prj-0123456789ab")
    assert rule["push_whitelist_usernames"] == ["studio-projects"]
    assert rule["enable_push_whitelist"] is True and rule["push_whitelist_deploy_keys"] is False
    assert rule["apply_to_admins"] is True
    client.protect_branch("learners", "prj-0123456789ab")  # idempotent: PATCH, not a 2nd rule
    assert ("PATCH", "/api/v1/repos/learners/prj-0123456789ab/branch_protections/main") \
        in fake.calls
    assert [r["name"] for r in client.list_org_repos("learners")] == ["prj-0123456789ab"]
    client.set_archived("learners", "prj-0123456789ab")
    assert client.get_repo("learners", "prj-0123456789ab")["archived"] is True
    assert client.delete_repo("learners", "prj-0123456789ab") is True
    assert client.delete_repo("learners", "prj-0123456789ab") is False
    assert client.get_repo("learners", "prj-0123456789ab") is None


def test_client_rejects_bad_names_and_urls(fake: FakeForgejo, tmp_path: Path) -> None:
    client = client_for(fake, tmp_path)
    for bad in ("../x", "a/b", "x.git", "", "-x"):
        with pytest.raises(ValueError):
            client.get_repo("learners", bad)
    for url in ("ftp://forgejo:3000", "http://u:p@forgejo:3000", "http://forgejo:3000/api",
                "http://forgejo:3000/?x=1", "forgejo:3000"):
        with pytest.raises(ValueError):
            ForgeConfig(base_url=url, token_file=tmp_path / "t")


def test_token_never_in_errors_or_argv(fake: FakeForgejo, tmp_path: Path) -> None:
    client = client_for(fake, tmp_path)
    fake.fail("GET", r"/api/v1/repos/learners/x", 500)
    with pytest.raises(ForgeError) as info:
        client.get_repo("learners", "x")
    assert FORGE_TOKEN not in str(info.value) and info.value.status == 500
    wrong = client_for(fake, tmp_path / "..", token="e1" * 20)
    with pytest.raises(ForgeError) as info:
        wrong.whoami()
    assert info.value.status == 401 and "e1" * 20 not in str(info.value)
    http_client = ForgeClient(ForgeConfig(base_url=fake.url,
                                          token_file=tmp_path / "projects-token"))
    env = http_client.git_auth_env()
    assert set(env) == {"GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"}
    assert env["GIT_CONFIG_KEY_0"] == "http.extraHeader"
    assert env["GIT_CONFIG_VALUE_0"].startswith("Authorization: Basic ")
    assert http_client.git_remote("learners", "prj-0123456789ab") == \
        f"{fake.url}/learners/prj-0123456789ab.git"  # no credentials in the URL


def test_missing_token_or_unreachable_forge_is_unavailable(fake: FakeForgejo,
                                                          tmp_path: Path) -> None:
    client = ForgeClient(ForgeConfig(base_url=fake.url, token_file=tmp_path / "absent"))
    with pytest.raises(ForgeUnavailable):
        client.whoami()
    client = client_for(fake, tmp_path)
    fake.stop()
    with pytest.raises(ForgeUnavailable):
        client.whoami()


# ---- app.ini template ----------------------------------------------------------------------

def test_app_ini_template_settings() -> None:
    text = APP_INI.read_text(encoding="utf-8")
    rendered = text.replace("@SECRET_KEY@", "k").replace("@INTERNAL_TOKEN@", "t") \
        .replace("@ROOT_URL@", "http://127.0.0.1:8788/")
    assert_settings(parse_ini(rendered))
    assert "@SECRET_KEY@" in text and "@INTERNAL_TOKEN@" in text  # no secret in the repository
    assert "\r" not in text


# ---- bootstrap script ----------------------------------------------------------------------

def test_bootstrap_script_contract() -> None:
    raw = BOOTSTRAP.read_bytes()
    assert b"\r" not in raw and raw.startswith(b"#!/bin/bash\n")
    text = raw.decode("utf-8")
    assert "set -euo pipefail" in text and "set -x" not in text and "umask 077" in text
    # Site admin: no token ever (password only in memory, via curl stdin config), then locked.
    assert "generate-access-token --username \"$ADMIN_USER\"" not in text
    assert "--access-token" not in text
    assert "curl -sS -K -" in text and "-u \"$ADMIN_USER" not in text
    assert '\\"active\\":false,\\"prohibit_login\\":true' in text
    assert text.count("change-password --username \"$ADMIN_USER\"") == 2  # takeover + discard
    # Service user: non-admin, scoped token only.
    assert 'SERVICE_SCOPES="write:repository,write:organization,read:user"' in text
    assert "--scopes all" not in text and "admin" not in text.split("SERVICE_SCOPES=")[1][:60]
    # Learner: restricted, cannot create repos or orgs, member of read-only teams only.
    assert '\\"restricted\\":true,\\"allow_create_organization\\":false,\\"max_repo_creation\\":0' \
        in text
    assert '\\"permission\\":\\"read\\"' in text and "ensure_org starters readers" in text
    assert "ensure_org learners readers" in text
    # Secrets: 0400 files in the forge-secret volume, never echoed.
    assert "chmod 0400" in text
    for name in ("projects-token", "learner-password"):
        assert f"write_secret {name}" in text
    assert "echo \"$learner_password\"" not in text and "log \"$ADMIN_PASSWORD" not in text
    # Basic auth is only on for the bootstrap copy of the config.
    assert "ENABLE_BASIC_AUTHENTICATION = true/" in text and 'rm -f "$BOOT_INI"' in text
    # Idempotent re-run.
    assert 'if [ ! -f "$MARKER" ]' in text and "user_exists" in text
