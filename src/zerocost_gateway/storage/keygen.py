"""Print a new protected storage key: ``python -m zerocost_gateway.storage.keygen``.

The key comes from the operating system CSPRNG (256 bits). Store it like a credential, in
an owner-only file or secret manager outside the repository, and set it as
``ZEROCOST_STORAGE_KEY``. The gateway never generates or persists this key. Losing it makes
existing protected entries permanently unreadable.
"""

from zerocost_gateway.storage.crypto import generate_master_key


def main() -> None:
    print(generate_master_key())


if __name__ == "__main__":
    main()
