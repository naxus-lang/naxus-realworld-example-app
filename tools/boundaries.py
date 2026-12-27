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
APPS = {"client": "js", "server": "native"}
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

SDK = {
    "client": {
        "@naxus/store/state": "State",
        "@naxus/store/action": "Action",
        "@naxus/store/selector": "Selector",
        "@naxus/store/store": "Store",
        "@naxus/router/activated-route": "ActivatedRoute",
        "@naxus/router/router": "Router",
        "@naxus/router/route": "Route",
        "@naxus/router/routes": "Routes",
        "@naxus/browser/browser-application": "BrowserApplication",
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
        "@naxus/app/application": "Application",
        "@naxus/http/cookie-options": "CookieOptions",
        "@naxus/http/controller": "Controller",
        "@naxus/http/http-request": "HttpRequest",
        "@naxus/http/post": "Post",
        "@naxus/http/put": "Put",
        "@naxus/http/delete": "Delete",
        "@naxus/http/head": "Head",
        "@naxus/http/get": "Get",
        "@naxus/http/http-response": "HttpResponse",
        "@naxus/http/http-server": "HttpServer",
    },
}

# Skip comments and literals so examples in strings cannot become imports.
TOKENS = re.compile(r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\w+|[^\s]""", re.S)


def imports(path):
    tokens = iter(t for t in TOKENS.findall(path.read_text()) if not t.startswith(("//", "/*")))
    for token in tokens:
        if token != "import":
            continue
        opening, name, closing, keyword, source = (next(tokens, "") for _ in range(5))
        if (opening, closing, keyword) != ("{", "}", "from") or source[:1] not in ('"', "'"):
            raise ValueError(f"{path}: unsupported import syntax")
        yield name, source[1:-1]


def check(root: Path):
    workspace = tomllib.loads((root / "naxus.workspace.toml").read_text())
    if workspace.get("members") != MEMBERS:
        raise ValueError("unexpected workspace members")
    for member, folder in MEMBERS.items():
        base = root / folder
        manifest = tomllib.loads((base / "naxus.toml").read_text())
        if manifest["name"] != member:
            raise ValueError(f"{member}: wrong name")
        expected_type = "application" if member in APPS else "module"
        if manifest["type"] != expected_type:
            raise ValueError(f"{member}: wrong package type")
        dependencies = {}
        if member in APPS:
            if manifest["target"] != APPS[member] or manifest["entry"] != "main.nx":
                raise ValueError(f"{member}: wrong target or entry")
            dependencies = {"contracts": "workspace:contracts", "error-code": "workspace:error-code"}
        if manifest.get("dependencies", {}) != dependencies or manifest.get("dev-dependencies"):
            raise ValueError(f"{member}: dependency boundary")
        for path in base.rglob("*.nx"):
            for name, source in imports(path):
                if source.startswith(("./", "../")) and (path.parent / source).resolve().is_relative_to(base):
                    continue
                if SDK.get(member, {}).get(source) == name:
                    continue
                if member not in APPS or PUBLIC.get(source) != name:
                    raise ValueError(f"{path}: non-public import {name} from {source}")
