from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Request, Response, status

from .config import AccessConfig


@dataclass(frozen=True)
class Principal:
    subject: str
    roles: tuple[str, ...]
    auth_type: str
    csrf: str = ""
    # Display name only (preferred_username). Never used for permission or separation-of-duty checks: the subject is.
    name: str = ""

    @property
    def is_admin(self) -> bool:
        return "admin" in self.roles


class AccessManager:
    """API-key compatibility plus optional OIDC bearer/cookie authentication and RBAC."""

    def __init__(self, config: AccessConfig, expected_key: str):
        self.config = config
        self.expected_key = expected_key
        self.pending_states: dict[str, dict[str, Any]] = {}
        self._session_secret = ""
        self._jwk_client = None
        if config.oidc.enabled:
            self._session_secret = os.environ.get(config.oidc.session_secret_env, "")
            if not self._session_secret:
                raise RuntimeError(f"OIDC requires {config.oidc.session_secret_env}")
            if not config.oidc.issuer or not config.oidc.client_id:
                raise RuntimeError("OIDC issuer and client_id are required")

    @property
    def oidc_enabled(self) -> bool:
        return self.config.oidc.enabled

    @staticmethod
    def _roles(value: Any) -> tuple[str, ...]:
        if isinstance(value, str):
            values = value.replace(",", " ").split()
        elif isinstance(value, list):
            values = [str(item) for item in value]
        else:
            values = []
        allowed = {"viewer", "operator", "developer", "approver", "admin"}
        return tuple(sorted(set(values) & allowed))

    def _jwt_module(self):
        try:
            import jwt
            from jwt import PyJWKClient
        except ImportError as exc:
            raise RuntimeError("OIDC requires the PyJWT[crypto] dependency") from exc
        if self._jwk_client is None:
            if not self.config.oidc.jwks_url:
                raise RuntimeError("OIDC jwks_url is required")
            self._jwk_client = PyJWKClient(self.config.oidc.jwks_url, timeout=10)
        return jwt

    async def decode_oidc_token(self, token: str, nonce: str = "") -> Principal:
        jwt = self._jwt_module()
        try:
            key = self._jwk_client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token, key=key.key, algorithms=["RS256", "PS256", "ES256"],
                audience=self.config.oidc.audience or self.config.oidc.client_id,
                issuer=self.config.oidc.issuer,
                options={"require": ["exp", "iat", "sub", "iss"]},
            )
            if nonce and not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
                raise ValueError("OIDC nonce mismatch")
        except Exception as exc:
            raise HTTPException(status_code=401, detail="Invalid OIDC token") from exc
        roles = self._roles(claims.get(self.config.oidc.role_claim))
        if not roles:
            raise HTTPException(status_code=403, detail="No bridge role is assigned")
        name = claims.get("preferred_username") or claims.get("name") or claims.get("email") or ""
        return Principal(str(claims["sub"]), roles, "oidc", name=str(name)[:200])

    def issue_session(self, principal: Principal) -> tuple[str, str]:
        import jwt
        csrf = secrets.token_urlsafe(24)
        now = int(time.time())
        token = jwt.encode({
            "sub": principal.subject, "roles": list(principal.roles), "csrf": csrf, "name": principal.name,
            "iat": now, "exp": now + self.config.oidc.session_hours * 3600,
        }, self._session_secret, algorithm="HS256")
        return token, csrf

    def decode_session(self, token: str) -> Principal:
        import jwt
        try:
            claims = jwt.decode(token, self._session_secret, algorithms=["HS256"])
            roles = self._roles(claims.get("roles"))
            if not roles:
                raise ValueError("No roles")
            return Principal(str(claims["sub"]), roles, "session", str(claims["csrf"]), str(claims.get("name", "")))
        except Exception as exc:
            raise HTTPException(status_code=401, detail="Invalid or expired session") from exc

    async def authenticate(self, request: Request) -> Principal:
        supplied = request.headers.get("x-api-key", "")
        if supplied and self.expected_key and hmac.compare_digest(supplied, self.expected_key):
            return Principal("api-key", (self.config.api_key_role,), "api_key")
        if self.oidc_enabled:
            authorization = request.headers.get("authorization", "")
            if authorization.startswith("Bearer "):
                return await self.decode_oidc_token(authorization[7:])
            cookie = request.cookies.get("bridge_session", "")
            if cookie:
                principal = self.decode_session(cookie)
                if request.method not in {"GET", "HEAD", "OPTIONS"}:
                    csrf = request.headers.get("x-csrf-token", "")
                    if not csrf or not hmac.compare_digest(csrf, principal.csrf):
                        raise HTTPException(status_code=403, detail="CSRF token required")
                return principal
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")

    def require(self, *roles: str):
        allowed = set(roles) | {"admin"}

        async def dependency(request: Request) -> Principal:
            principal = await self.authenticate(request)
            request.state.principal = principal
            if not allowed.intersection(principal.roles):
                raise HTTPException(status_code=403, detail="Insufficient bridge role")
            return principal

        return dependency

    @staticmethod
    def actor(principal: Principal, legacy_actor: str = "") -> str:
        return principal.subject if principal.auth_type != "api_key" else (legacy_actor or "api-key")

    def login_url(self, request: Request) -> str:
        config = self.config.oidc
        if not config.authorization_endpoint or not config.token_endpoint:
            raise HTTPException(status_code=409, detail="OIDC authorization endpoints are not configured")
        state = secrets.token_urlsafe(24)
        nonce = secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)
        challenge = __import__("base64").urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).rstrip(b"=").decode()
        redirect = config.redirect_url or str(request.base_url).rstrip("/") + "/api/v1/auth/oidc/callback"
        self.pending_states[state] = {
            "nonce": nonce, "verifier": verifier, "redirect": redirect, "expires": time.time() + 600,
        }
        cutoff = time.time() - 60
        self.pending_states = {key: value for key, value in self.pending_states.items() if value["expires"] > cutoff}
        query = urlencode({
            "response_type": "code", "client_id": config.client_id, "redirect_uri": redirect,
            "scope": config.scopes, "state": state, "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256",
        })
        return f"{config.authorization_endpoint}?{query}"

    async def complete_login(self, request: Request, response: Response, code: str, state: str) -> Principal:
        pending = self.pending_states.pop(state, None)
        if not pending or pending["expires"] < time.time() or not code:
            raise HTTPException(status_code=401, detail="Invalid or expired OIDC state")
        config = self.config.oidc
        values = {
            "grant_type": "authorization_code", "code": code, "client_id": config.client_id,
            "redirect_uri": pending["redirect"], "code_verifier": pending["verifier"],
        }
        secret = os.environ.get(config.client_secret_env, "")
        if secret:
            values["client_secret"] = secret
        async with httpx.AsyncClient(timeout=15) as client:
            token_response = await client.post(config.token_endpoint, data=values)
            token_response.raise_for_status()
        tokens = token_response.json()
        if not tokens.get("id_token"):
            raise HTTPException(status_code=401, detail="OIDC provider returned no ID token")
        principal = await self.decode_oidc_token(tokens["id_token"], pending["nonce"])
        session, csrf = self.issue_session(principal)
        response.set_cookie(
            "bridge_session", session, max_age=config.session_hours * 3600,
            httponly=True, secure=config.cookie_secure, samesite="strict", path="/",
        )
        response.headers["X-CSRF-Token"] = csrf
        return Principal(principal.subject, principal.roles, "session", csrf, principal.name)
