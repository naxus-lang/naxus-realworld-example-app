"""Check the RealWorld member graph and the public imports of its shared packages."""
from pathlib import Path
import re
import tomllib

MEMBERS = {
    "contracts": "packages/contracts",
    "error-code": "packages/error-code",
    "client": "apps/client",
    "server": "apps/server",
}
APPS = ("client", "server")
PUBLIC = {
    "contracts/pending-registration-dto": "PendingRegistrationDto",
    "contracts/register-request": "RegisterRequest",
    "contracts/register-dto": "RegisterDto",
    "contracts/refresh-dto": "RefreshDto",
    "contracts/current-user-dto": "CurrentUserDto",
    "contracts/logout-dto": "LogoutDto",
    "contracts/session-dto": "SessionDto",
    "contracts/anonymous-session-dto": "AnonymousSessionDto",
    "contracts/session-user-dto": "SessionUserDto",
    "contracts/update-article-dto": "UpdateArticleDto",
    "contracts/update-article-request": "UpdateArticleRequest",
    "contracts/create-article-dto": "CreateArticleDto",
    "contracts/create-article-request": "CreateArticleRequest",
    "contracts/versioned-article-dto": "VersionedArticleDto",
    "contracts/single-article-dto": "SingleArticleDto",
    "contracts/author-dto": "AuthorDto",
    "contracts/article-dto": "ArticleDto",
    "contracts/multiple-articles-dto": "MultipleArticlesDto",
    "contracts/validation-issue-dto": "ValidationIssueDto",
    "contracts/validation-dto": "ValidationDto",
    "contracts/error-dto": "ErrorDto",
    "contracts/tags-dto": "TagsDto",
    "error-code/error-code": "ErrorCode",
}

# Per-file SDK additions for session verification. Never export these to
# client or shared modules, or grant session code access to the environment.
SESSION_IMPORTS = {
    "auth/session-proof.nx": {
        "@naxus/crypto": {"AuthCrypto", "Base64Url"},
    },
}

SDK = {
    "client": {
        "@naxus/store/state": "State",
        "@naxus/store/action": "Action",
        "@naxus/store/selector": "Selector",
        "@naxus/store/store": "Store",
        "@naxus/router/activated-route": "ActivatedRoute",
        "@naxus/router/router": "Router",
        "@naxus/router/routes": "Routes",
        "@naxus/app": "WebApplication",
        "@naxus/web": ("WebServer", "WebDocument", "WebDelivery"),
        "@naxus/router/render-mode": "RenderMode",
        "@naxus/browser/session-storage": "SessionStorage",
        "@naxus/browser/http-client": "HttpClient",
    },
    "server": {
        "@naxus/orm/async/pg-async": "PgAsync",
        "@naxus/orm/pg-data": "PgData",
        "@naxus/orm/pg-sql": "PgSql",
        "@naxus/orm/pg-column": "PgColumn",
        "@naxus/orm/pg-cell": "PgCell",
        "@naxus/orm/pg-statement": "PgStatement",
        "@naxus/app": "ApiApplication",
        "@naxus/process/process": "Process",
        "@naxus/http": ("CookieOptions", "Controller", "HttpRequest", "Post", "Put",
                        "Delete", "Head", "Get", "HttpResponse", "HttpServer"),
    },
}

# Native authentication uses these SDK names only in the indicated files.
# In particular, the request and I/O helpers are not general server imports.
AUTH_IMPORTS = {
    "auth/google-settings.nx": {
        "@naxus/process/environment": {"Environment"},
        "@naxus/http-client": {"PublicJson"},
    },
    "auth/google-login.nx": {
        "@naxus/http-client": {"SignInHttps", "FormField"},
        "@naxus/crypto": {"AuthCrypto"},
    },
    "auth/identity-json.nx": {
        "@naxus/io/json-fields": {"JsonFields"},
        "@naxus/json": {"JsonSyntax"},
        "@naxus/io/io-ffi": {"nx_sys_streams_ascii"},
    },
    "auth/identity-tokens.nx": {
        "@naxus/crypto": {"Base64Url", "RsaJwk", "Rs256"},
        "@naxus/http-client": {"SignInHttps", "JsonDocument"},
        "@naxus/io/io-ffi": {"nx_io_decode"},
        "@naxus/io/json-fields": {"JsonFields"},
        "@naxus/process/unix-clock": {"UnixClock"},
    },
    "auth/login-flows.nx": {
        "@naxus/crypto": {"AuthCrypto"},
        "@naxus/http/request-io": {"nx_web_acquire", "nx_web_now", "nx_web_array_init",
                                   "nx_web_array_number", "nx_web_array_read", "nx_web_array_write"},
        "@naxus/io/io-ffi": {"nx_io_decode"},
        "@naxus/io/text-reader": {"TextReader"},
    },
}


