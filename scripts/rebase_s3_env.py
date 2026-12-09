#!/usr/bin/env python3
"""Rebase the public S3 configuration and exact ingress behavior."""
from pathlib import Path
import sys


def rebase(root: Path, patch: Path) -> None:
    env = root / ".env.example"
    text = env.read_text()
    mail = patch.read_text()
    header = "diff --git a/.env.example b/.env.example\n"
    if mail.count(header) != 1:
        raise ValueError("S3 mail must contain one .env.example diff")
    chunk = mail.split(header, 1)[1].split("\ndiff --git ", 1)[0]
    added = [line[1:] for line in chunk.splitlines()
             if line.startswith("+") and not line.startswith("+++")]
    if not any("S3_ACCESS_KEY" in line for line in added):
        raise ValueError("S3 configuration hunk missing")
    if "# S3_ACCESS_KEY" in text:
        raise ValueError("S3 configuration unexpectedly already exists in upstream")
    marker = "# === Common optional Settings"
    if text.count(marker) != 1:
        raise ValueError("Upstream config insertion point is ambiguous")
    env.write_text(text.replace(marker, "\n".join(added) + "\n" + marker))


def replace_once(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    if text.count(old) != 1 or new in text:
        raise ValueError(f"Unexpected S3 rebase context: {path}")
    path.write_text(text.replace(old, new, 1))


def rebase_initial(root: Path, patch: Path) -> None:
    rebase(root, patch)
    # Apply the original storage-provider hunks without depending on nearby
    # upstream layout props (e.g. the Sentry environment in Postiz 2.26.2).
    for area in ("app", "extension", "provider"):
        layout = root / f"apps/frontend/src/app/({area})/layout.tsx"
        replace_once(layout,
                     "process.env.STORAGE_PROVIDER! as 'local' | 'cloudflare'",
                     "process.env.STORAGE_PROVIDER! as 'local' | 'cloudflare' | 's3'")
        replace_once(
            layout,
            "cloudflareUrl={process.env.CLOUDFLARE_BUCKET_URL || ''}",
            '''cloudflareUrl={
            process.env.STORAGE_PROVIDER === 's3'
              ? process.env.S3_BUCKET_URL || ''
              : process.env.STORAGE_PROVIDER === 'cloudflare'
              ? process.env.CLOUDFLARE_BUCKET_URL || ''
              : ''
          }'''
        )
    replace_once(
        root / "apps/frontend/src/components/media/new.uploader.tsx",
        "useCloudflare: storageProvider === 'cloudflare' ? 'true' : 'false',",
        "useCloudflare: (storageProvider === 'cloudflare' || storageProvider === 's3') ? 'true' : 'false',",
    )
    factory = root / "libraries/nestjs-libraries/src/upload/upload.factory.ts"
    replace_once(factory, "export class UploadFactory {",
                 "import { S3Storage } from './s3.storage';\n\nexport class UploadFactory {")
    replace_once(
        factory,
        "      default:\n        throw new Error(`Invalid storage type ${storageProvider}`);",
        """      case 's3':
        return new S3Storage(
          process.env.S3_ACCESS_KEY!,
          process.env.S3_SECRET_KEY!,
          process.env.S3_REGION!,
          process.env.S3_BUCKET!,
          process.env.S3_BUCKET_URL!,
          process.env.S3_ENDPOINT
        );
      default:
        throw new Error(`Invalid storage type ${storageProvider}`);""",
    )
    replace_once(
        root / "libraries/react-shared-libraries/src/helpers/uppy.upload.ts",
        "    case 'cloudflare':",
        "    case 's3':\n    case 'cloudflare':",
    )


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        raise SystemExit("usage: rebase_s3_env.py <upstream> <mail.diff> [--initial]")
    if len(sys.argv) == 4 and sys.argv[3] != "--initial":
        raise SystemExit("unknown rebase mode")
    (rebase_initial if len(sys.argv) == 4 else rebase)(Path(sys.argv[1]), Path(sys.argv[2]))
