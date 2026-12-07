"""LAN内HTTPS接続用のローカル認証局(CA)およびサーバーTLS証明書を自動生成・管理するモジュール。"""

from __future__ import annotations

import datetime
import ipaddress
import os
import socket
import subprocess
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_CERT_SCHEMA_VERSION = "v2-local-ca"
_CA_VALID_DAYS = 3650
_SERVER_VALID_DAYS = 390  # Apple (iOS/iPadOS/macOS) の 398 日以内要件に準拠
_RENEW_BEFORE_DAYS = 30
_CA_CER_FILENAME = "PC-Cast-Local-CA.cer"


def _cert_dir() -> Path:
    from app.paths import get_shared_data_dir

    d = get_shared_data_dir() / "certs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cert_not_valid_after_utc(cert: x509.Certificate) -> datetime.datetime:
    """cryptography のバージョン差異を吸収して証明書の有効期限(UTC)を返す。"""
    dt = getattr(cert, "not_valid_after_utc", None)
    if dt is not None:
        return dt
    return cert.not_valid_after.replace(tzinfo=datetime.timezone.utc)


def _cert_fingerprint_hex(cert: x509.Certificate) -> str:
    """証明書の SHA-256 フィンガープリント（16進大文字・コロン区切り）を返す。"""
    raw = cert.fingerprint(hashes.SHA256()).hex().upper()
    return ":".join(raw[i : i + 2] for i in range(0, len(raw), 2))


def _cert_thumbprint_sha1(cert: x509.Certificate) -> str:
    """Windows certutil 照合用の SHA-1 サムプリント（16進小文字・区切りなし）を返す。"""
    return cert.fingerprint(hashes.SHA1()).hex().lower()


def _load_ca_if_valid(
    ca_cert_path: Path, ca_key_path: Path
) -> tuple[x509.Certificate, rsa.RSAPrivateKey] | None:
    """既存のローカルルートCA証明書・秘密鍵を読み込み、有効であれば返す。"""
    if not ca_cert_path.exists() or not ca_key_path.exists():
        return None
    try:
        ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
        ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
        if not isinstance(ca_key, rsa.RSAPrivateKey):
            return None
        bc = ca_cert.extensions.get_extension_for_class(x509.BasicConstraints).value
        if not bc.ca:
            return None
        now = datetime.datetime.now(datetime.timezone.utc)
        if _cert_not_valid_after_utc(ca_cert) <= now + datetime.timedelta(days=_RENEW_BEFORE_DAYS):
            return None
        return ca_cert, ca_key
    except Exception:
        return None


def _ensure_local_ca_objects() -> tuple[x509.Certificate, rsa.RSAPrivateKey, Path, Path, Path]:
    """
    永続ローカルルートCA（ca_cert.pem, ca_key.pem, PC-Cast-Local-CA.cer）を生成または再利用する。
    """
    cdir = _cert_dir()
    ca_cert_path = cdir / "ca_cert.pem"
    ca_key_path = cdir / "ca_key.pem"
    ca_cer_path = cdir / _CA_CER_FILENAME

    loaded = _load_ca_if_valid(ca_cert_path, ca_key_path)
    if loaded is not None:
        ca_cert, ca_key = loaded
        if not ca_cer_path.exists():
            ca_cer_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.DER))
        return ca_cert, ca_key, ca_cert_path, ca_key_path, ca_cer_path

    host_label = (socket.gethostname() or "WindowsPC").strip()
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, f"PC Cast Server Local CA ({host_label})"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "PC Cast Server"),
        ]
    )

    now = datetime.datetime.now(datetime.timezone.utc)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_subject)
        .issuer_name(ca_subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=_CA_VALID_DAYS))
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
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_key_path.write_bytes(
        ca_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    ca_cert_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    ca_cer_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.DER))

    return ca_cert, ca_key, ca_cert_path, ca_key_path, ca_cer_path


def ensure_local_ca() -> tuple[str, str]:
    """ローカルルートCA証明書(PEM, DER)の存在を保証し、パスを返す。"""
    _, _, ca_cert_path, _, ca_cer_path = _ensure_local_ca_objects()
    return str(ca_cert_path), str(ca_cer_path)


def get_ca_cert_dir() -> Path:
    """証明書保存ディレクトリのパスを返す。"""
    _ensure_local_ca_objects()
    return _cert_dir()


def get_ca_cert_cer_path() -> Path:
    """DER形式のローカルルートCA証明書(.cer)のパスを返す。"""
    _, _, _, _, ca_cer_path = _ensure_local_ca_objects()
    return ca_cer_path


def get_ca_cert_der() -> bytes:
    """DER形式のローカルルートCA証明書バイト列を返す（iOS/iPadOS/Windows/Android向け）。"""
    ca_cert, _, _, _, _ = _ensure_local_ca_objects()
    return ca_cert.public_bytes(serialization.Encoding.DER)


def get_ca_cert_pem() -> bytes:
    """PEM形式のローカルルートCA証明書バイト列を返す。"""
    ca_cert, _, _, _, _ = _ensure_local_ca_objects()
    return ca_cert.public_bytes(serialization.Encoding.PEM)


