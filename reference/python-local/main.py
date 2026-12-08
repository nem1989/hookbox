"""Command-line entry point for both interactive and service execution."""

import argparse
import hashlib
import json
import logging
import secrets
import sys
import sqlite3
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hookbox", description="Hookbox: webhook integration service with SQLite and web administration")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-config", action="store_true", help="Validate configuration and exit")
    mode.add_argument("--generate-token", action="store_true", help="Generate a token and its SHA-256 hash")
    mode.add_argument("--initialize-storage", action="store_true", help="Initialize SQLite and the administrator account without starting the server")
    mode.add_argument("--migrate-config", action="store_true", help="Import legacy YAML once and replace it with server settings, keeping a backup")
    mode.add_argument("--set-admin-password", action="store_true", help="Reset the administrator password using a hidden terminal prompt")
    args = parser.parse_args(argv)
    if args.generate_token:
        token = secrets.token_urlsafe(32)
        print(json.dumps({"token": token, "sha256": hashlib.sha256(token.encode()).hexdigest()}, indent=2))
        return 0

    from hookbox.config import ConfigError, load_config

    try:
        migration_source = args.config.read_bytes() if args.migrate_config else None
        config = load_config(args.config)
        if migration_source is not None and args.config.read_bytes() != migration_source:
            raise ConfigError("Configuration changed while loading; retry migration")
    except (ConfigError, OSError) as exc:
        if not isinstance(exc, ConfigError):
            exc = ConfigError("Cannot read configuration file")
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    from hookbox.store import Store, StoreError
    from hookbox.admin import initialize_admin, reset_admin_password

    try:
        if args.check_config:
            if config.general.database_path.exists():
                Store(config.general.database_path, config.general, args.config.resolve().parent).snapshot()
            print("Configuration is valid")
            return 0
        store = Store(config.general.database_path, config.general, args.config.resolve().parent)
        imported = store.initialize(config)
        store.snapshot()
        if args.set_admin_password:
            import getpass
            password = getpass.getpass("New administrator password (at least 12 characters): ")
            confirmation = getpass.getpass("Repeat password: ")
            if password != confirmation:
                print("Passwords do not match", file=sys.stderr)
                return 2
            reset_admin_password(store, password)
            print("Administrator password changed; existing sessions revoked.")
            return 0
        credential_file = initialize_admin(store)
        if credential_file is not None:
            print(f"Initial administrator password: read {credential_file}. Login: admin.")
        if imported and (config.webhook or config.security.users):
            print("Legacy YAML catalog imported into SQLite. Manage it at /admin; use --migrate-config to retire YAML entries.")
        if args.migrate_config:
            from hookbox.migration import retire_yaml_catalog
            backup = retire_yaml_catalog(args.config, expected_bytes=migration_source)
            print(f"YAML catalog migrated; original backup: {backup}" if backup else "Configuration already contains server settings only.")
            return 0
        if args.initialize_storage:
            print("SQLite storage is ready.")
            return 0
    except (ConfigError, StoreError, OSError, sqlite3.Error, ValueError):
        print("Storage initialization failed. Check database/configuration permissions and schema; use --set-admin-password to recover administrator access.", file=sys.stderr)
        return 2

    import uvicorn
    from hookbox.app import create_app

    logging.basicConfig(
        level=config.general.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # HTTP client diagnostics include complete URLs, possibly with query secrets.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    ssl = config.general.ssl
    uvicorn.run(
        create_app(config, store),
        host=config.general.host,
        port=config.general.port,
        log_level=config.general.log_level,
        ssl_certfile=str(ssl.certfile) if ssl else None,
        ssl_keyfile=str(ssl.keyfile) if ssl else None,
        proxy_headers=False,
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    # Installers use isolated/safe-path Python; import our own bundled package
    # explicitly instead of relying on the caller's current directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
