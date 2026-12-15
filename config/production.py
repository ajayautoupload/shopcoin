"""Strict, side-effect-free validation for production environment settings."""

from urllib.parse import urlsplit


TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"0", "false", "no", "off"}


def parse_bool(name, value, *, default=False):
    if value is None:
        return default
    normalized = str(value).strip().lower()
    if normalized in TRUE_VALUES:
        return True
    if normalized in FALSE_VALUES:
        return False
    raise RuntimeError(f"{name} must be a boolean value.")


def parse_csv(value):
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def validate_production_environment(environ, *, debug, production_marker):
    """Raise a safe, value-free error if a production process is misconfigured."""
    if production_marker:
        if "DJANGO_DEBUG" not in environ:
            raise RuntimeError("DJANGO_DEBUG must be explicitly set to false in production.")
        if debug:
            raise RuntimeError("DJANGO_DEBUG must be false in production.")

    secret = environ.get("DJANGO_SECRET_KEY", "")
    if (
        len(secret) < 50
        or len(set(secret)) < 20
        or any(character.isspace() for character in secret)
        or secret.startswith("django-insecure-")
    ):
        raise RuntimeError("Production requires an externally supplied SECRET_KEY of at least 50 characters.")

    database = urlsplit(environ.get("DATABASE_URL", "").strip())
    if database.scheme not in ("postgres", "postgresql") or not database.hostname or not database.path.strip("/"):
        raise RuntimeError("DATABASE_URL must be a PostgreSQL URL with a host and database name in production.")

    redis = urlsplit(environ.get("REDIS_URL", "").strip())
    if redis.scheme != "rediss" or not redis.hostname:
        raise RuntimeError("Production REDIS_URL must use a TLS rediss:// URL with a host.")

    hosts = parse_csv(environ.get("DJANGO_ALLOWED_HOSTS"))
    if not hosts:
        raise RuntimeError("Production DJANGO_ALLOWED_HOSTS must contain explicit hostnames and no wildcard.")
    for host in hosts:
        try:
            parsed_host = urlsplit("//" + host)
            valid_host = (
                host != "*" and parsed_host.hostname and parsed_host.port is None
                and not parsed_host.path and not parsed_host.username and not parsed_host.password
            )
        except ValueError:
            valid_host = False
        if not valid_host:
            raise RuntimeError("Production DJANGO_ALLOWED_HOSTS must contain valid hostnames and no wildcard.")

    origins = parse_csv(environ.get("DJANGO_CSRF_TRUSTED_ORIGINS"))
    if not origins:
        raise RuntimeError("Production DJANGO_CSRF_TRUSTED_ORIGINS must contain explicit HTTPS origins.")
    for origin in origins:
        parsed = urlsplit(origin)
        if parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise RuntimeError("Production CSRF trusted origins must be HTTPS origins without paths or query strings.")
        if parsed.hostname not in {host.lower() for host in hosts}:
            raise RuntimeError("Every production CSRF origin hostname must also appear in DJANGO_ALLOWED_HOSTS.")
