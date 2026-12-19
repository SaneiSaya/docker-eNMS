"""Write disposable-only Compose fixture credentials (never print them to CI logs)."""
from base64 import urlsafe_b64encode
from os import open as open_file
from pathlib import Path
from secrets import token_bytes, token_hex
import sys

path = Path(sys.argv[1])
keys = (
    "ENMS_DB_PASSWORD",
    "ENMS_DB_ROOT_PASSWORD",
    "SCHEDULER_DB_PASSWORD",
    "SCHEDULER_DB_ROOT_PASSWORD",
    "ENMS_SECRET_KEY",
    "ENMS_ADMIN_PASSWORD",
    "ENMS_REDIS_PASSWORD",
    "SCHEDULER_API_TOKEN",
)
content = [f"{key}={token_hex(32)}\n" for key in keys]
content.append(f"FERNET_KEY={urlsafe_b64encode(token_bytes(32)).decode()}\n")
with open(path, "x", encoding="utf-8", opener=lambda name, flags: open_file(name, flags, 0o600)) as env:
    env.writelines(content)
