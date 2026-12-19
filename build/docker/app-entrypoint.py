"""Seed persisted Compose configuration, then replace this process with the app."""

from os import execvp, getenv
from pathlib import Path
from sys import argv


def main():
    if getenv("ENMS_DOCKER_MANAGED") == "1":
        target = Path(getenv("SETUP_DIR", "/eNMS/setup"))
        target.mkdir(parents=True, exist_ok=True)
        for source in Path("/eNMS/setup").glob("*.json"):
            dest = target / source.name
            try:
                with dest.open("xb") as config:
                    config.write(source.read_bytes())
            except FileExistsError:
                pass
    execvp(argv[1], argv[1:])


if __name__ == "__main__":
    main()
