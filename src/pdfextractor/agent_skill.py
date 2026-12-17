"""Manage the packaged skill in the selected client's user directory."""

import os
import stat
from collections.abc import Callable
from enum import StrEnum
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

from pdfextractor.paths import home_directory, user_path


class Agent(StrEnum):
    CODEX = "codex"
    CLAUDE = "claude"


def skill_location(agent: Agent) -> tuple[Path, Path]:
    """Return the trusted root and its unresolved skill destination."""
    if agent == Agent.CLAUDE and (override := os.environ.get("CLAUDE_CONFIG_DIR")):
        root = user_path(override).absolute()
        return root, root / "skills" / "pdfextractor" / "SKILL.md"
    root = home_directory()
    config = ".agents" if agent == Agent.CODEX else ".claude"
    return root, root / config / "skills" / "pdfextractor" / "SKILL.md"


class SkillConflict(Exception):
    """The destination contains something setup must preserve."""


def _ordinary_entry(path: Path) -> os.stat_result | None:
    """Inspect an entry without following links below the trusted root."""
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(entry.st_mode) or (
        getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise SkillConflict(f"Unexpected link at {path}.")
    return entry


def _matching_skill(
    root: Path, directories: list[Path], destination: Path, content: bytes,
) -> bool:
    """Recognize an existing skill or refuse to touch an occupied destination."""
    try:
        root_entry = root.stat()
    except FileNotFoundError:
        if root.is_symlink():
            raise SkillConflict(f"The client configuration directory links to a missing path at {root}.")
        return False
    except NotADirectoryError:
        raise SkillConflict(f"Expected a directory at {root}.") from None
    if not stat.S_ISDIR(root_entry.st_mode):
        raise SkillConflict(f"Expected a directory at {root}.")

    for directory in directories:
        entry = _ordinary_entry(directory)
        if entry is None:
            return False
        if not stat.S_ISDIR(entry.st_mode):
            raise SkillConflict(f"Expected a directory at {directory}.")
    entry = _ordinary_entry(destination)
    entries = list(destination.parent.iterdir())
    if entry is None and not entries:
        return False
    if entry is None or not stat.S_ISREG(entry.st_mode) or len(entries) != 1:
        raise SkillConflict(f"Unexpected content at {destination.parent}.")

    linked = entry.st_nlink > 1
    if linked and not _retained_staging_link(destination, entry):
        raise SkillConflict(f"Unexpected hard link at {destination}.")
    if destination.read_bytes() != content:
        if linked:
            raise SkillConflict(
                f"Existing content at {destination} differs from the packaged skill "
                "and remains linked to a previous setup's staging file."
            )
        raise SkillConflict(
            f"Existing content at {destination} differs from the packaged skill. "
            "After reviewing the copy and approving its replacement, back up the entire "
            f"directory {destination.parent} by moving it to a new location outside the client's "
            "skill search paths, then retry setup."
        )
    return True


def _retained_staging_link(destination: Path, entry: os.stat_result) -> bool:
    """Recognize a complete copy after interruption between linking and cleanup."""
    if entry.st_nlink != 2:
        return False
    for staging in destination.parent.parent.glob(".pdfextractor-*"):
        stage_dir = _ordinary_entry(staging)
        if stage_dir is None or not stat.S_ISDIR(stage_dir.st_mode):
            continue
        stage_file = _ordinary_entry(staging / "skill.tmp")
        if stage_file is not None and os.path.samestat(stage_file, entry):
            return True
    return False


def set_up_skill(
    root: Path, destination: Path, *, dry_run: bool, confirm: Callable[[], bool] | None = None,
) -> str:
    """Plan or install one skill without replacing entries in the user's profile."""
    depth = len(destination.relative_to(root).parts)
    directories = list(reversed(destination.parents[:depth - 1]))
    content = files("pdfextractor").joinpath("skill", "SKILL.md").read_bytes()
    matching = _matching_skill(root, directories, destination, content)
    if dry_run:
        return "planned"
    if matching:
        return "unchanged"
    if confirm is not None and not confirm():
        return "not_run"

    root.mkdir(parents=True, exist_ok=True)
    for directory in directories:
        try:
            directory.mkdir()
        except FileExistsError:
            entry = _ordinary_entry(directory)
            if entry is None or not stat.S_ISDIR(entry.st_mode):
                raise SkillConflict(f"Expected a directory at {directory}.") from None

    # Stage beside the skill folder so neither a client nor a reader can load a partial skill.
    # Recheck the path before linking. The final link never replaces a late arrival.
    published = False
    try:
        with TemporaryDirectory(
            prefix=".pdfextractor-", dir=destination.parent.parent, ignore_cleanup_errors=True,
        ) as staging:
            staged = Path(staging) / "skill.tmp"
            staged.write_bytes(content)
            if _matching_skill(root, directories, destination, content):
                raise SkillConflict(f"A competing setup created {destination}.")
            try:
                os.link(staged, destination)
                published = True
            except FileExistsError as error:
                raise SkillConflict(f"A competing write occupied {destination}.") from error
            except KeyboardInterrupt:
                # The signal may arrive after the link has already completed.
                try:
                    published = os.path.samestat(staged.lstat(), destination.lstat())
                except FileNotFoundError:
                    published = False
                if not published:
                    raise
    except KeyboardInterrupt:
        if not published:
            raise
    return "installed"
