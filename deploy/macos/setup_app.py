"""py2app config for the "Finance Dashboard.app" launcher - run via build_app.sh, not directly.

Built in alias mode (`py2app -A`): the bundle gets a real app executable (so the Dock
and Cmd+Tab show "Finance Dashboard" with our icon, not "Python") but contains no copy
of the code - it runs desktop.py from this repo with the .venv interpreter it was
built with. Code changes apply on the next launch without a rebuild.
"""

import os

from setuptools import setup

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ICON = os.environ["FINANCE_APP_ICNS"]  # rendered from icon.svg by build_app.sh


setup(
    name="Finance Dashboard",
    app=[os.path.join(REPO, "desktop.py")],
    options={
        "py2app": {
            "iconfile": ICON,
            "argv_emulation": False,
            "plist": {
                "CFBundleName": "Finance Dashboard",
                "CFBundleDisplayName": "Finance Dashboard",
                "CFBundleIdentifier": "local.finance-dashboard",
                "CFBundleShortVersionString": "1.0",
                "CFBundleVersion": "1.0",
                "LSMinimumSystemVersion": "11.0",
                "LSArchitecturePriority": ["arm64", "x86_64"],
                "NSHighResolutionCapable": True,
            },
        }
    },
)
