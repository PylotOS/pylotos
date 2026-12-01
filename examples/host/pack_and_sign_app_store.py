#!/usr/bin/env python3
"""Host-side `.pylot-app` Bundle Packager & Signed `apps-index.json` Generator Demo.

Demonstrates Phase 3B App Store packaging:
1. Packs a MicroPython app into a self-contained `.pylot-app` JSON bundle with SHA-256 digests.
2. Builds an `apps-index.json` catalog declaring required hardware capabilities (`caps`, `chips`).
3. Signs the catalog with an ephemeral ECDSA-P256 keypair (`tools.sign_release`).

Usage:
    python3 examples/host/pack_and_sign_app_store.py --out /tmp/demo_store
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.sign_release import generate_keypair, sign_sha256_digest, verify_sha256_digest  # noqa: E402

SAMPLE_APP_CODE = b'''"""Sample packaged App Store application."""
import pylotos.ui as ui

st = ui.State(clicks=0)
app = ui.App("Store Demo", state=st, screens=[
    ui.Screen("Main", children=[
        ui.Metric("Clicks", st.bind("clicks")),
        ui.Button("Tap", on_click=lambda: setattr(st, "clicks", st.clicks + 1)),
    ]),
])

async def run(cv):
    await app.run_async(cv)
'''


def build_demo_store(out_dir: Path) -> dict[str, str]:
    """Create a `.pylot-app` bundle and ECDSA-signed `apps-index.json` in `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    priv_pem = out_dir / "store_signing_key.pem"
    pub_pem = out_dir / "store_signing_pub.pem"
    generate_keypair(priv_pem, pub_pem)

    bundle = {
        "format": "pylot-app-v1",
        "id": "store_demo",
        "name": "Store Demo Counter",
        "version": "1.0.0",
        "entry": "store_demo/main.py",
        "caps": ["display"],
        "files": [
            {
                "path": "store_demo/main.py",
                "sha256": hashlib.sha256(SAMPLE_APP_CODE).hexdigest(),
                "content_b64": base64.b64encode(SAMPLE_APP_CODE).decode("ascii"),
            }
        ],
    }
    bundle_bytes = (json.dumps(bundle, indent=2) + "\n").encode("utf-8")
    bundle_sha = hashlib.sha256(bundle_bytes).hexdigest()
    bundle_path = out_dir / "store_demo-1.0.0.pylot-app"
    bundle_path.write_bytes(bundle_bytes)

    apps_list = [
        {
            "id": "store_demo",
            "name": "Store Demo Counter",
            "version": "1.0.0",
            "caps": ["display"],
            "chips": ["esp32", "esp32s3", "esp32c3", "esp32c6"],
            "size_bytes": len(bundle_bytes),
            "sha256": bundle_sha,
            "url": "./store_demo-1.0.0.pylot-app",
        }
    ]
    canonical = json.dumps(apps_list, sort_keys=True, separators=(",", ":")).encode("utf-8")
    cat_sha = hashlib.sha256(canonical).hexdigest()
    sig_hex = sign_sha256_digest(priv_pem, cat_sha)
    assert verify_sha256_digest(pub_pem, cat_sha, sig_hex)

    index_doc = {
        "schema": "pylotos-apps-index-v1",
        "apps": apps_list,
        "catalog_sha256": cat_sha,
        "signature_ecdsa_p256": sig_hex,
    }
    index_path = out_dir / "apps-index.json"
    index_path.write_text(json.dumps(index_doc, indent=2) + "\n", encoding="utf-8")
    return {"bundle": str(bundle_path), "index": str(index_path), "sha256": bundle_sha}


def main() -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(description="Build a signed PylotOS App Store demo bundle.")
    parser.add_argument("--out", type=Path, default=Path("/tmp/pylotos_demo_store"))
    args = parser.parse_args()
    info = build_demo_store(args.out.resolve())
    print(f"Created signed App Store catalog: {info['index']} (bundle sha256={info['sha256'][:16]}...)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
