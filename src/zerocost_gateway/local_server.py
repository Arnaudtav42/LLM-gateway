"""Loopback-only entry point for explicitly owner-attested local development."""

import ssl
import sys

import uvicorn

from zerocost_gateway.main import create_app
from zerocost_gateway.settings import Settings


def runtime_supported(python_version: tuple, openssl_version: tuple) -> bool:
    return (
        python_version[:2] == (3, 12)
        and python_version[:3] >= (3, 12, 16)
        and openssl_version[:2] == (3, 5)
        and openssl_version[3] >= 9
    )


def main() -> None:
    if not runtime_supported(sys.version_info, ssl.OPENSSL_VERSION_INFO):
        raise SystemExit("Local live preparation requires patched Python 3.12 and OpenSSL.")
    settings = Settings()
    if settings.verification_source != "owner_attested":
        raise SystemExit("The local entry point requires owner-attested evidence.")
    uvicorn.run(
        create_app(settings, local_development=True),
        host="127.0.0.1",
        port=8000,
        proxy_headers=False,
        access_log=False,
    )


if __name__ == "__main__":
    main()
