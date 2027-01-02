"""Runtime security mode for Genus OS HTTP services.

Authentication is fail-closed by default.  The only supported compatibility
escape hatch is ``GENUS_INSECURE_DEV_MODE=true`` while a service is bound to a
loopback address and the runtime is not explicitly marked as production.

``GENUS_AUTH_ENFORCE`` is retained as a one-way compatibility switch: setting
it to a truthy value forces authentication on, but setting it to false no
longer disables authentication.  This prevents a stale production variable
from silently reopening the legacy trusted-header path.
"""

from __future__ import annotations

import ipaddress
import logging
import os

logger = logging.getLogger(__name__)

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_PRODUCTION_ENVIRONMENTS = frozenset({"prod", "production"})


class AuthConfigurationError(RuntimeError):
    """The requested authentication mode is unsafe for the runtime."""


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in _TRUTHY


def runtime_environment() -> str:
    """Return the explicitly configured runtime environment, if any."""
    return (
        (os.environ.get("GENUS_ENVIRONMENT") or os.environ.get("ROBOTHOR_ENVIRONMENT") or "")
        .strip()
        .lower()
    )


def is_production() -> bool:
    return runtime_environment() in _PRODUCTION_ENVIRONMENTS


def is_loopback_host(host: str) -> bool:
    """Return whether *host* is an unambiguous loopback bind target."""
    normalized = host.strip().lower().strip("[]")
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def insecure_dev_mode(*, bind_host: str = "127.0.0.1") -> bool:
    """Validate and return the explicit insecure-development setting.

    Merely naming an environment ``development`` is not sufficient.  The
    unsafe mode must be opted into and cannot be combined with a non-loopback
    bind or an explicitly production runtime.
    """
    if not _truthy(os.environ.get("GENUS_INSECURE_DEV_MODE")):
        return False
    if is_production():
        raise AuthConfigurationError(
            "GENUS_INSECURE_DEV_MODE is forbidden in a production environment"
        )
    if not is_loopback_host(bind_host):
        raise AuthConfigurationError(
            "GENUS_INSECURE_DEV_MODE requires a loopback service bind address"
        )
    return True


def auth_required(*, bind_host: str = "127.0.0.1") -> bool:
    """Return whether verified authentication is required for private routes."""
    if _truthy(os.environ.get("GENUS_AUTH_ENFORCE")):
        return True
    return not insecure_dev_mode(bind_host=bind_host)


def local_login_enabled() -> bool:
    """Whether this deployment opted into local email+password sign-in.

    Off unless ``GENUS_LOCAL_LOGIN`` is explicitly truthy: a password endpoint
    that appears by default on every upgraded instance is a new attack surface
    nobody asked for. Lives here, with the other runtime-mode questions, so
    that ``validate_auth_configuration`` can ask it without importing the
    database-backed login module.
    """
    from robothor.settings import get_settings

    return bool(get_settings().auth.local_login)


def sso_invitation_only() -> bool:
    """Whether a first SSO sign-in needs a live invitation (binding grant)."""
    from robothor.settings import get_settings

    return bool(get_settings().auth.sso_invitation_only)


#: The values ``GENUS_TENANT_SWITCH_MODE`` may take. Anything else reads as off.
TENANT_SWITCH_MODES = frozenset({"off", "observe", "enforce"})


def tenant_switch_mode() -> str:
    """``off`` | ``observe`` | ``enforce``: whether acting tokens are issued AND honoured.

    One answer for both halves: ``POST /api/auth/switch-tenant`` mints acting
    tokens only under ``enforce``, and the bridge's ``AuthMiddleware`` refuses
    an acting token under anything else — so turning the flag back off ends
    every acting session at once instead of leaving them to expire.
    """
    from robothor.settings import get_settings

    mode = str(get_settings().auth.tenant_switch_mode or "").strip().lower()
    return mode if mode in TENANT_SWITCH_MODES else "off"


def org_remote_attestations() -> frozenset[str]:
    """The attestation tokens this deployment presents on remote calls.

    ``GENUS_ORG_REMOTE_ATTESTATIONS`` as a comma list; blanks and duplicates
    collapse, and a token that is not ``^[a-z][a-z0-9_]{0,31}$`` is dropped
    and logged rather than presented.
    """
    from robothor.settings import get_settings
    from robothor.tenancy.remote_contract import ATTESTATION_TOKEN_RE

    tokens: set[str] = set()
    for part in str(get_settings().auth.org_remote_attestations or "").split(","):
        token = part.strip()
        if not token:
            continue
        if ATTESTATION_TOKEN_RE.fullmatch(token):
            tokens.add(token)
        else:
            logger.warning(
                "GENUS_ORG_REMOTE_ATTESTATIONS: dropping malformed token %r.",
                token,
            )
    return frozenset(tokens)


def legacy_headers_allowed(*, bind_host: str = "127.0.0.1") -> bool:
    """Return whether unverified identity headers may be used."""
    return not auth_required(bind_host=bind_host)


def validate_auth_configuration(
    *,
    bind_host: str = "127.0.0.1",
    require_sso_configuration: bool = True,
) -> None:
    """Raise when the selected runtime authentication configuration is unsafe.

    The Bridge is the SSO exchange authority, so callers retain the default
    requirement for its shared secret and OIDC issuer allowlist. Other token-
    verifying services, such as the Engine, set ``require_sso_configuration``
    to false and validate only the common authentication mode and signing key.
    """
    # Evaluating the mode performs the production and bind validation.
    auth_required(bind_host=bind_host)

    configured_key = os.environ.get("GENUS_AUTH_SIGNING_KEY")
    if configured_key is not None and len(configured_key.encode("utf-8")) < 32:
        raise AuthConfigurationError("GENUS_AUTH_SIGNING_KEY must contain at least 32 bytes")

    if is_production():
        if not configured_key:
            raise AuthConfigurationError("GENUS_AUTH_SIGNING_KEY is required in production")
        if require_sso_configuration:
            if not os.environ.get("GENUS_BRIDGE_SSO_SECRET"):
                raise AuthConfigurationError("GENUS_BRIDGE_SSO_SECRET is required in production")
            # A production bridge must have SOME way for a human to sign in.
            # Local email+password (GENUS_LOCAL_LOGIN) counts: it is a real
            # sign-in method with argon2id hashing, lockout and owner MFA, and
            # requiring an identity provider to exist first is exactly what
            # makes a five-minute install impossible. The shared secret above
            # is still required either way — the dashboard proxies through the
            # bridge whichever method verified the user.
            if not os.environ.get("GENUS_OIDC_ISSUERS") and not local_login_enabled():
                raise AuthConfigurationError(
                    "a sign-in provider is required in production: set GENUS_OIDC_ISSUERS "
                    "or GENUS_LOCAL_LOGIN=true"
                )
