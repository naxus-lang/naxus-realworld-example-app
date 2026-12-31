"""Follow the Native callback through the independent, keyless Web process."""
from auth_support import Client, LOGIN, call
from check_delivery import ports, running
from check_workspace import build
from session_fixture import ACCESS, REFRESH, FLOW, CSRF, PENDING, XSRF


def delivery(root, profile, api, keys, attributes):
    build(root, "client", profile)
    executable = root / ".naxus/out/client" / profile / ".naxus-web/native"
    _, web = ports()
    with running(executable, web, {}, "--api-port", str(api)):
        # The default Web configuration must reject external destinations
        # and discard every Set-Cookie field on the rejected response.
        status, fields, _ = call(web, "GET", LOGIN)
        assert status == 502 and not attributes(fields) and "Location" not in dict(fields)
    config = {"NAXUS_WEB_AUTH_PATH": LOGIN,
              "NAXUS_WEB_AUTH_ENDPOINT": f"https://localhost:{keys.provider.port}/authorize"}
    with running(executable, web, config, "--api-port", str(api)):
        client = Client(web)
        check = "/api/auth/check-session"
        refresh = "/api/auth/refresh"
        logout = "/api/auth/logout"
        lookup = "/api/auth/pending-registration"
        assert client.request(check) == {"authenticated": False}
        assert attributes(client.fields) == {CSRF: True, XSRF: True}

        def callback(who, target):
            path = client.start(who)
            assert client.request(path, 302) == target
            return attributes(client.fields)

        assert callback("collision", "/register") == {
            FLOW: False, PENDING: True, ACCESS: False, REFRESH: False, CSRF: True, XSRF: True}
        assert client.request(lookup) == {"email": "writer@example.invalid"}
        assert callback("writer", "/") == {
            FLOW: False, PENDING: False, ACCESS: True, REFRESH: True, CSRF: True, XSRF: True}
        assert client.request(lookup) is None
        assert client.request(check)["user"]["username"] == "local_writer"
        assert call(web, "POST", refresh, dict(client.headers(), Origin="https://other.invalid"))[0] == 403
        status, fields, _ = call(web, "POST", refresh, dict(client.headers(), Origin=keys.provider.origin))
        assert status == 200 and attributes(fields) == {ACCESS: True}
        assert client.request(logout, 200, {})["success"]
        assert attributes(client.fields) == {
            PENDING: False, ACCESS: False, REFRESH: False, CSRF: True, XSRF: True}
        assert client.request(check) == {"authenticated": False}
    print("Native Web without API environment: default refusal, configured authorization, callback, 6 cookies, renewal and logout OK")
