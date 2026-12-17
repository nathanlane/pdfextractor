"""Interpret user-entered filesystem paths before pathlib normalizes them."""

import os
from pathlib import Path, PureWindowsPath


def home_directory() -> Path:
    """Return the current user's absolute home directory."""
    try:
        # On POSIX, Python otherwise treats an explicitly empty HOME as the filesystem root.
        if os.name != "posix" or os.environ.get("HOME") != "":
            home = Path.home()
            if home.is_absolute() and home.is_dir():
                return home
    except (OSError, RuntimeError):
        pass
    raise ValueError(
        "Could not determine an absolute home directory. "
        "Set HOME (USERPROFILE on Windows) to your absolute home directory."
    )


def user_path(value: str, *, relative_to: Path | None = None) -> Path:
    """Reject web URLs and expand only a literal leading current-user home component."""
    # Reject links before pathlib normalizes them and reports can echo signed queries.
    if value.lstrip().lower().startswith(("http://", "https://")):
        raise ValueError("Use a local file or directory path. Web URLs are not supported.")
    if value == "~" or any(
        value.startswith("~" + separator) for separator in (os.sep, os.altsep) if separator
    ):
        # The dot keeps the suffix relative to the home, including a filesystem root.
        return home_directory() / ("." + value[1:])
    path = Path(value)
    if relative_to is not None:
        return relative_to / path
    # Keep a literal ./~/ path unambiguous in previews and downstream commands.
    if path.parts[:1] == ("~",):
        return path.absolute()
    return path


def check_windows_destination(path: Path) -> None:
    """Reject Windows destination names that can change during publication."""
    if os.name != "nt":
        return
    windows_path = PureWindowsPath(path)
    components = windows_path.parts[1:] if windows_path.anchor else windows_path.parts
    if any(part not in {".", ".."} and part.endswith((" ", ".")) for part in components):
        raise ValueError(
            "On Windows, choose a destination without path components ending in a space or period."
        )
