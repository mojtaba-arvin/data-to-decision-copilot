"""Loopback-only browser reference host backed by the public Engine facade."""

from __future__ import annotations

import json
import secrets
import time
from dataclasses import asdict, is_dataclass
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, cast
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError

from d2d.core.contracts import Decision, DecisionClaim
from d2d.engine import (
    AuthorizationError,
    Engine,
    ExecutionBudget,
    ExecutionContext,
    HumanProposalRequest,
    QueryRequest,
    ResourceLimitError,
)
from d2d.host.auth import (
    AuthenticatedSession,
    BootstrapAlreadyCompletedError,
    HostAuthConfigurationError,
    LastActiveAdminError,
    LocalAuthStore,
    LocalUser,
    LoginRateLimitedError,
    PasswordPolicyError,
    UserAlreadyExistsError,
    UserNotFoundError,
    capabilities_for_roles,
)

SESSION_COOKIE_NAME = "d2d_session"
_MAX_REQUEST_BODY_BYTES = 1_048_576
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class HostRequestError(Exception):
    def __init__(self, status: HTTPStatus, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


class _StrictPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginPayload(_StrictPayload):
    username: str
    password: str


class QueryPayload(_StrictPayload):
    question: str


class UserCreatePayload(_StrictPayload):
    username: str
    password: str
    roles: tuple[str, ...] = ("analyst",)


class PasswordResetPayload(_StrictPayload):
    password: str


class RoleUpdatePayload(_StrictPayload):
    roles: tuple[str, ...]


class PasswordChangePayload(_StrictPayload):
    current_password: str
    new_password: str


class DecisionPayload(_StrictPayload):
    question: str
    evidence_id: str
    decision: dict[str, object]
    claims: list[dict[str, object]]


_INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Data-to-Decision Copilot</title>
<style nonce="__D2D_NONCE__">
:root{font-family:system-ui,-apple-system,sans-serif;color:#172033;background:#f4f6fa}
body{margin:0 auto;max-width:980px;padding:2rem 1rem}
main{background:white;border:1px solid #dce2ec;border-radius:12px;padding:1.5rem}
h1{font-size:1.5rem;margin-top:0}h2{font-size:1.1rem}
label{display:block;margin:.75rem 0 .25rem}
input,textarea,button{font:inherit;padding:.65rem;border:1px solid #aeb8c8;border-radius:6px}
input,textarea{box-sizing:border-box;width:100%}
textarea{min-height:90px}
button{cursor:pointer;background:#e9eef8;margin:.5rem .35rem .5rem 0}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f5f7fb;padding:1rem;border-radius:6px;max-height:360px;overflow:auto}
[hidden]{display:none!important}.muted{color:#5d687b}.error{color:#9d2525;min-height:1.5rem}
.toolbar{display:flex;gap:.5rem;flex-wrap:wrap;align-items:center}
section{border-top:1px solid #e1e6ee;margin-top:1.25rem;padding-top:1rem}.spacer{flex:1}
</style>
</head>
<body>
<main>
<h1>Data-to-Decision Copilot</h1>
<p class="muted">Private, authenticated, single-tenant reference host.</p>
<div id="login-panel">
  <h2>Sign in</h2>
  <form id="login-form">
    <label for="username">Username</label>
    <input id="username" name="username" autocomplete="username" required>
    <label for="password">Password</label>
    <input id="password" name="password" type="password" autocomplete="current-password" required>
    <button type="submit">Sign in</button>
  </form>
  <p id="login-message" class="error" role="status"></p>
</div>
<div id="app-panel" hidden>
  <div class="toolbar">
    <strong id="user-label"></strong>
    <span id="role-label" class="muted"></span>
    <span class="spacer"></span>
    <button id="logout-button" type="button">Sign out</button>
  </div>
  <section id="query-section">
    <h2>Ask a question</h2>
    <form id="query-form">
      <label for="question">Question</label>
      <textarea id="question" required placeholder="Ask a read-only question about the connected catalog"></textarea>
      <button type="submit">Run query</button>
    </form>
    <pre id="query-result">No query has been run.</pre>
  </section>
  <section>
    <h2>Workspace</h2>
    <div class="toolbar">
      <button data-load="schema" type="button">Schema</button>
      <button data-load="history" type="button">History</button>
      <button data-load="traces" type="button">Decision traces</button>
      <button data-load="readiness" type="button">Readiness</button>
    </div>
    <pre id="workspace-result">Choose a workspace view.</pre>
  </section>
  <p id="app-message" class="error" role="status"></p>
</div>
</main>
<script nonce="__D2D_NONCE__">
(() => {
  let csrfToken = null;
  let loginNonce = null;
  const $ = (id) => document.getElementById(id);
  const loginPanel = $("login-panel");
  const appPanel = $("app-panel");
  const showLogin = () => { appPanel.hidden = true; loginPanel.hidden = false; };
  const showApp = (user) => {
    loginPanel.hidden = true;
    appPanel.hidden = false;
    $("user-label").textContent = user.username;
    $("role-label").textContent = user.roles.join(", ");
    $("query-section").hidden = !user.roles.includes("admin") && !user.roles.includes("analyst");
  };
  async function getLoginNonce() {
    const response = await fetch("/api/login-nonce", {method:"POST",headers:{"Content-Type":"application/json"},body:"{}",credentials:"same-origin",cache:"no-store"});
    if (!response.ok) throw new Error("login_unavailable");
    loginNonce = (await response.json()).nonce;
  }
  async function api(path, options = {}) {
    const headers = {...(options.headers || {})};
    const method = (options.method || "GET").toUpperCase();
    if (method !== "GET" && csrfToken) headers["X-CSRF-Token"] = csrfToken;
    if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
    const response = await fetch(path, {...options,headers,credentials:"same-origin",cache:"no-store"});
    const data = response.status === 204 ? null : await response.json();
    if (!response.ok) throw new Error(data && data.error ? data.error : "request_failed");
    return data;
  }
  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("login-message").textContent = "";
    try {
      if (!loginNonce) await getLoginNonce();
      const response = await fetch("/api/login", {
        method:"POST",credentials:"same-origin",cache:"no-store",
        headers:{"Content-Type":"application/json","X-Login-CSRF":loginNonce},
        body:JSON.stringify({username:$("username").value,password:$("password").value})
      });
      const data = await response.json();
      if (!response.ok) throw new Error("invalid_credentials_or_temporarily_unavailable");
      csrfToken = data.csrf_token;
      loginNonce = null;
      $("password").value = "";
      showApp(data.user);
    } catch (error) {
      $("login-message").textContent = "Sign-in failed. Check your credentials or try again later.";
      loginNonce = null;
      try { await getLoginNonce(); } catch (_) {}
    }
  });
  $("logout-button").addEventListener("click", async () => {
    try { await api("/api/logout",{method:"POST",body:"{}"}); } catch (_) {}
    csrfToken = null;
    showLogin();
    try { await getLoginNonce(); } catch (_) {}
  });
  $("query-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("app-message").textContent = "";
    try {
      const result = await api("/api/query",{
        method:"POST",body:JSON.stringify({question:$("question").value})
      });
      $("query-result").textContent = JSON.stringify(result,null,2);
    } catch (error) {
      $("app-message").textContent = "The query could not be completed.";
    }
  });
  document.querySelectorAll("[data-load]").forEach((button) => {
    button.addEventListener("click", async () => {
      const name = button.dataset.load;
      try {
        const result = await api("/api/" + name);
        $("workspace-result").textContent = JSON.stringify(result,null,2);
      } catch (_) {
        $("app-message").textContent = "The requested workspace view is unavailable.";
      }
    });
  });
  (async () => {
    try {
      const session = await api("/api/session/refresh",{method:"POST",body:"{}"});
      csrfToken = session.csrf_token;
      showApp(session.user);
    } catch (_) {
      showLogin();
      try { await getLoginNonce(); } catch (_) {
        $("login-message").textContent = "The local host is unavailable.";
      }
    }
  })();
})();
</script>
</body>
</html>
"""


class ReferenceHostHTTPServer(HTTPServer):
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        *,
        engine: Engine,
        auth_store: LocalAuthStore,
        budget: ExecutionBudget,
        public_origin: str | None = None,
    ) -> None:
        if engine.tenant_id != auth_store.tenant_id:
            raise ValueError("Engine and local authentication store must use the same tenant")
        self.engine = engine
        self.auth_store = auth_store
        self.budget = budget
        super().__init__(address, ReferenceHostRequestHandler)
        host, port = cast(tuple[str, int], self.server_address[:2])
        if public_origin is None:
            self.allowed_host = f"{host}:{port}"
            self.allowed_origin = f"http://{self.allowed_host}"
            self.secure_cookie = False
        else:
            parsed_origin = urlsplit(public_origin)
            self.allowed_host = parsed_origin.netloc
            self.allowed_origin = public_origin
            self.secure_cookie = parsed_origin.scheme == "https"


class ReferenceHostRequestHandler(BaseHTTPRequestHandler):
    server_version = "D2DReferenceHost"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    @property
    def host_server(self) -> ReferenceHostHTTPServer:
        return cast(ReferenceHostHTTPServer, self.server)

    def log_message(self, format: str, *args: object) -> None:
        # Never log credentials, cookies, CSRF values, query bodies, or request paths.
        return

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def _dispatch(self) -> None:
        try:
            self._validate_host()
            parsed = urlsplit(self.path)
            if parsed.query or parsed.fragment or not parsed.path.startswith("/"):
                raise HostRequestError(HTTPStatus.BAD_REQUEST, "invalid_request")

            if self.command in _MUTATING_METHODS:
                self._validate_origin()

            if self.command == "GET" and parsed.path == "/":
                self._send_html()
                return
            if self.command == "POST" and parsed.path == "/api/login-nonce":
                self._require_empty_json_body()
                self._send_json(
                    HTTPStatus.OK,
                    {"nonce": self.host_server.auth_store.create_login_nonce()},
                )
                return
            if self.command == "POST" and parsed.path == "/api/login":
                self._login()
                return

            session = self._require_session()
            if self.command == "POST" and parsed.path == "/api/session/refresh":
                self._require_empty_json_body()
                self._session_info(session)
                return
            if self.command in _MUTATING_METHODS:
                self._require_csrf(session)
            self._route_api(parsed.path, session)
        except HostRequestError as exc:
            self._send_json(exc.status, {"error": exc.code})
        except LoginRateLimitedError:
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"error": "login_temporarily_unavailable"},
            )
        except AuthorizationError:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
        except ResourceLimitError:
            self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "resource_limit"})
        except UserAlreadyExistsError:
            self._send_json(HTTPStatus.CONFLICT, {"error": "user_already_exists"})
        except BootstrapAlreadyCompletedError:
            self._send_json(HTTPStatus.CONFLICT, {"error": "bootstrap_unavailable"})
        except LastActiveAdminError:
            self._send_json(HTTPStatus.CONFLICT, {"error": "last_active_admin"})
        except UserNotFoundError:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "user_not_found"})
        except PasswordPolicyError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "password_policy"})
        except HostAuthConfigurationError:
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": "authentication_unavailable"},
            )
        except ValidationError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal_error"})

    def _validate_host(self) -> None:
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0].strip().lower() != self.host_server.allowed_host.lower():
            raise HostRequestError(HTTPStatus.BAD_REQUEST, "invalid_host")

    def _validate_origin(self) -> None:
        origins = self.headers.get_all("Origin", [])
        if len(origins) != 1 or origins[0] != self.host_server.allowed_origin:
            raise HostRequestError(HTTPStatus.FORBIDDEN, "invalid_origin")

    def _require_empty_json_body(self) -> None:
        if self._read_json() != {}:
            raise HostRequestError(HTTPStatus.BAD_REQUEST, "invalid_request")

    def _read_json(self) -> object:
        if self.headers.get("Transfer-Encoding"):
            raise HostRequestError(HTTPStatus.BAD_REQUEST, "invalid_request")
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise HostRequestError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "json_required")
        content_lengths = self.headers.get_all("Content-Length", [])
        if len(content_lengths) > 1:
            raise HostRequestError(HTTPStatus.BAD_REQUEST, "invalid_request")
        raw_length = content_lengths[0] if content_lengths else None
        if raw_length is None:
            raise HostRequestError(HTTPStatus.LENGTH_REQUIRED, "content_length_required")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise HostRequestError(HTTPStatus.BAD_REQUEST, "invalid_request") from exc
        if length < 0 or length > _MAX_REQUEST_BODY_BYTES:
            raise HostRequestError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request_too_large")
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HostRequestError(HTTPStatus.BAD_REQUEST, "invalid_json") from exc

    def _read_model(self, model: type[BaseModel]) -> BaseModel:
        payload = self._read_json()
        try:
            return model.model_validate(payload)
        except ValidationError as exc:
            raise HostRequestError(HTTPStatus.BAD_REQUEST, "invalid_request") from exc

    def _session_token(self) -> str | None:
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        morsel = cookie.get(SESSION_COOKIE_NAME)
        return morsel.value if morsel is not None else None

    def _require_session(self) -> AuthenticatedSession:
        session = self.host_server.auth_store.authenticate_session(self._session_token())
        if session is None:
            raise HostRequestError(HTTPStatus.UNAUTHORIZED, "authentication_required")
        return session

    def _require_csrf(self, session: AuthenticatedSession) -> None:
        session_token = self._session_token()
        csrf_token = self.headers.get("X-CSRF-Token")
        if (
            session_token is None
            or csrf_token is None
            or not self.host_server.auth_store.verify_csrf(session_token, csrf_token)
        ):
            raise HostRequestError(HTTPStatus.FORBIDDEN, "csrf_rejected")

    def _require_admin(self, session: AuthenticatedSession) -> None:
        if "admin" not in session.user.roles:
            raise HostRequestError(HTTPStatus.FORBIDDEN, "administrator_required")

    def _context(self, user: LocalUser) -> ExecutionContext:
        return ExecutionContext(
            subject_id=user.user_id,
            tenant_id=user.tenant_id,
            capabilities=capabilities_for_roles(user.roles),
            budget=self.host_server.budget,
        )

    @staticmethod
    def _user_payload(user: LocalUser) -> dict[str, object]:
        return {
            "user_id": user.user_id,
            "username": user.username,
            "tenant_id": user.tenant_id,
            "roles": list(user.roles),
            "active": user.active,
            "created_at": user.created_at,
            "updated_at": user.updated_at,
        }

    def _login(self) -> None:
        payload = cast(LoginPayload, self._read_model(LoginPayload))
        nonce = self.headers.get("X-Login-CSRF")
        if nonce is None or not self.host_server.auth_store.consume_login_nonce(nonce):
            raise HostRequestError(HTTPStatus.FORBIDDEN, "login_csrf_rejected")
        user = self.host_server.auth_store.authenticate_password(
            payload.username,
            payload.password,
            client_key=self.client_address[0],
        )
        if user is None:
            raise HostRequestError(HTTPStatus.UNAUTHORIZED, "invalid_credentials")
        credentials = self.host_server.auth_store.create_session(user.user_id)
        self._send_json(
            HTTPStatus.OK,
            {
                "user": self._user_payload(user),
                "csrf_token": credentials.csrf_token,
                "expires_at": credentials.expires_at,
            },
            headers={"Set-Cookie": self._session_cookie(credentials.session_token, credentials.expires_at)},
        )

    def _session_info(self, session: AuthenticatedSession) -> None:
        session_token = self._session_token()
        if session_token is None:
            raise HostRequestError(HTTPStatus.UNAUTHORIZED, "authentication_required")
        csrf_token = self.host_server.auth_store.rotate_csrf(session_token)
        if csrf_token is None:
            raise HostRequestError(HTTPStatus.UNAUTHORIZED, "authentication_required")
        self._send_json(
            HTTPStatus.OK,
            {
                "user": self._user_payload(session.user),
                "csrf_token": csrf_token,
                "expires_at": session.expires_at,
            },
        )

    def _route_api(self, path: str, session: AuthenticatedSession) -> None:
        context = self._context(session.user)
        if self.command == "GET":
            if path == "/api/schema":
                self._send_json(HTTPStatus.OK, self.host_server.engine.schema(context=context))
                return
            if path == "/api/history":
                self._send_json(HTTPStatus.OK, self.host_server.engine.history(context=context))
                return
            if path == "/api/traces":
                self._send_json(HTTPStatus.OK, self.host_server.engine.list_traces(context=context))
                return
            if path == "/api/readiness":
                self._send_json(HTTPStatus.OK, self.host_server.engine.readiness(context=context))
                return
            if path == "/api/metrics":
                self._require_admin(session)
                self._send_json(HTTPStatus.OK, self.host_server.engine.runtime_metrics(context=context))
                return
            if path == "/api/admin/users":
                self._require_admin(session)
                self._send_json(
                    HTTPStatus.OK,
                    [self._user_payload(user) for user in self.host_server.auth_store.list_users()],
                )
                return
            resource = self._resource_path(path, "traces")
            if resource is not None:
                trace = self.host_server.engine.get_trace(resource, context=context)
                if trace is None:
                    raise HostRequestError(HTTPStatus.NOT_FOUND, "trace_not_found")
                self._send_json(HTTPStatus.OK, trace.model_dump(mode="json"))
                return
            resource = self._resource_path(path, "evidence")
            if resource is not None:
                evidence = self.host_server.engine.get_evidence(resource, context=context)
                if evidence is None:
                    raise HostRequestError(HTTPStatus.NOT_FOUND, "evidence_not_found")
                self._send_json(HTTPStatus.OK, evidence.model_dump(mode="json"))
                return

        if self.command == "POST":
            if path == "/api/logout":
                self._require_empty_json_body()
                token = self._session_token()
                if token is not None:
                    self.host_server.auth_store.revoke_session(token)
                self._send_empty(
                    HTTPStatus.NO_CONTENT,
                    headers={"Set-Cookie": self._expired_cookie()},
                )
                return
            if path == "/api/query":
                payload = cast(QueryPayload, self._read_model(QueryPayload))
                result = self.host_server.engine.query(
                    QueryRequest(question=payload.question),
                    context=context,
                )
                self._send_json(HTTPStatus.OK, asdict(result))
                return
            if path == "/api/decisions":
                payload = cast(DecisionPayload, self._read_model(DecisionPayload))
                decision = Decision.model_validate(payload.decision)
                claims = tuple(
                    DecisionClaim.model_validate(claim) for claim in payload.claims
                )
                request = HumanProposalRequest(
                    question=payload.question,
                    evidence_id=payload.evidence_id,
                    decision=decision,
                    claims=claims,
                )
                self._send_json(
                    HTTPStatus.OK,
                    self.host_server.engine.submit_human_proposal_payload(
                        request,
                        context=context,
                    ),
                )
                return
            if path == "/api/evidence/verify":
                report = self.host_server.engine.verify_evidence(context=context)
                self._send_json(HTTPStatus.OK, asdict(report))
                return
            if path == "/api/traces/verify":
                report = self.host_server.engine.verify_traces(context=context)
                self._send_json(HTTPStatus.OK, asdict(report))
                return
            if path == "/api/account/password":
                payload = cast(PasswordChangePayload, self._read_model(PasswordChangePayload))
                changed = self.host_server.auth_store.change_password(
                    session.user.user_id,
                    payload.current_password,
                    payload.new_password,
                )
                if not changed:
                    raise HostRequestError(HTTPStatus.UNAUTHORIZED, "current_password_invalid")
                updated_user = self.host_server.auth_store.get_user(session.user.user_id)
                credentials = self.host_server.auth_store.create_session(session.user.user_id)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "user": self._user_payload(updated_user),
                        "csrf_token": credentials.csrf_token,
                        "expires_at": credentials.expires_at,
                    },
                    headers={"Set-Cookie": self._session_cookie(credentials.session_token, credentials.expires_at)},
                )
                return
            if path == "/api/admin/users":
                self._require_admin(session)
                payload = cast(UserCreatePayload, self._read_model(UserCreatePayload))
                user = self.host_server.auth_store.create_user(
                    payload.username,
                    payload.password,
                    roles=payload.roles,
                )
                self._send_json(HTTPStatus.CREATED, self._user_payload(user))
                return
            if path.startswith("/api/admin/users/"):
                self._route_admin_user(path, session)
                return

        raise HostRequestError(HTTPStatus.NOT_FOUND, "route_not_found")

    @staticmethod
    def _resource_path(path: str, resource: str) -> str | None:
        prefix = f"/api/{resource}/"
        if not path.startswith(prefix):
            return None
        value = unquote(path[len(prefix):])
        if not value or "/" in value or any(ord(char) < 32 for char in value):
            raise HostRequestError(HTTPStatus.BAD_REQUEST, "invalid_resource_id")
        return value

    def _route_admin_user(self, path: str, session: AuthenticatedSession) -> None:
        self._require_admin(session)
        parts = path.strip("/").split("/")
        if len(parts) < 5 or parts[:3] != ["api", "admin", "users"]:
            raise HostRequestError(HTTPStatus.NOT_FOUND, "route_not_found")
        user_id = unquote(parts[3])
        if not user_id or "/" in user_id or any(ord(char) < 32 for char in user_id):
            raise HostRequestError(HTTPStatus.BAD_REQUEST, "invalid_user_id")
        action = parts[4]
        if len(parts) == 5 and action == "disable":
            user = self.host_server.auth_store.disable_user(user_id)
            self._send_json(HTTPStatus.OK, self._user_payload(user))
            return
        if len(parts) == 5 and action == "enable":
            user = self.host_server.auth_store.enable_user(user_id)
            self._send_json(HTTPStatus.OK, self._user_payload(user))
            return
        if len(parts) == 5 and action == "password-reset":
            payload = cast(PasswordResetPayload, self._read_model(PasswordResetPayload))
            self.host_server.auth_store.reset_password(user_id, payload.password)
            self._send_json(HTTPStatus.OK, {"user_id": user_id, "password_reset": True})
            return
        if len(parts) == 5 and action == "roles":
            payload = cast(RoleUpdatePayload, self._read_model(RoleUpdatePayload))
            user = self.host_server.auth_store.update_user_roles(user_id, payload.roles)
            self._send_json(HTTPStatus.OK, self._user_payload(user))
            return
        if len(parts) == 6 and parts[4:] == ["sessions", "revoke"]:
            count = self.host_server.auth_store.revoke_user_sessions(user_id)
            self._send_json(HTTPStatus.OK, {"user_id": user_id, "sessions_revoked": count})
            return
        raise HostRequestError(HTTPStatus.NOT_FOUND, "route_not_found")

    def _session_cookie(self, token: str, expires_at: int) -> str:
        max_age = max(0, expires_at - int(time.time()))
        cookie = (
            f"{SESSION_COOKIE_NAME}={token}; Path=/; Max-Age={max_age}; "
            "HttpOnly; SameSite=Lax"
        )
        if self.host_server.secure_cookie:
            cookie += "; Secure"
        return cookie

    def _expired_cookie(self) -> str:
        cookie = (
            f"{SESSION_COOKIE_NAME}=; Path=/; Max-Age=0; "
            "Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly; SameSite=Lax"
        )
        if self.host_server.secure_cookie:
            cookie += "; Secure"
        return cookie

    def _security_headers(self, *, nonce: str | None = None) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("Pragma", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if nonce is None:
            policy = "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'"
        else:
            policy = (
                "default-src 'none'; "
                f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                "connect-src 'self'; form-action 'self'; "
                "base-uri 'none'; frame-ancestors 'none'; object-src 'none'"
            )
        self.send_header("Content-Security-Policy", policy)

    def _send_json(
        self,
        status: HTTPStatus,
        payload: object,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            default=self._json_default,
        ).encode("utf-8")
        self.send_response(status)
        self._security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_empty(
        self,
        status: HTTPStatus,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self._security_headers()
        self.send_header("Content-Length", "0")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def _send_html(self) -> None:
        nonce = secrets.token_urlsafe(18)
        body = _INDEX_HTML.replace("__D2D_NONCE__", nonce).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self._security_headers(nonce=nonce)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _json_default(value: Any) -> object:
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")
        if hasattr(value, "isoformat"):
            return value.isoformat()
        if is_dataclass(value) and not isinstance(value, type):
            return asdict(value)
        if isinstance(value, (set, frozenset)):
            return sorted(cast(set[Any] | frozenset[Any], value), key=repr)
        raise TypeError("response contains a non-JSON value")


def create_reference_server(
    engine: Engine,
    auth_store: LocalAuthStore,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    budget: ExecutionBudget | None = None,
    public_origin: str | None = None,
    allow_container_bind: bool = False,
) -> ReferenceHostHTTPServer:
    """Create the authenticated browser host with an explicit optional container bind."""
    if isinstance(port, bool) or not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")

    if host == "127.0.0.1":
        if allow_container_bind:
            raise ValueError("--allow-container-bind requires host 0.0.0.0")
    elif host == "0.0.0.0":
        if not allow_container_bind:
            raise ValueError("non-loopback container binds require --allow-container-bind")
        if public_origin is None:
            raise ValueError("container binds require an explicit loopback --public-origin")
    else:
        raise ValueError("the reference host supports only loopback or explicit container binds")

    if public_origin is not None:
        parsed_origin = urlsplit(public_origin)
        if (
            parsed_origin.scheme not in {"http", "https"}
            or not parsed_origin.hostname
            or parsed_origin.username is not None
            or parsed_origin.password is not None
            or parsed_origin.path not in ("", "/")
            or parsed_origin.query
            or parsed_origin.fragment
        ):
            raise ValueError("public origin must be an HTTP(S) origin without path, query, or fragment")
        if host == "0.0.0.0" and (
            parsed_origin.scheme != "http"
            or parsed_origin.hostname not in {"127.0.0.1", "localhost"}
            or parsed_origin.port != port
        ):
            raise ValueError("container binds require a matching loopback HTTP public origin")
        if parsed_origin.scheme == "http" and (
            parsed_origin.hostname not in {"127.0.0.1", "localhost"}
            or parsed_origin.port != port
        ):
            raise ValueError("HTTP public origins must be loopback and match the listener port")

    if not auth_store.is_bootstrapped():
        raise HostAuthConfigurationError(
            "run d2d host bootstrap before starting the reference host"
        )
    return ReferenceHostHTTPServer(
        (host, port),
        engine=engine,
        auth_store=auth_store,
        budget=budget or ExecutionBudget(),
        public_origin=public_origin,
    )
