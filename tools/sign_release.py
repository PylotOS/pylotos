#!/usr/bin/env python3
"""ECDSA-P256 (`secp256r1` / ES256) release signing & verification CLI for PylotOS (`asym-v1`).

Uses the system `openssl` CLI (zero third-party Python crypto dependencies) to:
1. Generate ECDSA P-256 signing keypairs (`keygen`).
2. Sign individual SHA-256 firmware digests into fixed 64-byte IEEE P1363 `r||s`
   hex strings (128 lowercase hex chars) matching `PYLOT_NVS_KEY_TARGET_SIG`.
3. Sign and verify multi-board `manifest.json` files (signing every board's
   `ota_sha256`, every 4-SoC recovery `sha256`, and the canonical manifest payload).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

SIG_DOMAIN_PREFIX = "pylotos-ota-v1:"


def _der_to_raw_rs(der: bytes) -> bytes:
    """Convert an ASN.1 DER ECDSA P-256 signature (`SEQUENCE { INTEGER r, s }`) to 64-byte `r||s`."""
    if len(der) < 8 or der[0] != 0x30:
        raise ValueError("Invalid DER ECDSA signature header")
    idx = 2 if der[1] < 0x80 else 2 + (der[1] & 0x7F)
    coords: list[bytes] = []
    for _ in range(2):
        if idx + 2 > len(der) or der[idx] != 0x02:
            raise ValueError("Expected ASN.1 INTEGER in ECDSA signature")
        ilen = der[idx + 1]
        idx += 2
        raw = der[idx : idx + ilen]
        idx += ilen
        raw = raw.lstrip(b"\x00")
        if len(raw) > 32:
            raise ValueError("ECDSA P-256 scalar exceeds 32 bytes")
        coords.append(raw.rjust(32, b"\x00"))
    return coords[0] + coords[1]


def _raw_rs_to_der(raw_rs: bytes) -> bytes:
    """Convert a 64-byte IEEE P1363 `r||s` ECDSA P-256 signature back to ASN.1 DER."""
    if len(raw_rs) != 64:
        raise ValueError("Raw ECDSA P-256 signature must be exactly 64 bytes")

    def _enc_int(val: bytes) -> bytes:
        stripped = val.lstrip(b"\x00") or b"\x00"
        if stripped[0] & 0x80:
            stripped = b"\x00" + stripped
        return bytes([0x02, len(stripped)]) + stripped

    body = _enc_int(raw_rs[:32]) + _enc_int(raw_rs[32:])
    return bytes([0x30, len(body)]) + body


def generate_keypair(priv_path: Path, pub_path: Path) -> None:
    """Generate a new ECDSA P-256 (`prime256v1`) PEM private/public keypair."""
    priv_path.parent.mkdir(parents=True, exist_ok=True)
    pub_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(priv_path)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(priv_path), "-pubout", "-out", str(pub_path)],
        check=True,
        capture_output=True,
    )


def pubkey_sha256(pub_pem_path: Path) -> str:
    """Return the lowercase SHA-256 hex fingerprint of a PEM public key's DER bytes."""
    der = subprocess.check_output(
        ["openssl", "pkey", "-pubin", "-in", str(pub_pem_path), "-outform", "DER"],
        stderr=subprocess.DEVNULL,
    )
    return hashlib.sha256(der).hexdigest()


def sign_message_rs_hex(priv_pem_path: Path, message: bytes) -> str:
    """Sign `message` with ECDSA-P256 SHA-256 and return a 128-char lowercase `r||s` hex string."""
    with tempfile.NamedTemporaryFile(delete=False) as mf, tempfile.NamedTemporaryFile(
        delete=False
    ) as sf:
        mpath = Path(mf.name)
        spath = Path(sf.name)
    try:
        mpath.write_bytes(message)
        subprocess.run(
            [
                "openssl",
                "dgst",
                "-sha256",
                "-sign",
                str(priv_pem_path),
                "-out",
                str(spath),
                str(mpath),
            ],
            check=True,
            capture_output=True,
        )
        return _der_to_raw_rs(spath.read_bytes()).hex()
    finally:
        mpath.unlink(missing_ok=True)
        spath.unlink(missing_ok=True)


def verify_message_rs_hex(pub_pem_path: Path, message: bytes, sig_hex: str) -> bool:
    """Verify a 128-char `r||s` ECDSA-P256 hex signature over `message`."""
    try:
        raw_rs = bytes.fromhex(sig_hex.strip())
        der = _raw_rs_to_der(raw_rs)
    except ValueError:
        return False

    with tempfile.NamedTemporaryFile(delete=False) as mf, tempfile.NamedTemporaryFile(
        delete=False
    ) as sf:
        mpath = Path(mf.name)
        spath = Path(sf.name)
    try:
        mpath.write_bytes(message)
        spath.write_bytes(der)
        proc = subprocess.run(
            [
                "openssl",
                "dgst",
                "-sha256",
                "-verify",
                str(pub_pem_path),
                "-signature",
                str(spath),
                str(mpath),
            ],
            capture_output=True,
        )
        return proc.returncode == 0
    finally:
        mpath.unlink(missing_ok=True)
        spath.unlink(missing_ok=True)


