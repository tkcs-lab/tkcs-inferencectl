"""Read-only inventory. Run with the isolated environment's Python using -I -B."""

from importlib.metadata import distributions
import json
import platform
import re
import sys


def inventory():
    packages = {}
    if sys.prefix == sys.base_prefix:
        raise ValueError("expected an isolated virtual environment")
    for dist in distributions():
        name = re.sub(r"[-_.]+", "-", dist.metadata["Name"]).lower()
        if name in packages or dist.read_text("direct_url.json") is not None:
            raise ValueError(f"review duplicate or direct installation of {name}")
        packages[name] = dist.version
    return dict(implementation=sys.implementation.name, python=platform.python_version(),
                platform=sys.platform + "-" + platform.machine(), packages=packages)


if __name__ == "__main__":
    print(json.dumps(inventory(), sort_keys=True))
