import json
import os
from pathlib import Path
import subprocess
import sysconfig
import tempfile
import unittest

import pymupdf


RAW_MARKDOWN = (
    "<!-- page: 1 -->\r\n"
    "\r\n"
    "# Findings\r\n"
    "\r\n"
    "### Estimates\r\n"
    "\r\n"
    "1990-\r\n"
    "1999\r\n"
    "-12.3\r\n"
    "45\r\n"
    "Confidence interval repeated in the appendix.\r\n"
    "Confidence interval repeated in the appendix.\r\n"
    "\r\n"
    "| Country | Estimate |\r\n"
    "| --- | --- |\r\n"
    "| Perú | -12.3 |\r\n"
    "\r\n"
    "<!-- page: 2 -->\r"
    "\r"
    "“Full-width ＡＢＣ” &amp; ‘citations’ [1] [^2].\r\n"
    "\r\n"
    "[^2]: Müller’s cafÃ© study.  "
)


class CleanupCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.papers = self.root / "papers"
        self.papers.mkdir()
        for directory in (self.root, self.papers):
            (directory / ".rumdl.toml").write_text(
                '[global]\ndisable = ["MD001", "MD047"]\n', encoding="utf-8"
            )
            (directory / ".mdformat.toml").write_text("wrap = 12\n", encoding="utf-8")

    def run_cli(self, command, *args, json_output=True, profile=None):
        name = "pdfextractor.exe" if os.name == "nt" else "pdfextractor"
        executable = Path(sysconfig.get_path("scripts")) / name
        flags = ["--json"] if json_output else []
        return subprocess.run(
            [executable, command, "--non-interactive", *flags, *args],
            cwd=self.papers,
            env={
                "PATH": os.defpath,
                "HOME": str(self.root if profile is None else profile),
                "USERPROFILE": str(self.root if profile is None else profile),
                "XDG_CONFIG_HOME": str(self.root / "config"),
                "NO_COLOR": "1",
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def snapshot(self):
        return {
            path.relative_to(self.root): path.read_bytes() if path.is_file() else None
            for path in self.root.rglob("*")
        }

    def test_late_unresolvable_home_stops_every_lint_repair(self):
        source = self.papers / "study.md"
        original = RAW_MARKDOWN.encode("utf-8")
        for json_output in (False, True):
            with self.subTest(json_output=json_output):
                source.write_bytes(original)
                run = self.run_cli(
                    "lint", "--fix", source.name, "~/later.md",
                    json_output=json_output, profile="relative-home",
                )
                self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
                if json_output:
                    report = json.loads(run.stdout)
                    self.assertEqual(report["results"], [])
                    message = report["error"]
                else:
                    message = run.stderr
                self.assertIn("absolute home directory", message)
                self.assertIn("HOME", message)
                self.assertEqual(source.read_bytes(), original)

    def test_lint_fix_reports_an_unwritable_in_place_destination(self):
        source = self.papers / "study.md"
        original = RAW_MARKDOWN.encode("utf-8")
        source.write_bytes(original)
        self.papers.chmod(0o555)
        self.addCleanup(self.papers.chmod, 0o755)
        if os.access(self.papers, os.W_OK):
            self.skipTest("test requires permission checks on read-only directories")

        run = self.run_cli("lint", "--fix", source.name)

        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertIn("Make the file and its folder writable", result["error"])
        self.assertEqual(source.read_bytes(), original)

    def test_lint_style_findings_are_advisory_and_report_only(self):
        source = self.papers / "study.md"
        source.write_bytes(RAW_MARKDOWN.encode("utf-8"))
        before = self.snapshot()

        run = self.run_cli("lint", source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["input"], "study.md")
        self.assertIn("MD001", {warning["rule"] for warning in result["warnings"]})
        self.assertIn("MD047", {warning["rule"] for warning in result["warnings"]})
        self.assertIn("MD001", run.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_preview_and_fix_preserve_source_evidence_with_conflicting_configs(self):
        source = self.papers / "study.md"
        source.write_bytes(RAW_MARKDOWN.encode("utf-8") + b"\r\n\r\n")
        before = self.snapshot()

        preview = self.run_cli("lint", "--fix", "--dry-run", source.name)

        self.assertEqual(preview.returncode, 0, preview.stderr)
        [planned] = json.loads(preview.stdout)["results"]
        self.assertEqual(planned["status"], "planned")
        self.assertTrue(planned["changed"])
        self.assertEqual(planned["destination"], "study.md")
        self.assertEqual(self.snapshot(), before)

        run = self.run_cli("lint", "--fix", source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["changed"])
        self.assertIn("MD001", {warning["rule"] for warning in result["warnings"]})
        expected = (
            "<!-- page: 1 -->\n"
            "\n"
            "# Findings\n"
            "\n"
            "### Estimates\n"
            "\n"
            "1990-\n"
            "1999\n"
            "-12.3\n"
            "45\n"
            "Confidence interval repeated in the appendix.\n"
            "Confidence interval repeated in the appendix.\n"
            "\n"
            "| Country | Estimate |\n"
            "| --- | --- |\n"
            "| Perú | -12.3 |\n"
            "\n"
            "<!-- page: 2 -->\n"
            "\n"
            "“Full-width ＡＢＣ” &amp; ‘citations’ [1] [^2].\n"
            "\n"
            "[^2]: Müller’s café study.  \n"
        ).encode("utf-8")
        before[source.relative_to(self.root)] = expected
        self.assertEqual(self.snapshot(), before)

        repeated = self.run_cli("lint", "--fix", source.name)

        self.assertEqual(repeated.returncode, 0, repeated.stderr)
        [checked] = json.loads(repeated.stdout)["results"]
        self.assertFalse(checked["changed"])
        self.assertEqual(self.snapshot(), before)

    def test_pdf_cleanup_and_raw_copy_have_exact_expected_contents(self):
        source = self.papers / "study.pdf"
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((72, 150), "Peru: 1990-\n1999\n-12.3\ncafÃ© [1]")
            page = document.new_page()
            page.insert_text((72, 150), "Repeated line\nRepeated line\n42")
            document.save(source)
        before = self.snapshot()
        raw_text = (
            "<!-- page: 1 -->\n\nPeru: 1990-\n1999\n-12.3\ncafÃ© [1]\n\n"
            "<!-- page: 2 -->\n\nRepeated line\nRepeated line\n42"
        )
        markdown = (
            "<!-- page: 1 -->\n\nPeru: 1990-\n1999\n-12.3\ncafé [1]\n\n"
            "<!-- page: 2 -->\n\nRepeated line\nRepeated line\n42\n"
        )
        destination = self.papers / "study.md"
        raw = self.papers / "study.md.raw"

        run = self.run_cli("extract", "--no-tables", "--keep-raw", source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["raw_destination"], raw.name)
        self.assertEqual(destination.read_bytes(), markdown.encode("utf-8"))
        self.assertEqual(raw.read_bytes(), raw_text.encode("utf-8"))
        self.assertEqual(set(self.papers.glob("*.md")), {destination})
        self.assertEqual(source.read_bytes(), before[source.relative_to(self.root)])

        run = self.run_cli("extract", "--overwrite", "--no-tables", "--no-clean", source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(destination.read_bytes(), raw_text.encode("utf-8"))

        run = self.run_cli(
            "extract", "--format", "txt", "--pages", "1", "--no-tables", "--keep-raw", source.name,
        )

        self.assertEqual(run.returncode, 0, run.stderr)
        text = self.papers / "study.pages-1-1.txt.range"
        self.assertEqual(
            text.read_bytes(), "<!-- page: 1 -->\n\nPeru: 1990-\n1999\n-12.3\ncafé [1]".encode("utf-8"),
        )
        raw_range = self.papers / "study.pages-1-1.txt.range.raw"
        self.assertEqual(
            raw_range.read_bytes(), "<!-- page: 1 -->\n\nPeru: 1990-\n1999\n-12.3\ncafÃ© [1]".encode("utf-8"),
        )
        self.assertEqual(list(self.papers.glob("*.txt")), [])

    def test_raw_destinations_are_previewed_protected_and_replaced_only_explicitly(self):
        source = self.papers / "study.pdf"
        with pymupdf.open() as document:
            document.new_page().insert_text((72, 150), "Research findings for the 2026 analysis.")
            document.save(source)
        destination = self.papers / "study.md"
        raw = self.papers / "study.md.raw"
        destination.write_bytes(b"Previous extraction\r\n")
        raw.write_bytes(b"Previous raw copy\r\n")
        before = self.snapshot()

        skipped = self.run_cli("extract", "--keep-raw", source.name)
        preview = self.run_cli("extract", "--keep-raw", "--overwrite", "--dry-run", source.name)

        self.assertEqual(skipped.returncode, 0, skipped.stderr)
        [old] = json.loads(skipped.stdout)["results"]
        self.assertEqual(old["status"], "skipped")
        self.assertFalse(old["raw_replacing"])
        self.assertEqual(preview.returncode, 0, preview.stderr)
        [planned] = json.loads(preview.stdout)["results"]
        self.assertEqual(planned["status"], "planned")
        self.assertEqual(planned["destination"], "study.md")
        self.assertEqual(planned["raw_destination"], "study.md.raw")
        self.assertTrue(planned["replacing"])
        self.assertTrue(planned["raw_replacing"])
        self.assertEqual(self.snapshot(), before)

        destination.unlink()
        rejected = self.run_cli("extract", "--keep-raw", source.name)
        self.assertEqual(rejected.returncode, 2, rejected.stderr)
        self.assertIn("study.md.raw", json.loads(rejected.stdout)["error"])
        self.assertFalse(destination.exists())
        self.assertEqual(raw.read_bytes(), b"Previous raw copy\r\n")

        replaced = self.run_cli("extract", "--keep-raw", "--overwrite", source.name)
        self.assertEqual(replaced.returncode, 0, replaced.stderr)
        self.assertIn(b"Research findings", raw.read_bytes())
        self.assertIn(b"Research findings", destination.read_bytes())

    @unittest.skipIf(os.name == "nt", "uses POSIX mode bits")
    def test_publication_keeps_new_files_private_and_preserves_existing_access(self):
        source = self.papers / "study.pdf"
        with pymupdf.open() as document:
            document.new_page().insert_text((72, 150), "Research findings for the 2026 analysis.")
            document.save(source)
        destination = source.with_suffix(".md")
        raw = source.with_suffix(".md.raw")

        initial = self.run_cli("extract", "--keep-raw", source.name)
        self.assertEqual(initial.returncode, 0, initial.stderr)
        for path in (destination, raw):
            self.assertEqual(path.stat().st_mode & 0o077, 0)

        destination.chmod(0o640)
        raw.chmod(0o600)
        replaced = self.run_cli("extract", "--keep-raw", "--overwrite", source.name)
        self.assertEqual(replaced.returncode, 0, replaced.stderr)
        self.assertEqual(destination.stat().st_mode & 0o777, 0o640)
        self.assertEqual(raw.stat().st_mode & 0o777, 0o600)

        destination.write_bytes(RAW_MARKDOWN.encode("utf-8") + b"\r\n\r\n")
        fixed = self.run_cli("lint", "--fix", destination.name)
        self.assertEqual(fixed.returncode, 0, fixed.stderr)
        self.assertTrue(json.loads(fixed.stdout)["results"][0]["changed"])
        self.assertEqual(destination.stat().st_mode & 0o777, 0o640)

    def test_raw_destination_collision_rejects_batch_before_writes(self):
        first = self.papers / "first.pdf"
        second = self.papers / "second.pdf"
        for path in (first, second):
            with pymupdf.open() as document:
                document.new_page().insert_text((72, 150), "Embedded evidence in the test PDF.")
                document.save(path)
        raw = self.papers / "second.md.raw"
        raw.symlink_to("first.md")
        before = sorted(self.papers.iterdir())

        run = self.run_cli("extract", "--keep-raw", "--overwrite", first.name, second.name)

        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn("second.md.raw", json.loads(run.stdout)["error"])
        self.assertEqual(sorted(self.papers.iterdir()), before)
        self.assertEqual(raw.readlink(), Path("first.md"))

    def test_unreadable_markdown_fails_without_blocking_other_inputs(self):
        invalid = self.papers / "invalid.md"
        invalid.write_bytes(b"\xff\n")
        valid = self.papers / "valid.md"
        valid.write_bytes(b"# Findings")

        run = self.run_cli("lint", "--fix", invalid.name, valid.name)

        self.assertEqual(run.returncode, 1, run.stderr)
        failed, completed = json.loads(run.stdout)["results"]
        self.assertEqual(failed["status"], "failed")
        self.assertIn("utf-8", failed["error"])
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(invalid.read_bytes(), b"\xff\n")
        self.assertEqual(valid.read_bytes(), b"# Findings\n")