def sign_sha256_digest(priv_pem_path: Path, sha256_hex: str) -> str:
    """Sign a 64-char firmware SHA-256 hex digest using the domain-separated OTA prefix."""
    clean = sha256_hex.strip().lower()
    if len(clean) != 64 or any(c not in "0123456789abcdef" for c in clean):
        raise ValueError(f"Invalid SHA-256 hex digest: {sha256_hex!r}")
    return sign_message_rs_hex(priv_pem_path, (SIG_DOMAIN_PREFIX + clean).encode("ascii"))


def verify_sha256_digest(pub_pem_path: Path, sha256_hex: str, sig_hex: str) -> bool:
    """Verify a 128-char `r||s` ECDSA-P256 signature over a 64-char firmware SHA-256 hex digest."""
    clean = sha256_hex.strip().lower()
    if len(clean) != 64 or any(c not in "0123456789abcdef" for c in clean):
        return False
    return verify_message_rs_hex(pub_pem_path, (SIG_DOMAIN_PREFIX + clean).encode("ascii"), sig_hex)


def _canonical_manifest_bytes(manifest: dict) -> bytes:
    """Serialize `manifest` canonically excluding the outer `signature` envelope."""
    copy = {k: v for k, v in manifest.items() if k != "signature"}
    return json.dumps(copy, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_manifest(manifest_path: Path, priv_pem_path: Path, pub_pem_path: Path) -> dict:
    """Sign every board/recovery digest and the canonical `manifest.json` envelope in-place."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in (manifest.get("boards") or {}).values():
        if entry.get("ota_sha256"):
            entry["ota_sig"] = sign_sha256_digest(priv_pem_path, entry["ota_sha256"])
        for ventry in (entry.get("variants") or {}).values():
            if ventry.get("ota_sha256"):
                ventry["ota_sig"] = sign_sha256_digest(priv_pem_path, ventry["ota_sha256"])
    for rentry in (manifest.get("recovery") or {}).values():
        if rentry.get("sha256"):
            rentry["sig"] = sign_sha256_digest(priv_pem_path, rentry["sha256"])

    manifest["signature"] = {
        "alg": "ES256",
        "pubkey_sha256": pubkey_sha256(pub_pem_path),
        "sig": sign_message_rs_hex(priv_pem_path, _canonical_manifest_bytes(manifest)),
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def verify_manifest(manifest_path: Path, pub_pem_path: Path) -> bool:
    """Verify the canonical manifest signature and every embedded board/recovery digest signature."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    sig_env = manifest.get("signature")
    if not isinstance(sig_env, dict) or sig_env.get("alg") != "ES256":
        return False
    if sig_env.get("pubkey_sha256") != pubkey_sha256(pub_pem_path):
        return False
    if not verify_message_rs_hex(
        pub_pem_path, _canonical_manifest_bytes(manifest), str(sig_env.get("sig", ""))
    ):
        return False

    for entry in (manifest.get("boards") or {}).values():
        if entry.get("ota_sha256"):
            if not verify_sha256_digest(
                pub_pem_path, entry["ota_sha256"], str(entry.get("ota_sig", ""))
            ):
                return False
        for ventry in (entry.get("variants") or {}).values():
            if ventry.get("ota_sha256"):
                if not verify_sha256_digest(
                    pub_pem_path, ventry["ota_sha256"], str(ventry.get("ota_sig", ""))
                ):
                    return False
    for rentry in (manifest.get("recovery") or {}).values():
        if rentry.get("sha256"):
            if not verify_sha256_digest(
                pub_pem_path, rentry["sha256"], str(rentry.get("sig", ""))
            ):
                return False
    return True


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `python3 tools/sign_release.py`."""
    parser = argparse.ArgumentParser(description="Sign or verify PylotOS ECDSA-P256 OTA releases.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_kg = sub.add_parser("keygen", help="Generate a new ECDSA-P256 release signing keypair")
    p_kg.add_argument("--priv", type=Path, required=True)
    p_kg.add_argument("--pub", type=Path, required=True)

    p_sm = sub.add_parser("sign-manifest", help="Sign manifest.json and all asset digests")
    p_sm.add_argument("--manifest", type=Path, required=True)
    p_sm.add_argument("--priv", type=Path, required=True)
    p_sm.add_argument("--pub", type=Path, required=True)

    p_vm = sub.add_parser("verify-manifest", help="Verify manifest.json and all asset signatures")
    p_vm.add_argument("--manifest", type=Path, required=True)
    p_vm.add_argument("--pub", type=Path, required=True)

    args = parser.parse_args(argv)
    if args.cmd == "keygen":
        generate_keypair(args.priv, args.pub)
        print(f"Generated ECDSA-P256 keypair (pubkey sha256={pubkey_sha256(args.pub)[:16]}...)")
    elif args.cmd == "sign-manifest":
        res = sign_manifest(args.manifest, args.priv, args.pub)
        print(f"Signed {args.manifest} ({len(res.get('boards', {}))} board(s), alg=ES256)")
    elif args.cmd == "verify-manifest":
        if not verify_manifest(args.manifest, args.pub):
            raise SystemExit("Signature verification FAILED")
        print(f"Verified {args.manifest} (ES256 OK)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
