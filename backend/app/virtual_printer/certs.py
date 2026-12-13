"""TLS certificates for the virtual printers (CN = serial).

Two kinds, both generated once into a persistent directory (a compose volume):

* ``ensure_cert``: a self-signed certificate. Enough for Bambu Studio and the LAN virtual
  printer, which accept any certificate on a LAN printer.
* ``ensure_ca`` + ``ensure_leaf``: a private CA and leaves it signs. The OrcaSlicer sidecar
  runs Bambu's closed networking plugin, which DOES verify the printer's certificate against
  ``resources/cert/printer.cer``; the provision service gives it the CA to append there.

Creation is race-safe across processes (api, proxy): a ``flock`` serialises it and files are
written to a temp name and renamed, so a reader never sees a half-written key or certificate.
"""

from __future__ import annotations

import fcntl
import ipaddress
import os
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.types import PrivateKeyTypes
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_CERT, CA_KEY = "ca.crt", "ca.key"
_RENEW_BEFORE = timedelta(days=30)


def _pem_key(key: rsa.RSAPrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )


def _write_atomic(path: Path, data: bytes, mode: int) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextmanager
def _locked(cert_dir: Path) -> Iterator[None]:
    cert_dir.mkdir(parents=True, exist_ok=True)
    with open(cert_dir / ".lock", "a+b") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _fresh(cert_path: Path, key_path: Path) -> bool:
    if not (cert_path.exists() and key_path.exists()):
        return False
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        serialization.load_pem_private_key(key_path.read_bytes(), None)
    except ValueError:
        return False
    return cert.not_valid_after_utc > datetime.now(UTC) + _RENEW_BEFORE


def _store(cert_path: Path, key_path: Path, cert: x509.Certificate, key: rsa.RSAPrivateKey) -> None:
    _write_atomic(key_path, _pem_key(key), 0o600)
    _write_atomic(cert_path, cert.public_bytes(serialization.Encoding.PEM), 0o644)


def ensure_cert(cert_dir: Path, serial: str) -> tuple[Path, Path]:
    """Self-signed certificate (CN = serial); regenerated near expiry."""
    cert_path, key_path = cert_dir / f"{serial}.crt", cert_dir / f"{serial}.key"
    with _locked(cert_dir):
        if _fresh(cert_path, key_path):
            return cert_path, key_path
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name(
            [
                x509.NameAttribute(NameOID.COMMON_NAME, serial),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "tdmm virtual printer"),
            ]
        )
        now = datetime.now(UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(serial)]), critical=False)
            .sign(key, hashes.SHA256())
        )
        _store(cert_path, key_path, cert, key)
    return cert_path, key_path


def _load_ca(cert_dir: Path) -> tuple[PrivateKeyTypes, x509.Certificate] | None:
    cp, kp = cert_dir / CA_CERT, cert_dir / CA_KEY
    if not _fresh(cp, kp):
        return None
    return (
        serialization.load_pem_private_key(kp.read_bytes(), None),
        x509.load_pem_x509_certificate(cp.read_bytes()),
    )


def _ensure_ca_locked(cert_dir: Path) -> tuple[PrivateKeyTypes, x509.Certificate]:
    loaded = _load_ca(cert_dir)
    if loaded is not None:
        return loaded
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    skid = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    name = x509.Name(
        [
            x509.NameAttribute(
                NameOID.COMMON_NAME, f"tdmm virtual printer CA {skid.digest.hex()[:8].upper()}"
            )
        ]
    )
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=7300))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(skid, critical=False)
        .sign(key, hashes.SHA256())
    )
    _store(cert_dir / CA_CERT, cert_dir / CA_KEY, cert, key)
    return key, cert


def ensure_ca(cert_dir: Path) -> Path:
    """Create the CA when missing (or near expiry); returns the CA certificate path."""
    with _locked(cert_dir):
        _ensure_ca_locked(cert_dir)
    return cert_dir / CA_CERT


def ensure_leaf(
    cert_dir: Path, serial: str, ips: Sequence[str] = ("127.0.0.1",)
) -> tuple[Path, Path]:
    """Certificate for ``serial`` signed by the CA: CN = serial, SAN = serial, localhost
    and ``ips`` (the loopback address the plugin dials). Reissued when the SANs change."""
    cert_path, key_path = cert_dir / f"{serial}.crt", cert_dir / f"{serial}.key"
    with _locked(cert_dir):
        ca_key, ca = _ensure_ca_locked(cert_dir)
        wanted = {str(ipaddress.ip_address(i)) for i in ips}
        if _fresh(cert_path, key_path):
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            have: set[str] = set()
            try:
                san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                have = {str(i) for i in san.get_values_for_type(x509.IPAddress)}
                signed_by_ca = cert.issuer == ca.subject
            except x509.ExtensionNotFound:
                signed_by_ca = False
            if signed_by_ca and wanted <= have:
                return cert_path, key_path
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.now(UTC)
        san_names: list[x509.GeneralName] = [x509.DNSName(serial), x509.DNSName("localhost")]
        san_names += [x509.IPAddress(ipaddress.ip_address(i)) for i in sorted(wanted)]
        skid = ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, serial)]))
            .issuer_name(ca.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(max(now - timedelta(days=1), ca.not_valid_before_utc))
            .not_valid_after(min(now + timedelta(days=3650), ca.not_valid_after_utc))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName(san_names), critical=False)
            .add_extension(
                x509.ExtendedKeyUsage(
                    [ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]
                ),
                critical=False,
            )
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=True,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(skid),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )
        _store(cert_path, key_path, cert, key)
    return cert_path, key_path
