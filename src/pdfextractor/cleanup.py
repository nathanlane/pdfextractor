"""Conservative text cleanup and Markdown checks."""

import json
import os
import subprocess
import sysconfig
from pathlib import Path

from ftfy import fix_encoding


def clean_text(text: str, *, markdown: bool) -> str:
    """Repair mojibake and line endings without rewriting other content."""
    text = fix_encoding(text).replace("\r\n", "\n").replace("\r", "\n")
    if markdown and text:
        # Apply MD047 directly. rumdl's fixer leaves some extra trailing newlines.
        text = text.rstrip("\n") + "\n"
    return text


def markdown_warnings(text: str, path: Path) -> list[dict]:
    """Check text with the installed rumdl and return advisory findings."""
    name = "rumdl.exe" if os.name == "nt" else "rumdl"
    executable = Path(sysconfig.get_path("scripts")) / name
    completed = subprocess.run(
        [
            executable, "check", "--no-config", "--no-cache",
            "--output-format", "json", f"--stdin-filename={path}", "-",
        ],
        input=text.encode("utf-8"), capture_output=True,
    )
    if completed.returncode not in (0, 1):
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"rumdl failed (exit {completed.returncode}). {detail}".rstrip())
    try:
        findings = json.loads(completed.stdout)
        if not isinstance(findings, list) or (completed.returncode == 1 and not findings):
            raise ValueError("Expected a list of findings.")
        return [
            {key: finding[key] for key in ("line", "column", "rule", "message")}
            for finding in findings
        ]
    except (ValueError, KeyError, TypeError) as error:
        raise RuntimeError("rumdl returned invalid diagnostics.") from error