def get_ca_cert_info() -> dict[str, str]:
    """UI表示用のローカルルートCA情報（名前・フィンガープリント・有効期限・保存パス）を返す。"""
    ca_cert, _, ca_cert_path, _, ca_cer_path = _ensure_local_ca_objects()
    cn_attrs = ca_cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    common_name = str(cn_attrs[0].value) if cn_attrs else "PC Cast Server Local CA"
    expires_utc = _cert_not_valid_after_utc(ca_cert)
    return {
        "common_name": common_name,
        "fingerprint_sha256": _cert_fingerprint_hex(ca_cert),
        "expires_at": expires_utc.strftime("%Y-%m-%d"),
        "pem_path": str(ca_cert_path),
        "cer_path": str(ca_cer_path),
    }


def _is_server_cert_fresh(cert_path: Path) -> bool:
    """既存のサーバー証明書が有効期限に十分な余裕を持っているか確認する。"""
    try:
        server_cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        now = datetime.datetime.now(datetime.timezone.utc)
        return _cert_not_valid_after_utc(server_cert) > now + datetime.timedelta(days=_RENEW_BEFORE_DAYS)
    except Exception:
        return False


def ensure_self_signed_cert(local_ips: list[str]) -> tuple[str, str]:
    """
    指定されたローカルIP群およびホスト名をSANに含むサーバー証明書(cert.pem, key.pem)を
    ローカルルートCAで署名して生成または再利用する。
    """
    ca_cert, ca_key, _, _, _ = _ensure_local_ca_objects()
    cdir = _cert_dir()
    cert_path = cdir / "cert.pem"
    key_path = cdir / "key.pem"
    ips_marker = cdir / "ips.txt"

    normalized_ips = sorted({ip.strip() for ip in local_ips if ip.strip()} | {"127.0.0.1"})
    dns_names = ["localhost"]
    try:
        from app.network import get_mdns_hostname

        mdns_host = get_mdns_hostname()
        if mdns_host:
            dns_names.append(mdns_host)
    except Exception:
        pass
    dns_names = sorted(set(dns_names))

    ca_fp = _cert_fingerprint_hex(ca_cert)
    marker_text = "\n".join([_CERT_SCHEMA_VERSION, f"ca={ca_fp}"] + normalized_ips + dns_names)

    if cert_path.exists() and key_path.exists() and ips_marker.exists():
        try:
            if (
                ips_marker.read_text(encoding="utf-8").strip() == marker_text
                and _is_server_cert_fresh(cert_path)
            ):
                return str(cert_path), str(key_path)
        except Exception:
            pass

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "PC Cast Server Local"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "PC Cast Server"),
        ]
    )

    san_entries: list[x509.GeneralName] = [x509.DNSName(d) for d in dns_names]
    for ip_str in normalized_ips:
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
        except ValueError:
            pass

    now = datetime.datetime.now(datetime.timezone.utc)
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=_SERVER_VALID_DAYS))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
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
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    # サーバー証明書 + ルートCA証明書を連結(fullchain)して書き出す
    fullchain_pem = server_cert.public_bytes(serialization.Encoding.PEM) + ca_cert.public_bytes(
        serialization.Encoding.PEM
    )
    cert_path.write_bytes(fullchain_pem)
    ips_marker.write_text(marker_text, encoding="utf-8")

    return str(cert_path), str(key_path)


def _decode_win_output(raw: bytes | None) -> str:
    """Windowsコマンド出力（CP932 / UTF-8）を安全に文字列へ変換する。"""
    if not raw:
        return ""
    for enc in ("cp932", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def is_ca_installed_on_local_windows() -> bool:
    """このWindows PCの現在のユーザー信頼済みルート証明書ストアにローカルCAが登録済みか確認する。"""
    if sys.platform != "win32":
        return False
    try:
        ca_cert, _, _, _, _ = _ensure_local_ca_objects()
        thumb = _cert_thumbprint_sha1(ca_cert)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["certutil", "-user", "-verifystore", "Root", thumb],
            capture_output=True,
            timeout=10,
            creationflags=creationflags,
        )
        return proc.returncode == 0
    except Exception:
        return False


def install_ca_on_local_windows() -> tuple[bool, str]:
    """
    このWindows PCの現在のユーザー信頼済みルート証明書ストアにローカルCAを登録する。
    ※管理者権限は不要で、Windowsのセキュリティ確認ダイアログで「はい」を押すと登録される。
    """
    if sys.platform != "win32":
        return False, "この機能は Windows 環境でのみ利用できます。"

    try:
        ca_cer_path = get_ca_cert_cer_path()
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["certutil", "-user", "-addstore", "Root", str(ca_cer_path)],
            capture_output=True,
            timeout=60,
            creationflags=creationflags,
        )
        if proc.returncode == 0:
            return (
                True,
                "このPCの信頼済みルート証明書に登録しました。\n"
                "ブラウザ（Chrome / Edge）を再起動すると、HTTPSの警告が表示されなくなります。",
            )
        detail = (_decode_win_output(proc.stderr) or _decode_win_output(proc.stdout)).strip()
        if "キャンセル" in detail or "cancelled" in detail.lower() or "canceled" in detail.lower():
            return False, "証明書の登録がキャンセルされました。"
        return False, f"証明書の登録に失敗しました（code={proc.returncode}）。\n{detail[:300]}"
    except subprocess.TimeoutExpired:
        return False, "証明書の登録確認ダイアログがタイムアウトしました。もう一度お試しください。"
    except Exception as exc:
        return False, f"証明書の登録中にエラーが発生しました: {exc}"
