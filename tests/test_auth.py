import json
import os
from unittest.mock import Mock
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
import requests

from flin_gtm_mcp import auth


@pytest.fixture(autouse=True)
def clear_inline_credentials(monkeypatch):
    monkeypatch.delenv("FLIN_GTM_CLIENT_ID", raising=False)
    monkeypatch.delenv("FLIN_GTM_CLIENT_SECRET", raising=False)


@pytest.fixture
def oauth(tmp_path, monkeypatch):
    data = {
        "installed": {
            "client_id": "test.apps.googleusercontent.com",
            "client_secret": "test-secret",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    }
    file = tmp_path / "client.json"
    file.write_text(json.dumps(data))
    monkeypatch.setenv("FLIN_GTM_CREDENTIALS_FILE", str(file))
    monkeypatch.setattr(auth, "token_file", lambda _: tmp_path / "token.json")
    return data, file, tmp_path / "token.json"


def test_missing_config_is_actionable(monkeypatch):
    monkeypatch.delenv("FLIN_GTM_CREDENTIALS_FILE", raising=False)
    assert auth.status()["authenticated"] is False


def test_scope_escalation_rejected(oauth):
    _, _, token = oauth
    token.write_text(json.dumps({"scopes": [auth.SCOPE, "write-scope"]}))
    with pytest.raises(auth.AuthError, match="not read-only"):
        auth.credentials()


def test_untrusted_oauth_endpoint_rejected(oauth):
    data, file, _ = oauth
    data["installed"]["token_uri"] = "https://evil.example"
    file.write_text(json.dumps(data))
    with pytest.raises(auth.AuthError, match="endpoints"):
        auth.config()


def test_atomic_private_token_file(tmp_path):
    creds = Mock()
    creds.to_json.return_value = '{"token":"example"}'
    path = tmp_path / "private" / "token.json"
    auth.save_token(path, creds)
    assert json.loads(path.read_text())["token"] == "example"
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assert list(path.parent.iterdir()) == [path]


def test_login_only_requests_readonly(oauth, monkeypatch, caplog):
    # A loopback-only listener must not depend on hostname resolution.
    monkeypatch.setattr("socket.getfqdn", Mock(side_effect=AssertionError("DNS resolution")))
    _, _, token_path = oauth
    creds = Mock(scopes=auth.SCOPES, granted_scopes=auth.SCOPES)
    creds.to_json.return_value = "{}"
    fetch = Mock()
    monkeypatch.setattr(auth.DesktopFlow, "fetch_token", fetch)
    monkeypatch.setattr(auth.DesktopFlow, "credentials", property(lambda _: creds))
    # A browser launch would be unexpected (stub both launch surfaces).
    monkeypatch.setattr("webbrowser.open", Mock(side_effect=AssertionError("browser opened")))
    result = auth.begin_login()
    login_id = result["login_id"]
    assert auth.login_status(login_id) == {"login_status": "pending", "authenticated": False}
    assert auth.login_status("unrelated")["login_status"] == "unknown"
    link = urlparse(result["authorization_url"])
    params = parse_qs(link.query)
    assert (link.scheme, link.netloc) == ("https", "accounts.google.com")
    assert set(params["prompt"][0].split()) == {"consent", "select_account"}
    assert params["scope"] == auth.SCOPES
    assert params["code_challenge_method"] == ["S256"]
    assert params["access_type"] == ["offline"]
    assert params["include_granted_scopes"] == ["false"]
    assert "test-secret" not in result["authorization_url"]
    redirect = params["redirect_uri"][0]
    assert urlparse(redirect).hostname == "127.0.0.1"
    assert not token_path.exists()
    with pytest.raises(auth.AuthError, match="already in progress"):
        auth.begin_login()
    assert requests.get(redirect, params={"state": "wrong", "code": "fake"}, timeout=2).status_code == 400
    fetch.assert_not_called()
    res = requests.get(redirect, params={"state": params["state"][0], "code": "fake-code"},
                       timeout=2)
    assert res.status_code == 200 and "fake-code" not in res.text
    assert auth._ATTEMPT.done.wait(3)
    assert auth.login_status(login_id)["authenticated"]
    assert token_path.exists()
    assert fetch.call_count == 1
    assert "fake-code" not in caplog.text


def test_login_error_does_not_expose_secret(oauth, monkeypatch):
    monkeypatch.setattr(
        auth.DesktopFlow, "from_client_config", Mock(side_effect=ValueError("secret"))
    )
    with pytest.raises(auth.AuthError) as error:
        auth.begin_login()
    assert "secret" not in str(error.value)


def test_login_link_expires_and_old_token_is_retained(oauth, monkeypatch):
    _, _, path = oauth
    path.write_text("previous")
    monkeypatch.setattr(auth, "_LOGIN_TIMEOUT", 0.05)
    result = auth.begin_login()
    assert auth._ATTEMPT.done.wait(3)
    assert auth.login_status(result["login_id"])["login_status"] == "expired"
    assert auth._ATTEMPT.url is None
    assert path.read_text() == "previous"


def test_token_symlink_and_hardlink_rejected(tmp_path):
    outside = tmp_path / 'outside.json'
    outside.write_text('{"token":"do-not-read"}')
    link = tmp_path / 'token.json'
    link.symlink_to(outside)
    with pytest.raises(OSError):
        auth.read_token(link)
    link.unlink()
    os.link(outside, link)
    with pytest.raises(auth.AuthError, match='private, regular'):
        auth.read_token(link)


def test_symlink_directory_rejected(tmp_path):
    real = tmp_path / 'real'
    real.mkdir()
    link = tmp_path / 'linked'
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(auth.AuthError, match='real directory'):
        auth.save_token(link / 'token.json', Mock())
    assert not list(real.iterdir())


def test_existing_token_permissions_repaired(tmp_path):
    root = tmp_path / 'cache'
    root.mkdir(mode=0o755)
    token = root / 'token.json'
    token.write_text('{}')
    token.chmod(0o644)
    assert auth.read_token(token) == {}
    assert root.stat().st_mode & 0o777 == 0o700
    assert token.stat().st_mode & 0o777 == 0o600


def test_token_transport_blocks_arbitrary_urls_and_redirects():
    session = Mock()
    request = auth.GoogleTokenRequest(session=session)
    for url in ('https://evil.example/token', auth.TOKEN_URI + '?redirect=1'):
        with pytest.raises(auth.AuthError):
            request(url, method='POST', body=b'secret')
    session.request.assert_not_called()
    request(auth.TOKEN_URI, method='POST', body=b'secret', timeout=None, allow_redirects=True)
    assert session.request.call_args.kwargs['timeout'] == 30
    assert session.request.call_args.kwargs['allow_redirects'] is False


def test_real_flow_uses_pkce_and_bounded_token_exchange(oauth, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    data, _, _ = oauth
    flow = auth.DesktopFlow.from_client_config(data, scopes=auth.SCOPES,
                                              autogenerate_code_verifier=True)
    url, state = flow.authorization_url()
    params = parse_qs(urlparse(url).query)
    assert params['code_challenge_method'] == ['S256'] and state
    assert params['code_challenge'] and flow.code_verifier
    fetch = Mock()
    monkeypatch.setattr(flow.oauth2session, 'fetch_token', fetch)
    flow.fetch_token(code='example')
    assert fetch.call_args.kwargs['timeout'] == 30
    assert fetch.call_args.kwargs['allow_redirects'] is False
    assert fetch.call_args.kwargs['code_verifier'] == flow.code_verifier


def test_scope_escalation_on_refresh_never_saved(oauth, monkeypatch):
    data, _, token = oauth
    token.write_text(json.dumps({'scopes': auth.SCOPES,
                                'client_id': data['installed']['client_id']}))
    creds = Mock(valid=False, refresh_token='example', scopes=auth.SCOPES,
                 granted_scopes=auth.SCOPES + ['write-scope'])
    monkeypatch.setattr(auth.Credentials, 'from_authorized_user_info', Mock(return_value=creds))
    save = Mock()
    monkeypatch.setattr(auth, 'save_token', save)
    with pytest.raises(auth.AuthError, match='Unexpected OAuth scopes'):
        auth.credentials()
    save.assert_not_called()


@pytest.mark.parametrize('value', [None, [], {}, 42, ''])
def test_invalid_client_identity_is_safe(oauth, value):
    data, file, _ = oauth
    data['installed']['client_id'] = value
    file.write_text(json.dumps(data))
    assert auth.status()['authenticated'] is False


def test_inline_credentials_build_fixed_google_config_without_file(monkeypatch):
    monkeypatch.delenv('FLIN_GTM_CREDENTIALS_FILE', raising=False)
    monkeypatch.setenv('FLIN_GTM_CLIENT_ID', ' example.apps.googleusercontent.com ')
    monkeypatch.setenv('FLIN_GTM_CLIENT_SECRET', ' example-secret ')
    data = auth.config()['installed']
    assert data == {
        'client_id': 'example.apps.googleusercontent.com',
        'client_secret': 'example-secret',
        'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
        'token_uri': auth.TOKEN_URI,
    }


@pytest.mark.parametrize('missing', ['FLIN_GTM_CLIENT_ID', 'FLIN_GTM_CLIENT_SECRET'])
def test_partial_inline_credentials_never_fall_back_to_another_client(oauth, monkeypatch, missing):
    monkeypatch.setenv('FLIN_GTM_CLIENT_ID', 'another.apps.googleusercontent.com')
    monkeypatch.setenv('FLIN_GTM_CLIENT_SECRET', 'do-not-expose-this-secret')
    monkeypatch.setenv(missing, '   ')
    status = auth.status()
    assert not status['authenticated'] and 'both OAuth' in status['message']
    assert 'do-not-expose' not in json.dumps(status)


def test_inline_login_preserves_client_token_cache_and_readonly_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(auth.Path, 'home', lambda: tmp_path)
    monkeypatch.setenv('FLIN_GTM_CLIENT_ID', 'same.apps.googleusercontent.com')
    monkeypatch.setenv('FLIN_GTM_CLIENT_SECRET', 'synthetic-secret')
    monkeypatch.setenv('FLIN_GTM_CREDENTIALS_FILE', '/does/not/exist.json')
    inline_data = auth.config()
    inline_path = auth.token_file(inline_data)
    assert inline_path == auth.token_file({'installed': {'client_id': 'same.apps.googleusercontent.com'}})
    creds = Mock(scopes=auth.SCOPES, granted_scopes=auth.SCOPES)
    creds.to_json.return_value = '{}'
    original = auth.DesktopFlow.from_client_config
    factory = Mock(side_effect=original)
    monkeypatch.setattr(auth.DesktopFlow, 'from_client_config', factory)
    monkeypatch.setattr(auth.DesktopFlow, "fetch_token", Mock())
    monkeypatch.setattr(auth.DesktopFlow, "credentials", property(lambda _: creds))

    def finish(url):
        values = parse_qs(urlparse(url).query)
        query = urlencode({"state": values["state"][0], "code": "fake"})
        assert requests.get(f'{values["redirect_uri"][0]}?{query}', timeout=2).ok

    result = auth.login(show_url=finish)
    assert result['authenticated']
    assert factory.call_args.args[0] == inline_data
    assert factory.call_args.kwargs['scopes'] == [auth.SCOPE]
    assert factory.call_args.kwargs['autogenerate_code_verifier'] is True
    assert inline_path.exists()
    assert 'synthetic-secret' not in json.dumps(result)


def test_snapshot_identity_without_credential_file_and_client_isolation(monkeypatch):
    from flin_gtm_mcp.snapshots import identity

    monkeypatch.delenv('FLIN_GTM_CREDENTIALS_FILE', raising=False)
    creds = Mock(client_id='first.apps.googleusercontent.com', token='example-token',
                 service_account_email=None, signer_email=None)
    monkeypatch.setattr(auth, 'credentials', lambda: creds)
    first = identity()
    assert first == identity()
    creds.client_id = 'second.apps.googleusercontent.com'
    assert identity() != first
