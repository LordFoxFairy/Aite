from __future__ import annotations

import json
import logging
import os
import secrets
from pathlib import Path
from typing import TYPE_CHECKING

from argon2.low_level import Type, hash_secret_raw
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from eth_account import Account
from eth_typing import ChecksumAddress
from eth_utils import to_checksum_address

from aite.core.errors import WalletError

if TYPE_CHECKING:
    from eth_account.datastructures import SignedTransaction


logger = logging.getLogger(__name__)


_KDF_TIME = 3
_KDF_MEMORY_KIB = 64 * 1024  # 64 MiB
_KDF_PARALLELISM = 1
_KEY_LEN = 32


def _derive_key(password: str, salt: bytes) -> bytes:
    return hash_secret_raw(
        password.encode("utf-8"),
        salt,
        time_cost=_KDF_TIME,
        memory_cost=_KDF_MEMORY_KIB,
        parallelism=_KDF_PARALLELISM,
        hash_len=_KEY_LEN,
        type=Type.ID,
    )


class Keystore:
    def __init__(self, private_key: bytes, address: ChecksumAddress) -> None:
        self._pk = private_key
        self._address = address

    @property
    def address(self) -> ChecksumAddress:
        return self._address

    @classmethod
    def create(cls, path: Path, password: str) -> Keystore:
        acct = Account.create()
        ks = cls._persist(path, password, bytes(acct.key), acct.address)
        logger.info("keystore.create", extra={"address": ks.address, "outcome": "ok"})
        return ks

    @classmethod
    def import_pk(cls, path: Path, password: str, private_key: str) -> Keystore:
        acct = Account.from_key(private_key)
        ks = cls._persist(path, password, bytes(acct.key), acct.address)
        logger.info("keystore.import", extra={"address": ks.address, "outcome": "ok"})
        return ks

    @classmethod
    def _persist(
        cls, path: Path, password: str, pk: bytes, address: str
    ) -> Keystore:
        salt = secrets.token_bytes(16)
        nonce = secrets.token_bytes(12)
        key = _derive_key(password, salt)
        ct = AESGCM(key).encrypt(nonce, pk, None)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "version": 1,
            "address": address,
            "salt": salt.hex(),
            "nonce": nonce.hex(),
            "ciphertext": ct.hex(),
            "kdf": {
                "name": "argon2id",
                "t": _KDF_TIME,
                "m": _KDF_MEMORY_KIB,
                "p": _KDF_PARALLELISM,
            },
        }))
        os.chmod(path, 0o600)
        return cls(pk, to_checksum_address(address))

    @classmethod
    def load(cls, path: Path, password: str) -> Keystore:
        try:
            blob = json.loads(path.read_text())
            salt = bytes.fromhex(blob["salt"])
            nonce = bytes.fromhex(blob["nonce"])
            ct = bytes.fromhex(blob["ciphertext"])
            key = _derive_key(password, salt)
            pk = AESGCM(key).decrypt(nonce, ct, None)
        except (json.JSONDecodeError, ValueError, KeyError) as e:
            logger.warning(
                "keystore.load",
                extra={"address": None, "outcome": "tampered"},
            )
            raise WalletError("TAMPERED", f"keystore corrupted: {e}") from e
        except Exception as e:
            # AESGCM InvalidTag 时落到 BAD_PASSWORD
            logger.warning(
                "keystore.load",
                extra={"address": blob.get("address"), "outcome": "bad_password"},
            )
            raise WalletError(
                "BAD_PASSWORD", "incorrect password or tampered keystore"
            ) from e
        address = to_checksum_address(blob["address"])
        logger.info("keystore.load", extra={"address": address, "outcome": "ok"})
        return cls(pk, address)

    def sign_transaction(self, tx: dict) -> SignedTransaction:
        signed = Account.sign_transaction(tx, self._pk)
        logger.info(
            "keystore.sign",
            extra={"address": self._address, "outcome": "ok"},
        )
        return signed
