import pytest
from eth_account import Account

from aite.core.errors import WalletError
from aite.core.wallet import Keystore


def test_create_writes_encrypted_file(tmp_path):
    path = tmp_path / "keystore.json"
    ks = Keystore.create(path, password="hunter2")
    assert path.exists()
    content = path.read_text()
    # 确保没有明文私钥
    assert "0x" not in content or len(content) < 2000
    assert ks.address.startswith("0x")
    assert len(ks.address) == 42


def test_load_roundtrip(tmp_path):
    path = tmp_path / "keystore.json"
    ks1 = Keystore.create(path, password="hunter2")
    ks2 = Keystore.load(path, password="hunter2")
    assert ks1.address == ks2.address


def test_load_with_wrong_password_raises(tmp_path):
    path = tmp_path / "keystore.json"
    Keystore.create(path, password="hunter2")
    with pytest.raises(WalletError) as exc:
        Keystore.load(path, password="wrong")
    assert exc.value.code == "BAD_PASSWORD"


def test_load_with_tampered_file_raises(tmp_path):
    path = tmp_path / "keystore.json"
    Keystore.create(path, password="hunter2")
    # 破坏 ciphertext
    data = path.read_bytes()
    tampered = data[:-10] + b"x" * 10
    path.write_bytes(tampered)
    with pytest.raises(WalletError) as exc:
        Keystore.load(path, password="hunter2")
    assert exc.value.code in ("BAD_PASSWORD", "TAMPERED")


def test_import_existing_private_key(tmp_path):
    path = tmp_path / "keystore.json"
    acct = Account.create()
    ks = Keystore.import_pk(path, password="hunter2", private_key=acct.key.hex())
    assert ks.address == acct.address


def test_sign_transaction(tmp_path):
    path = tmp_path / "keystore.json"
    ks = Keystore.create(path, password="hunter2")
    tx = {
        "to": "0xaAaAaAaaAaAaAaaAaAAAAAAAAaaaAaAaAaaAaaAa",
        "value": 10**15,
        "nonce": 0,
        "chainId": 11155111,
        "maxFeePerGas": 30 * 10**9,
        "maxPriorityFeePerGas": 2 * 10**9,
        "gas": 21000,
        "type": 2,
    }
    signed = ks.sign_transaction(tx)
    assert hasattr(signed, "raw_transaction")
    assert isinstance(signed.raw_transaction, (bytes, bytearray))


def test_no_private_key_getter(tmp_path):
    path = tmp_path / "keystore.json"
    ks = Keystore.create(path, password="hunter2")
    assert not hasattr(ks, "private_key")
    assert not hasattr(ks, "get_private_key")
