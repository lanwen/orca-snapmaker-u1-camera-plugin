import pytest
from unittest.mock import patch

from .support import Endpoint, plugin


class TestHTTPTransport:
    @pytest.mark.parametrize('value', [
        pytest.param('', id='empty'),
        pytest.param('file:///tmp/a', id='file-tmp-a'),
        pytest.param('http://user:secret@printer', id='http-user-secret-printer'),
        pytest.param('http://printer/path', id='http-printer-path'),
        pytest.param('http://printer?token=x', id='http-printer-token-x'),
        pytest.param('http://printer:99999', id='http-printer-99999'),
    ])
    def test_address_validation(self, value):
        assert plugin.printer_url('printer.local:7125') == 'http://printer.local:7125'
        with pytest.raises(ValueError):
            plugin.printer_url(value)

    def test_http_does_not_follow_redirect_or_accept_oversized_data(self, http_endpoint):
        client = plugin.HttpClient(http_endpoint)
        with pytest.raises(RuntimeError, match='302'):
            client.request("/redirect")
        with pytest.raises(RuntimeError, match='too large'):
            client.request("/large", limit=5)

    def test_http_json_posts_payload_with_api_key(self, http_endpoint):
        client = plugin.HttpClient(http_endpoint, "secret")
        assert client.json('/echo', {'enabled': True}) == {'result': {'enabled': True}}
        assert Endpoint.requests[-1] == ('/echo', 'secret', 'application/json')

    @pytest.mark.parametrize(
        "code,api_key",
        [
            pytest.param(401, None, id="unauthorized-no-key"),
            pytest.param(401, "secret", id="unauthorized-configured-key"),
            pytest.param(403, None, id="forbidden-no-key"),
            pytest.param(403, "secret", id="forbidden-configured-key"),
        ],
    )
    def test_http_denied_access_has_a_clear_error(self, http_endpoint, code, api_key):
        with patch.object(Endpoint, "status_code", code), \
                patch.object(Endpoint, "status_body", b"private-response-secret"):
            with pytest.raises(plugin.AccessDenied, match="denied access") as raised:
                plugin.HttpClient(http_endpoint, api_key).request("/printer/objects/query?")
            message = str(raised.value)
            assert "private-response-secret" not in message
            if api_key:
                assert api_key not in message
            assert Endpoint.requests[-1][1] == api_key

    def test_client_rejects_api_errors_and_escapes_websocket_tokens(self):
        client = plugin.HttpClient("https://printer.local:7125", "secret")
        with patch.object(client, "json", return_value={"error": {"message": "secret"}}):
            with pytest.raises(RuntimeError, match='rejected') as raised:
                client.query_objects(plugin.ObjectQuery("print_stats"))
        assert 'secret' not in str(raised.value)
        with patch.object(client, "json", return_value={"result": "a&b?c/#"}):
            assert client.websocket_url() == 'wss://printer.local:7125/websocket?token=a%26b%3Fc%2F%23'
        assert plugin.HttpClient('http://printer.local').websocket_url() == 'ws://printer.local/websocket'
