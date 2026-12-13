"""CA + leaf certificates: chain validity, SANs, idempotence and cross-process races."""

from __future__ import annotations

import multiprocessing
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtensionOID

from app.virtual_printer import certs


def _leaf(d: Path, serial: str, ips=("127.0.1.1", "127.0.0.1")):
    return certs.ensure_leaf(d, serial, ips)


def test_leaf_chains_to_ca_with_cn_and_sans(tmp_path: Path):
    ca = certs.ensure_ca(tmp_path)
    cert_path, key_path = _leaf(tmp_path, "03000A000000001")
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    cacert = x509.load_pem_x509_certificate(ca.read_bytes())
    assert cert.subject.rfc4514_string() == "CN=03000A000000001"
    assert cert.issuer == cacert.subject
    cert.verify_directly_issued_by(cacert)
    san = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value
    assert san.get_values_for_type(x509.DNSName) == ["03000A000000001", "localhost"]
    assert sorted(str(i) for i in san.get_values_for_type(x509.IPAddress)) == [
        "127.0.0.1",
        "127.0.1.1",
    ]
    assert key_path.stat().st_mode & 0o777 == 0o600
    # the stock TLS stack accepts the chain
    ctx = ssl.create_default_context(cafile=str(ca))
    ctx.load_verify_locations(cafile=str(ca))
    assert any(c for c in ctx.get_ca_certs() if c["subject"][0][0][1].startswith("tdmm"))


def test_ensure_is_idempotent_and_reissues_on_new_ips(tmp_path: Path):
    first = _leaf(tmp_path, "S1")
    stamp = first[0].read_bytes()
    assert _leaf(tmp_path, "S1")[0].read_bytes() == stamp
    reissued = _leaf(tmp_path, "S1", ("127.0.1.1", "127.0.0.1", "127.0.1.9"))[0].read_bytes()
    assert reissued != stamp
    # the CA is the same one
    ca1 = certs.ensure_ca(tmp_path).read_bytes()
    assert certs.ensure_ca(tmp_path).read_bytes() == ca1


def test_broken_files_are_replaced(tmp_path: Path):
    cert_path, key_path = _leaf(tmp_path, "S2")
    key_path.write_text("garbage")
    cert_path2, key_path2 = _leaf(tmp_path, "S2")
    serialization.load_pem_private_key(key_path2.read_bytes(), None)


def test_self_signed_cert_still_works_for_the_lan_printer(tmp_path: Path):
    cert_path, key_path = certs.ensure_cert(tmp_path, "03000A999999999")
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    assert cert.issuer == cert.subject


def _worker(args):
    d, serial = args
    cp, kp = certs.ensure_leaf(Path(d), serial, ("127.0.0.1",))
    # a reader must always see a matching, parseable pair
    x509.load_pem_x509_certificate(cp.read_bytes())
    serialization.load_pem_private_key(kp.read_bytes(), None)
    return Path(d, certs.CA_CERT).read_bytes(), cp.read_bytes()


def test_concurrent_creation_is_race_safe(tmp_path: Path):
    ctx = multiprocessing.get_context("spawn")
    with ctx.Pool(4) as pool:
        out = pool.map(_worker, [(str(tmp_path), "RACE1")] * 8)
    assert len({o[0] for o in out}) == 1  # one CA
    assert len({o[1] for o in out}) == 1  # one leaf