def sdk_exports(member):
    for source, items in SDK.get(member, {}).items():
        for name in (items,) if isinstance(items, str) else items:
            yield name, source


# Skip comments and literals so examples in strings cannot become imports.
TOKENS = re.compile(r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\w+|[^\s]""", re.S)


def imports(path):
    tokens = iter(t for t in TOKENS.findall(path.read_text()) if not t.startswith(("//", "/*")))
    for token in tokens:
        if token != "import":
            continue
        if next(tokens, "") != "{":
            raise ValueError(f"{path}: unsupported import syntax")
        names = []
        while True:
            name = next(tokens, "")
            if not name.isidentifier():
                raise ValueError(f"{path}: unsupported import syntax")
            names.append(name)
            separator = next(tokens, "")
            if separator == "}":
                break
            if separator != ",":
                raise ValueError(f"{path}: unsupported import syntax")
        keyword, source = next(tokens, ""), next(tokens, "")
        if keyword != "from" or len(source) < 2 or source[0] not in ('"', "'") or source[-1] != source[0]:
            raise ValueError(f"{path}: unsupported import syntax")
        for name in names:
            yield name, source[1:-1]


def check(root: Path):
    workspace = tomllib.loads((root / "naxus.workspace.toml").read_text())
    if workspace != {"packages": MEMBERS}:
        raise ValueError("unexpected workspace members")
    for member, folder in MEMBERS.items():
        base = root / folder
        manifest = tomllib.loads((base / "naxus.toml").read_text())
        if manifest["name"] != member:
            raise ValueError(f"{member}: wrong name")
        if {"type", "entry", "target"}.intersection(manifest):
            raise ValueError(f"{member}: unexpected package settings")
        entries = [p for p in (base / "main.nx", base / "src/main.nx") if p.exists()]
        expected = base / ("main.nx" if member in APPS else "src/main.nx")
        if entries != [expected]:
            raise ValueError(f"{member}: wrong package entry")
        declarations = set()
        if member not in APPS:
            declarations = {expected, *(base / "src" / (key.split("/")[1] + "-module.nx")
                                        for key in PUBLIC if key.startswith(member + "/"))}
            for declaration in declarations:
                if not declaration.is_file() or ("Module", "@naxus/app") not in imports(declaration):
                    raise ValueError(f"{member}: missing module declaration in {declaration}")
        dependencies = {}
        if member in APPS:
            dependencies = {"contracts": "workspace:contracts", "error-code": "workspace:error-code"}
        if manifest.get("dependencies", {}) != dependencies or manifest.get("dev-dependencies"):
            raise ValueError(f"{member}: dependency boundary")
        for path in base.rglob("*.nx"):
            allowed = AUTH_IMPORTS.get(path.relative_to(base).as_posix(), {}) if member == "server" else {}
            for name, source in imports(path):
                if member == "client":
                    native = {
                        "initial/page-data.nx": {("@naxus/public-get", "PublicGet")},
                        "pages.nx": {("@naxus/http", "HttpResponse"), ("@naxus/ssr/server-renderer", "ServerRenderer")},
                        "feed.nx": {("@naxus/ssr/server-views", "ServerViews")},
                    }
                    if (source, name) in native.get(path.relative_to(base).as_posix(), set()):
                        continue
                if source.startswith(("./", "../")) and (path.parent / source).resolve().is_relative_to(base):
                    continue
                if (name, source) == ("Module", "@naxus/app") and path in declarations:
                    continue
                if member == "server":
                    session = SESSION_IMPORTS.get(path.relative_to(base).as_posix(), {})
                    if name in session.get(source, ()):
                        continue
                if (member == "client" and path == base / "initial/public-reads.nx"
                        and source == "@naxus/public-get" and name in ("PublicApi", "PublicPath")):
                    continue
                if (name, source) in sdk_exports(member) or name in allowed.get(source, ()):
                    continue
                if member not in APPS or PUBLIC.get(source) != name:
                    raise ValueError(f"{path}: non-public import {name} from {source}")
