import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tempfile
import unittest

import pymupdf


BODY = "Research findings and reproducibility notes for the 2026 analysis."


class ExtractCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inputs = self.root / "papers here"
        self.inputs.mkdir()

    def write_pdf(self, filename, *pages):
        path = self.inputs / filename
        with pymupdf.open() as document:
            for text in pages:
                page = document.new_page()
                if isinstance(text, bytes):
                    page.insert_image(page.rect, stream=text)
                elif text is not None:
                    page.insert_text((72, 360), text)
            document.save(path)
        return path

    def _run_subcommand(self, subcommand, *args, launcher=None, profile=None):
        executable = "pdfextractor.exe" if os.name == "nt" else "pdfextractor"
        command = launcher or [Path(sysconfig.get_path("scripts")) / executable]
        return subprocess.run(
            [*command, subcommand, "--json", *args],
            cwd=self.inputs,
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

    def run_cli(self, *args, launcher=None, profile=None):
        return self._run_subcommand("extract", *args, launcher=launcher, profile=profile)

    def test_digital_pdf_publishes_markdown_with_physical_page_markers(self):
        source = self.write_pdf("study.pdf", BODY, "Second page of the research paper.")
        before = source.read_bytes()

        run = self.run_cli("--non-interactive", source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["destination"], "study.md")
        self.assertEqual(result["page_count"], 2)
        self.assertEqual(result["total_pages"], 2)
        self.assertEqual(result["character_count"], 87)
        self.assertEqual(result["suspect_pages"], [])
        self.assertEqual(result["failed_ranges"], [])
        self.assertIn("study.pdf", run.stderr)
        content = source.with_suffix(".md").read_text(encoding="utf-8")
        self.assertTrue(content.startswith("<!-- page: 1 -->\n"))
        self.assertLess(content.index(BODY), content.index("<!-- page: 2 -->"))
        self.assertIn("Second page of the research paper.", content)
        self.assertEqual(source.read_bytes(), before)

    def test_home_output_preview_matches_saved_markdown(self):
        home = self.root / "home é"
        home.mkdir()
        source = self.write_pdf(home / "study é.pdf", BODY)
        for option, directory in (("~/saved here", home / "saved here"), ("~", home)):
            with self.subTest(option=option):
                expected = directory / "study é.md"
                args = ("--output-dir", option, "~/study é.pdf")
                preview = self.run_cli("--dry-run", *args, profile=home)
                self.assertEqual(preview.returncode, 0, preview.stderr)
                [planned] = json.loads(preview.stdout)["results"]
                self.assertEqual(planned["input"], str(source))
                self.assertEqual(planned["destination"], str(expected))
                self.assertFalse(expected.exists())
                saved = self.run_cli(*args, profile=home)
                self.assertEqual(saved.returncode, 0, saved.stderr)
                [completed] = json.loads(saved.stdout)["results"]
                self.assertEqual(completed["status"], "completed")
                self.assertEqual(completed["destination"], str(expected))
                self.assertIn("<!-- page: 1 -->", expected.read_text(encoding="utf-8"))
        self.assertFalse((self.inputs / "~").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX preserves a double leading slash")
    def test_root_home_output_preview_uses_one_leading_slash(self):
        source = self.write_pdf("study.pdf", BODY)
        destination = self.root / "output" / "study.md"
        option = "~/" + str(destination.parent.relative_to("/"))

        preview = self.run_cli("--dry-run", "--output-dir", option, source.name, profile="/")

        self.assertEqual(preview.returncode, 0, preview.stderr)
        [result] = json.loads(preview.stdout)["results"]
        self.assertEqual(result["destination"], str(destination))
        self.assertFalse(destination.parent.exists())

    def test_multi_page_scan_cannot_be_published_even_with_markers_and_overwrite(self):
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((72, 360), BODY)
            scan = page.get_pixmap().tobytes("png")
        source = self.write_pdf("scan.pdf", scan, scan)
        before = source.read_bytes()
        destination = source.with_suffix(".md")

        run = self.run_cli(source.name)

        self.assertEqual(run.returncode, 1, run.stderr)
        [failed] = json.loads(run.stdout)["results"]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["character_count"], 0)
        self.assertEqual(failed["empty_pages"], [1, 2])
        self.assertEqual(failed["failed_ranges"], [[1, 2]])
        self.assertNotIn("fallback_pages", failed)
        self.assertIn("OCR", failed["error"])
        self.assertFalse(destination.exists())

        original = b"Previous extraction\r\n"
        destination.write_bytes(original)
        run = self.run_cli("--overwrite", source.name)

        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(destination.read_bytes(), original)
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(set(self.inputs.iterdir()), {source, destination})

    def test_mixed_pdf_reports_sparse_and_empty_pages_and_preserves_markers(self):
        source = self.write_pdf("mixed.pdf", BODY, None, "-10 [1]")

        run = self.run_cli(source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [completed] = json.loads(run.stdout)["results"]
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["empty_pages"], [2])
        self.assertEqual(completed["sparse_pages"], [3])
        self.assertEqual(len(completed["warnings"]), 2)
        markdown = source.with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn("<!-- page: 2 -->", markdown)
        self.assertIn("<!-- page: 3 -->", markdown)
        self.assertIn("-10 [1]", markdown)

    def test_page_61_and_plain_text_range_stay_out_of_ingestion_globs(self):
        source = self.write_pdf("book.pdf", *([None] * 60), BODY, "Next physical page.")
        output_dir = self.root / "results"

        run = self.run_cli("--pages", "61", source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        markdown = self.inputs / "book.pages-61-61.md.range"
        self.assertIn("<!-- page: 61 -->", markdown.read_text(encoding="utf-8"))
        self.assertEqual(list(self.inputs.glob("*.md")), [])

        run = self.run_cli(source.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        whole = source.with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn("<!-- page: 61 -->", whole)
        self.assertIn("<!-- page: 62 -->", whole)

        run = self.run_cli(
            "--pages", "61-62", "--format", "txt", "--no-page-markers",
            "--output-dir", str(output_dir), source.name,
        )

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual((result["page_start"], result["page_end"]), (61, 62))
        text = output_dir / "book.pages-61-62.txt.range"
        lines = text.read_text(encoding="utf-8").splitlines()
        self.assertEqual([line.rstrip() for line in lines], [BODY, "", "Next physical page."])
        self.assertEqual(list(output_dir.glob("*.txt")), [])

    def test_damaged_page_tree_fails_alone_in_a_batch(self):
        self.write_pdf("good.pdf", BODY)
        with pymupdf.open(self.write_pdf("source.pdf", BODY)) as document:
            root = int(document.xref_get_key(document.pdf_catalog(), "Pages")[1].split()[0])
            document.xref_set_key(root, "Kids", "[null]")
            document.save(self.inputs / "damaged.pdf")

        run = self.run_cli("damaged.pdf", "good.pdf")

        self.assertEqual(run.returncode, 1, run.stderr)
        damaged, good = json.loads(run.stdout)["results"]
        self.assertEqual(damaged["status"], "failed")
        self.assertIn("page tree", damaged["error"])
        self.assertEqual(good["status"], "completed")
        self.assertIn(BODY, (self.inputs / "good.md").read_text(encoding="utf-8"))
        self.assertFalse((self.inputs / "damaged.md").exists())

    def test_range_too_large_for_one_readable_pdf_rejects_entire_batch(self):
        ten = self.write_pdf("ten.pdf", *([BODY] * 10))
        five = self.write_pdf("five.pdf", *([BODY] * 5))
        before = {path.name: path.read_bytes() for path in (ten, five)}

        run = self.run_cli("--pages", "1-10", ten.name, five.name)

        self.assertEqual(run.returncode, 2, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result["results"], [])
        self.assertIn("five.pdf", result["error"])
        self.assertIn("5 pages", result["error"])
        self.assertEqual({path.name: path.read_bytes() for path in self.inputs.iterdir()}, before)

    def test_destination_collision_rejects_batch_before_any_writes(self):
        (self.inputs / "first").mkdir()
        (self.inputs / "second").mkdir()
        first = self.write_pdf("first/study.pdf", BODY)
        second = self.write_pdf("second/study.pdf", BODY)
        output_dir = self.root / "results"

        run = self.run_cli("--output-dir", str(output_dir), "first/study.pdf", "second/study.pdf")

        self.assertEqual(run.returncode, 2, run.stderr)
        error = json.loads(run.stdout)["error"]
        self.assertIn("first/study.pdf", error)
        self.assertIn("second/study.pdf", error)
        self.assertFalse(output_dir.exists())
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())

    def test_failed_file_does_not_block_other_files(self):
        first = self.write_pdf("first.pdf", BODY)
        unreadable = self.inputs / "unreadable.pdf"
        unreadable.write_bytes(b"%PDF-1.4\nnot a readable PDF")
        last = self.write_pdf("last.pdf", BODY)

        run = self.run_cli(*(path.name for path in (first, unreadable, last)))

        self.assertEqual(run.returncode, 1, run.stderr)
        results = json.loads(run.stdout)["results"]
        self.assertEqual([result["status"] for result in results], ["completed", "failed", "completed"])
        self.assertIn("unreadable.pdf", run.stderr)
        self.assertEqual(
            {path.name for path in self.inputs.glob("*.md")},
            {"first.md", "last.md"},
        )

    def test_dry_run_reports_selected_scope_and_skips_or_replacements_without_writes(self):
        source = self.write_pdf("study.pdf", BODY)
        destination = source.with_suffix(".md")
        original = b"Third-party result\r\n"
        destination.write_bytes(original)
        before = {path.name: path.read_bytes() for path in self.inputs.iterdir()}

        run = self.run_cli("--dry-run", source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [skipped] = json.loads(run.stdout)["results"]
        self.assertEqual(skipped["status"], "skipped")
        self.assertEqual(skipped["destination"], "study.md")

        run = self.run_cli("--dry-run", "--overwrite", source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [planned] = json.loads(run.stdout)["results"]
        self.assertEqual(planned["status"], "planned")
        self.assertTrue(planned["replacing"])
        self.assertEqual((planned["page_start"], planned["page_end"]), (1, 1))
        self.assertEqual({path.name: path.read_bytes() for path in self.inputs.iterdir()}, before)

        output_dir = self.root / "results"
        run = self.run_cli("--dry-run", "--output-dir", str(output_dir), source.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        [planned] = json.loads(run.stdout)["results"]
        self.assertEqual(planned["destination"], str(output_dir / "study.md"))
        self.assertFalse(planned["replacing"])
        self.assertFalse(output_dir.exists())

    def test_existing_output_is_skipped_then_explicitly_replaced(self):
        source = self.write_pdf("study.pdf", BODY)
        destination = source.with_suffix(".md")
        original = b"Third-party result\r\n"
        destination.write_bytes(original)

        run = self.run_cli(source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(destination.read_bytes(), original)

        run = self.run_cli("--overwrite", source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertIn(BODY, destination.read_text(encoding="utf-8"))

    def write_layout_fixture(self, *, ruled):
        source = self.inputs / "layout.pdf"
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((72, 25), "Research Quarterly header")
            page.insert_text((72, 78), "Measures and methods")
            page.insert_text((72, 380), BODY)
            page.insert_text((72, 430), "Additional methods estimate the quantities.")
            page.insert_text((72, 760), "Publication footer copyright 2026")
            rows = [("Country", "Estimate"), ("Peru", "-12.3"), ("Chile", "7.8")]
            for row, y in enumerate(range(150, 240, 30)):
                for col, x in enumerate((72, 172)):
                    fill = (0.85 if (row + col) % 2 else 0.95,) * 3
                    page.draw_rect((x, y, x + 100, y + 30), color=None, fill=fill)
                    page.insert_text((x + 10, y + 19), rows[row][col])
            if ruled:
                for y in (150, 180, 210, 240):
                    page.draw_line((72, y), (272, y))
                for x in (72, 172, 272):
                    page.draw_line((x, 150), (x, 240))
            document.save(source)
        return source

    def test_table_controls_change_layout_without_dropping_cell_text(self):
        source = self.write_layout_fixture(ruled=True)
        destination = source.with_suffix(".md")
        for flags, has_table in (
            ((), True),
            (("--table-strategy", "lines_strict"), True),
            (("--no-tables",), False),
            (("--ignore-graphics",), False),
        ):
            with self.subTest(flags=flags):
                run = self.run_cli("--overwrite", *flags, source.name)
                self.assertEqual(run.returncode, 0, run.stderr)
                markdown = destination.read_text(encoding="utf-8")
                self.assertEqual("|Peru|-12.3|" in markdown, has_table)
                if flags == ("--table-strategy", "lines_strict"):
                    self.assertLess(markdown.index("Measures and methods"), markdown.index("|Peru|-12.3|"))
                    self.assertLess(markdown.index("|Peru|-12.3|"), markdown.index(BODY))
                for text in ("Peru", "-12.3", "7.8", BODY, "Research Quarterly header"):
                    self.assertIn(text, markdown)

    def test_table_strategy_distinguishes_shaded_cells_without_stroked_lines(self):
        source = self.write_layout_fixture(ruled=False)
        destination = source.with_suffix(".md")
        for strategy, has_table in (("lines_strict", False), ("lines", True), ("lines_loose", True)):
            with self.subTest(strategy=strategy):
                run = self.run_cli("--overwrite", "--table-strategy", strategy, source.name)
                self.assertEqual(run.returncode, 0, run.stderr)
                markdown = destination.read_text(encoding="utf-8")
                self.assertEqual("|Peru|-12.3|" in markdown, has_table)
                self.assertIn("Peru", markdown)
                self.assertIn("-12.3", markdown)

    def test_header_and_footer_stripping_works_with_table_strategy_and_plain_text(self):
        source = self.write_layout_fixture(ruled=True)
        for suffix, options in (
            (".md", ()),
            (".md", ("--table-strategy", "lines")),
            (".txt", ("--format", "txt", "--table-strategy", "lines")),
        ):
            with self.subTest(options=options):
                run = self.run_cli("--overwrite", "--strip-headers-footers", *options, source.name)
                self.assertEqual(run.returncode, 0, run.stderr)
                output = source.with_suffix(suffix).read_text(encoding="utf-8")
                self.assertNotIn("Research Quarterly header", output)
                self.assertNotIn("Publication footer", output)
                self.assertIn(BODY, output)
                self.assertIn("<!-- page: 1 -->", output)
                table_row = "Peru\t-12.3" if suffix == ".txt" else "|Peru|-12.3|"
                self.assertIn(table_row, output)

    def test_interrupted_atomic_replacement_preserves_existing_file_and_cleans_temporary_files(self):
        source = self.write_pdf("study.pdf", BODY)
        destination = source.with_suffix(".md")
        original = b"Original result\r\n"
        destination.write_bytes(original)
        launcher = [sys.executable, "-c", """
from pathlib import Path
from unittest.mock import patch
from pdfextractor.cli import main

def interrupted(source, destination):
    assert Path(source).exists()
    assert Path(source) not in {*Path.cwd().glob("*.md"), *Path.cwd().glob("*.txt")}
    assert Path(destination).read_bytes() == b"Original result\\r\\n"
    raise OSError("Publication interrupted")

with patch("os.replace", interrupted):
    raise SystemExit(main())
"""]

        run = self.run_cli("--overwrite", source.name, launcher=launcher)

        self.assertEqual(run.returncode, 1, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "failed")
        self.assertIn("Publication interrupted", result["error"])
        self.assertEqual(destination.read_bytes(), original)
        self.assertEqual(set(self.inputs.iterdir()), {source, destination})

    def test_table_controls_preserve_two_column_reading_order(self):
        pdf = self.inputs / "columns.pdf"
        left = ["First part of the left column", "Second part of the left column"]
        right = ["First part of the right column", "Second part of the right column"]
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((36, 100), "\n".join(left))
            page.insert_text((320, 100), "\n".join(right))
            document.save(pdf)
        for control in (("--no-tables",), ("--ignore-graphics",), ("--table-strategy", "lines")):
            with self.subTest(control=control):
                run = self.run_cli("--overwrite", "--format", "txt", "--no-page-markers", *control, pdf)
                self.assertEqual(run.returncode, 0, run.stderr)
                output = pdf.with_suffix(".txt").read_text()
                self.assertEqual([line for line in output.splitlines() if line], left + right)

    def test_case_or_unicode_equivalent_output_collision_is_rejected_before_writes(self):
        (self.inputs / "other").mkdir()
        for first_name, second_name in (("Report.pdf", "report.pdf"), ("Café.pdf", "Cafe\u0301.pdf")):
            with self.subTest(first=first_name, second=second_name):
                first = self.write_pdf(first_name, BODY)
                second = self.write_pdf(f"other/{second_name}", "Separate research record.")
                output = self.root / "results"
                run = self.run_cli("--overwrite", "--output-dir", output, first, second)

                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertIn("collides", json.loads(run.stdout)["error"])
                self.assertFalse(output.exists())

    def test_a_competing_destination_after_preflight_is_a_failure(self):
        source = self.write_pdf("study.pdf", BODY)
        launcher = [sys.executable, "-c", """
import os
from pathlib import Path
from unittest.mock import patch
from pdfextractor.cli import main

publish = os.link
def introduce_collision(source, destination, *args, **kwargs):
    if Path(destination).name == "study.md":
        Path(destination).write_text("Competing publication")
    return publish(source, destination, *args, **kwargs)

with patch("os.link", introduce_collision):
    raise SystemExit(main())
"""]

        run = self.run_cli("--keep-raw", source.name, launcher=launcher)

        self.assertEqual(run.returncode, 1, run.stderr)
        result, = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "failed")
        self.assertIn("Choose a fresh destination", result["error"])
        self.assertEqual(source.with_suffix(".md").read_text(), "Competing publication")
        self.assertFalse(source.with_suffix(".md.raw").exists())

    def test_failed_primary_publication_preserves_the_pair_and_allows_a_retry(self):
        source = self.write_pdf("study.pdf", BODY)
        destination = source.with_suffix(".md")
        raw = destination.with_suffix(".md.raw")
        for overwrite in (False, True):
            with self.subTest(overwrite=overwrite):
                before = {destination: b"Previous result", raw: b"Previous raw"}
                if overwrite:
                    for path, data in before.items():
                        path.write_bytes(data)
                launcher = [sys.executable, "-c", """
import os
from pathlib import Path
from unittest.mock import patch
from pdfextractor.cli import main

def fail_primary(publish):
    def interrupted(source, destination, *args, **kwargs):
        if Path(destination).name == "study.md":
            raise OSError("Primary publication interrupted")
        return publish(source, destination, *args, **kwargs)
    return interrupted

with patch("os.replace", fail_primary(os.replace)), patch("os.link", fail_primary(os.link)):
    raise SystemExit(main())
"""]
                options = ["--keep-raw", *(["--overwrite"] if overwrite else []), source.name]
                failed = self.run_cli(*options, launcher=launcher)

                self.assertEqual(failed.returncode, 1, failed.stderr)
                self.assertIn("Primary publication interrupted", json.loads(failed.stdout)["results"][0]["error"])
                self.assertEqual(set(self.inputs.iterdir()), {source, *before} if overwrite else {source})
                if overwrite:
                    for path, data in before.items():
                        self.assertEqual(path.read_bytes(), data)

                retry = self.run_cli(*options)
                self.assertEqual(retry.returncode, 0, retry.stderr)
                self.assertIn(BODY, destination.read_text())
                self.assertIn(BODY, raw.read_text())

    def deny_network_launcher(self):
        return [sys.executable, "-c", """
import sys
from pdfextractor.cli import main

def deny_network(event, arguments):
    if event in {"socket.connect", "socket.getaddrinfo"}:
        raise AssertionError("Offline command attempted a network connection")

sys.addaudithook(deny_network)
raise SystemExit(main())
"""]

    def layout_call_tracker_launcher(self, log_path):
        return [sys.executable, "-c", f"""
import json
from pathlib import Path
import sys
from unittest.mock import patch
import pymupdf
from pdfextractor.cli import main

calls = []
orig_md = pymupdf.Document.to_markdown
orig_txt = pymupdf.Document.to_text

def deny_network(event, arguments):
    if event in {{"socket.connect", "socket.getaddrinfo"}}:
        raise AssertionError("Native extraction attempted a network connection")

def track_md(self, *args, **kwargs):
    calls.append({{"method": "to_markdown", "pages": list(kwargs.get("pages", ()))}})
    return orig_md(self, *args, **kwargs)

def track_txt(self, *args, **kwargs):
    calls.append({{"method": "to_text", "pages": list(kwargs.get("pages", ()))}})
    return orig_txt(self, *args, **kwargs)

sys.addaudithook(deny_network)
try:
    with patch.object(pymupdf.Document, "to_markdown", track_md), patch.object(
        pymupdf.Document, "to_text", track_txt
    ):
        code = main()
finally:
    Path({str(log_path)!r}).write_text(json.dumps(calls), encoding="utf-8")
raise SystemExit(code)
"""]

    def patched_markdown_launcher(self, overrides, *, fallback_return=None):
        fallback_patch = (
            f', patch("pdfextractor.extract._extract_with_table_controls", return_value={fallback_return!r})'
            if fallback_return is not None
            else ""
        )
        return [sys.executable, "-c", f"""
from unittest.mock import patch
import pymupdf
from pdfextractor.cli import main

orig_md = pymupdf.Document.to_markdown
overrides = {overrides!r}

def patched_md(self, *args, **kwargs):
    chunks = orig_md(self, *args, **kwargs)
    for chunk in chunks:
        number = chunk["metadata"]["page_number"]
        if number in overrides:
            chunk["text"] = overrides[number]
    return chunks

with patch.object(pymupdf.Document, "to_markdown", patched_md){fallback_patch}:
    raise SystemExit(main())
"""]

    def assert_single_fallback_warning(self, result, stderr, expected_warning):
        fallback_warnings = [warning for warning in result["warnings"] if "fell back" in warning]
        self.assertEqual(fallback_warnings, [expected_warning])
        self.assertEqual(stderr.count(expected_warning), 1)
        self.assertEqual(stderr.count("fell back to direct text extraction"), 1)

    def assert_no_fallback_warning(self, result, stderr):
        self.assertFalse(any("fell back" in warning for warning in result["warnings"]))
        self.assertNotIn("fell back", stderr)

    def test_mixed_native_extraction_runs_with_network_connections_denied(self):
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((72, 360), "Scanned research findings")
            scan = page.get_pixmap().tobytes("png")
        source = self.write_pdf("mixed.pdf", BODY, scan)

        run = self.run_cli(source.name, launcher=self.deny_network_launcher())

        self.assertEqual(run.returncode, 0, run.stderr)
        destination = source.with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn(BODY, destination)
        self.assertIn("<!-- page: 2 -->", destination)
        self.assertNotIn("Scanned research findings", destination)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["empty_pages"], [2])

    def write_overflow_fixture(self, filename="overflow.pdf", *, include_third_page=False):
        source = self.inputs / filename
        with pymupdf.open() as document:
            first_page = document.new_page(width=200, height=200)
            first_page.insert_text(
                (20, 40),
                "Clean prose line one.\n"
                "Clean prose line two.\n"
                "Clean prose line three.\n"
                "Clean prose line four.",
                fontsize=10,
            )
            second_page = document.new_page(width=200, height=200)
            second_page.insert_text(
                (150, 100), "OVERFLOWINGTEXTPASTEDGE", fontsize=11, render_mode=3,
            )
            second_page.insert_text((20, 180), "FOOTER", fontsize=11)
            second_page.insert_text((250, 100), "BLEEDSLUG123.indd", fontsize=11)
            if include_third_page:
                third_page = document.new_page(width=200, height=200)
                third_page.insert_text(
                    (20, 40),
                    "Third page summary line one.\n"
                    "Third page summary line two.\n"
                    "Third page summary line three.",
                    fontsize=10,
                )
            document.save(source)
        return source

    def test_direct_extraction_preserves_overflowing_spans_and_excludes_off_page_bleed(self):
        source = self.write_overflow_fixture()
        deny_network = self.deny_network_launcher()

        inspected = self._run_subcommand("inspect", source.name, launcher=deny_network)
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        [inspect_result] = json.loads(inspected.stdout)["results"]
        self.assertEqual(inspect_result["character_count"], 104)
        self.assertEqual(inspect_result["sparse_pages"], [2])
        self.assertEqual(inspect_result["empty_pages"], [])

        controls = (
            ("--ignore-graphics",),
            ("--no-tables",),
            ("--table-strategy", "lines_strict"),
        )
        for output_format in ("md", "txt"):
            suffix = f".{output_format}"
            for control in controls:
                with self.subTest(output_format=output_format, control=control):
                    launcher = deny_network if control == ("--ignore-graphics",) else None
                    run = self.run_cli(
                        "--overwrite", "--format", output_format, *control, source.name,
                        launcher=launcher,
                    )
                    self.assertEqual(run.returncode, 0, run.stderr)
                    [extract_result] = json.loads(run.stdout)["results"]
                    self.assertEqual(extract_result["character_count"], inspect_result["character_count"])
                    self.assertEqual(extract_result["sparse_pages"], inspect_result["sparse_pages"])
                    self.assertEqual(extract_result["empty_pages"], inspect_result["empty_pages"])
                    output = source.with_suffix(suffix).read_text(encoding="utf-8")
                    self.assertIn("OVERFLOWINGTEXTPASTEDGE", output)
                    self.assertIn("FOOTER", output)
                    self.assertNotIn("BLEEDSLUG123.indd", output)

    def test_overflowing_span_page_range_matches_between_inspect_and_extract(self):
        two_page = self.write_overflow_fixture()

        inspected = self._run_subcommand("inspect", "--pages", "2", two_page.name)
        extracted = self.run_cli("--pages", "2", "--ignore-graphics", two_page.name)

        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        self.assertEqual(extracted.returncode, 0, extracted.stderr)
        [inspect_result] = json.loads(inspected.stdout)["results"]
        [extract_result] = json.loads(extracted.stdout)["results"]
        self.assertEqual(inspect_result["page_count"], 1)
        self.assertEqual(inspect_result["total_pages"], 2)
        self.assertNotIn("page_start", inspect_result)
        self.assertNotIn("page_end", inspect_result)
        self.assertEqual((extract_result["page_start"], extract_result["page_end"]), (2, 2))
        self.assertEqual(extract_result["character_count"], 29)
        self.assertEqual(inspect_result["character_count"], extract_result["character_count"])
        self.assertEqual(inspect_result["sparse_pages"], [2])
        self.assertEqual(extract_result["sparse_pages"], [2])
        self.assertEqual(inspect_result["empty_pages"], [])
        self.assertEqual(extract_result["empty_pages"], [])
        output = (self.inputs / "overflow.pages-2-2.md.range").read_text(encoding="utf-8")
        self.assertIn("OVERFLOWINGTEXTPASTEDGE", output)
        self.assertIn("FOOTER", output)
        self.assertNotIn("BLEEDSLUG123.indd", output)

        three_page = self.write_overflow_fixture("overflow_three.pdf", include_third_page=True)
        inspected_range = self._run_subcommand("inspect", "--pages", "2-3", three_page.name)
        extracted_range = self.run_cli("--pages", "2-3", "--ignore-graphics", three_page.name)

        self.assertEqual(inspected_range.returncode, 0, inspected_range.stderr)
        self.assertEqual(extracted_range.returncode, 0, extracted_range.stderr)
        [inspect_multi] = json.loads(inspected_range.stdout)["results"]
        [extract_multi] = json.loads(extracted_range.stdout)["results"]
        self.assertEqual(inspect_multi["page_count"], 2)
        self.assertEqual(inspect_multi["total_pages"], 3)
        self.assertEqual((extract_multi["page_start"], extract_multi["page_end"]), (2, 3))
        self.assertEqual(inspect_multi["character_count"], extract_multi["character_count"])
        self.assertEqual(inspect_multi["sparse_pages"], [2])
        self.assertEqual(extract_multi["sparse_pages"], [2])
        self.assertEqual(inspect_multi["empty_pages"], [])
        self.assertEqual(extract_multi["empty_pages"], [])
        range_output = (self.inputs / "overflow_three.pages-2-3.md.range").read_text(encoding="utf-8")
        self.assertIn("OVERFLOWINGTEXTPASTEDGE", range_output)
        self.assertIn("FOOTER", range_output)
        self.assertIn("Third page summary line one.", range_output)
        self.assertNotIn("BLEEDSLUG123.indd", range_output)
        self.assertNotIn("Clean prose line one.", range_output)

    def test_pdf_range_formatter_imports_without_ocr_or_openai(self):
        check = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys, pdfextractor.pdf as pdf; "
                    "assert 'openai' not in sys.modules and 'pdfextractor.ocr' not in sys.modules; "
                    "assert pdf.format_page_ranges(pdf.page_ranges([1, 2, 3, 5, 7, 8])) == '1-3, 5, 7-8'"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(check.returncode, 0, check.stderr)

    def test_inspect_output_omits_fallback_pages(self):
        source = self.write_pdf("digital.pdf", BODY)
        inspected = self._run_subcommand("inspect", source.name)
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        [inspect_result] = json.loads(inspected.stdout)["results"]
        self.assertNotIn("fallback_pages", inspect_result)

    def write_watermarked_scan(self, filename="watermarked.pdf", pages=3):
        with pymupdf.open() as sample:
            blank = sample.new_page()
            blank.draw_rect((50, 50, 540, 720), color=(0.8, 0.8, 0.8))
            scan = blank.get_pixmap().tobytes("png")
        source = self.inputs / filename
        bodies = []
        with pymupdf.open() as document:
            for number in range(1, pages + 1):
                page = document.new_page()
                page.insert_image(page.rect, stream=scan)
                body = (
                    f"Page {number} invisible archive OCR paragraph preserving historical economic "
                    f"data and citations for chapter {number}."
                )
                bodies.append(body)
                page.insert_text((72, 200), body, fontsize=11, render_mode=3)
                page.insert_text(
                    (72, 760), "Downloaded from archive on 2026-12-16.", fontsize=10,
                )
            document.save(source)
        return source, bodies

    def test_watermarked_scan_bypasses_layout_for_markdown_and_text(self):
        source, bodies = self.write_watermarked_scan()
        log_path = self.root / "layout_calls.json"
        launcher = self.layout_call_tracker_launcher(log_path)
        expected_warning = (
            "Pages 1-3 fell back to direct text extraction "
            "because layout extraction omitted embedded text."
        )
        for output_format in ("md", "txt"):
            with self.subTest(output_format=output_format):
                log_path.unlink(missing_ok=True)
                run = self.run_cli(
                    "--overwrite", "--format", output_format, source.name, launcher=launcher,
                )
                self.assertEqual(run.returncode, 0, run.stderr)
                [result] = json.loads(run.stdout)["results"]
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["failed_ranges"], [])
                self.assertEqual(result["fallback_pages"], [1, 2, 3])
                self.assert_single_fallback_warning(result, run.stderr, expected_warning)
                self.assertEqual(json.loads(log_path.read_text(encoding="utf-8")), [])
                output = source.with_suffix(f".{output_format}").read_text(encoding="utf-8")
                for number, body in enumerate(bodies, 1):
                    self.assertIn(f"<!-- page: {number} -->", output)
                    self.assertIn(body, output)

    def test_mixed_document_excludes_watermarked_page_from_layout_call(self):
        with pymupdf.open() as sample:
            blank = sample.new_page()
            blank.draw_rect((50, 50, 540, 720), color=(0.8, 0.8, 0.8))
            scan = blank.get_pixmap().tobytes("png")
        source = self.inputs / "mixed_digital_and_watermarked.pdf"
        ocr_body = (
            "Page two invisible archive OCR paragraph preserved directly while page one stays on layout."
        )
        with pymupdf.open() as document:
            digital_page = document.new_page()
            digital_page.insert_text((72, 90), "Chapter One Findings", fontsize=22)
            digital_page.insert_text((72, 140), BODY, fontsize=11)

            watermarked_page = document.new_page()
            watermarked_page.insert_image(watermarked_page.rect, stream=scan)
            watermarked_page.insert_text((72, 200), ocr_body, fontsize=11, render_mode=3)
            watermarked_page.insert_text(
                (72, 760), "Downloaded from archive on 2026-12-16.", fontsize=10,
            )
            document.save(source)

        log_path = self.root / "mixed_layout_calls.json"
        run = self.run_cli(source.name, launcher=self.layout_call_tracker_launcher(log_path))

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["fallback_pages"], [2])
        expected_warning = (
            "Page 2 fell back to direct text extraction "
            "because layout extraction omitted embedded text."
        )
        self.assert_single_fallback_warning(result, run.stderr, expected_warning)
        self.assertEqual(
            json.loads(log_path.read_text(encoding="utf-8")),
            [{"method": "to_markdown", "pages": [0]}],
        )
        output = source.with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn("<!-- page: 1 -->", output)
        self.assertIn("# Chapter One Findings", output)
        self.assertIn(BODY, output)
        self.assertIn("<!-- page: 2 -->", output)
        self.assertIn(ocr_body, output)

    def test_diagonal_watermark_and_visible_whitespace_do_not_suppress_invisible_ocr(self):
        source = self.inputs / "diagonal_watermark.pdf"
        under_diagonal = (
            "Horizontal invisible OCR body text crossing beneath the diagonal archive watermark."
        )
        under_whitespace = (
            "Second invisible OCR line sitting behind a visible whitespace span on the same row."
        )
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text(
                (80, 520),
                "FOR PERSONAL USE ONLY - ARCHIVE WATERMARK",
                fontsize=24,
                morph=(pymupdf.Point(80, 520), pymupdf.Matrix(45)),
            )
            page.insert_text((90, 360), under_diagonal, fontsize=11, render_mode=3)
            page.insert_text((90, 600), " " * 90, fontsize=14)
            page.insert_text((90, 600), under_whitespace, fontsize=11, render_mode=3)
            document.save(source)

        run = self.run_cli(source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["fallback_pages"], [1])
        expected_warning = (
            "Page 1 fell back to direct text extraction "
            "because layout extraction omitted embedded text."
        )
        self.assert_single_fallback_warning(result, run.stderr, expected_warning)
        output = source.with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn(under_diagonal, output)
        self.assertIn(under_whitespace, output)

    def test_default_extract_keeps_overflowing_invisible_span_and_excludes_bleed_slug(self):
        source = self.inputs / "overflow_watermarked.pdf"
        overflow_line = (
            "OVERFLOWINGINVISIBLEOCRLINETHATEXTENDSPASTTHERIGHTEDGEOFTHECROPBOX"
        )
        with pymupdf.open() as document:
            page = document.new_page(width=200, height=200)
            page.insert_text((150, 100), overflow_line, fontsize=11, render_mode=3)
            page.insert_text((20, 180), "ARCHIVE FOOTER", fontsize=10)
            page.insert_text((250, 100), "BLEEDSLUG123.indd", fontsize=10)
            document.save(source)

        run = self.run_cli(source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["fallback_pages"], [1])
        expected_warning = (
            "Page 1 fell back to direct text extraction "
            "because layout extraction omitted embedded text."
        )
        self.assert_single_fallback_warning(result, run.stderr, expected_warning)
        output = source.with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn(overflow_line, output)
        self.assertNotIn("BLEEDSLUG123.indd", output)

    def test_strip_headers_footers_strips_watermark_and_recovers_invisible_body(self):
        watermarked, [body] = self.write_watermarked_scan("watermarked_single.pdf", pages=1)
        expected_warning = (
            "Page 1 fell back to direct text extraction "
            "because layout extraction omitted embedded text."
        )
        for output_format in ("md", "txt"):
            with self.subTest(output_format=output_format):
                run = self.run_cli(
                    "--overwrite", "--strip-headers-footers", "--format", output_format,
                    watermarked.name,
                )
                self.assertEqual(run.returncode, 0, run.stderr)
                [result] = json.loads(run.stdout)["results"]
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["fallback_pages"], [1])
                self.assert_single_fallback_warning(result, run.stderr, expected_warning)
                output = watermarked.with_suffix(f".{output_format}").read_text(encoding="utf-8")
                self.assertIn(body, output)
                self.assertNotIn("Downloaded from archive on 2026-12-16.", output)

    def test_strip_headers_footers_does_not_trigger_fallback_on_short_normal_page(self):
        short_page = self.inputs / "short_normal.pdf"
        header = "Quarterly Economic History Journal Volume 42 Number 3 Autumn 2026 Running Header"
        footer = "Downloaded from Historical Archive Repository copyright 2026 All rights reserved"
        short_body = "End of chapter note."
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((72, 25), header, fontsize=10)
            page.insert_text((72, 360), short_body, fontsize=11)
            page.insert_text((72, 760), footer, fontsize=10)
            document.save(short_page)

        run = self.run_cli("--strip-headers-footers", short_page.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["fallback_pages"], [])
        self.assert_no_fallback_warning(result, run.stderr)
        output = short_page.with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn(short_body, output)
        self.assertNotIn(header, output)
        self.assertNotIn(footer, output)

    def test_post_layout_fallback_triggers_only_on_threshold_drops_and_preserves_sibling_layout(self):
        source = self.inputs / "born_digital_six.pdf"
        page2_text = "P2FULL" + ("a" * 194)
        page2_lines = [page2_text[i:i + 50] for i in range(0, len(page2_text), 50)]
        page3_text = "P3SHORT" + ("b" * 13)
        page4_text = "P4FULL" + ("c" * 94)
        page5_text = "P5FULL" + ("d" * 394)
        with pymupdf.open() as document:
            p1 = document.new_page()
            p1.insert_text((72, 90), "Chapter One Overview", fontsize=22)
            p1.insert_text((72, 140), BODY, fontsize=11)

            for text in (page2_text, page3_text, page4_text, page5_text):
                page = document.new_page()
                lines = [text[i:i + 50] for i in range(0, len(text), 50)]
                page.insert_text((72, 120), "\n".join(lines), fontsize=11)

            p6 = document.new_page()
            p6.insert_text((72, 90), "Chapter Six Conclusions", fontsize=22)
            p6.insert_text((72, 140), BODY, fontsize=11)
            document.save(source)

        patched_p2 = "P2DROP" + ("w" * 74)
        patched_p4 = "P4KEEP" + ("x" * 54)
        patched_p5 = "P5KEEP" + ("y" * 324)
        launcher = self.patched_markdown_launcher({
            2: patched_p2, 3: "", 4: patched_p4, 5: patched_p5,
        })

        run = self.run_cli(source.name, launcher=launcher)

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["fallback_pages"], [2, 3])
        expected_warning = (
            "Pages 2-3 fell back to direct text extraction "
            "because layout extraction omitted embedded text."
        )
        self.assert_single_fallback_warning(result, run.stderr, expected_warning)
        output = source.with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn("# Chapter One Overview", output)
        self.assertIn("# Chapter Six Conclusions", output)
        self.assertIn("\n".join(page2_lines), output)
        self.assertNotIn(patched_p2, output)
        self.assertIn(page3_text, output)
        self.assertIn(patched_p4, output)
        self.assertNotIn("P4FULL", output)
        self.assertIn(patched_p5, output)
        self.assertNotIn("P5FULL", output)

    def test_post_layout_fallback_requires_strictly_more_characters_than_layout(self):
        source = self.inputs / "non_regression.pdf"
        body = "FULLBODY" + ("z" * 192)
        with pymupdf.open() as document:
            page = document.new_page()
            lines = [body[i:i + 50] for i in range(0, len(body), 50)]
            page.insert_text((72, 120), "\n".join(lines), fontsize=11)
            document.save(source)

        patched_layout = "LAYOUT80" + ("k" * 72)
        for fallback_len in (50, 80):
            fallback_text = "FALLBACK" + ("q" * (fallback_len - 8))
            with self.subTest(fallback_len=fallback_len):
                launcher = self.patched_markdown_launcher(
                    {1: patched_layout}, fallback_return=fallback_text,
                )
                run = self.run_cli("--overwrite", source.name, launcher=launcher)
                self.assertEqual(run.returncode, 0, run.stderr)
                [result] = json.loads(run.stdout)["results"]
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["fallback_pages"], [])
                self.assert_no_fallback_warning(result, run.stderr)
                output = source.with_suffix(".md").read_text(encoding="utf-8")
                self.assertIn(patched_layout, output)
                self.assertNotIn(fallback_text, output)

    def test_double_layered_pdf_emits_text_once_without_fallback(self):
        double_layered = self.inputs / "double_layered.pdf"
        shared_body = (
            "Double layered research monograph paragraph with well over fifty visible characters."
        )
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((72, 200), shared_body, fontsize=11)
            page.insert_text((72, 200), shared_body, fontsize=11, render_mode=3)
            document.save(double_layered)

        run = self.run_cli(double_layered.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["fallback_pages"], [])
        self.assert_no_fallback_warning(result, run.stderr)
        output = double_layered.with_suffix(".md").read_text(encoding="utf-8")
        self.assertEqual(output.count(shared_body), 1)

    def test_explicit_table_and_graphics_controls_emit_no_fallback_warning(self):
        watermarked_multi, bodies_multi = self.write_watermarked_scan("wm_explicit.pdf", pages=3)
        for flags in (
            ("--ignore-graphics",),
            ("--no-tables",),
            ("--table-strategy", "lines_strict"),
        ):
            with self.subTest(flags=flags):
                run = self.run_cli("--overwrite", *flags, watermarked_multi.name)
                self.assertEqual(run.returncode, 0, run.stderr)
                [result] = json.loads(run.stdout)["results"]
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["fallback_pages"], [])
                self.assert_no_fallback_warning(result, run.stderr)
                output = watermarked_multi.with_suffix(".md").read_text(encoding="utf-8")
                for body in bodies_multi:
                    self.assertIn(body, output)

        watermarked_one, [body_one] = self.write_watermarked_scan("wm_explicit_strip.pdf", pages=1)
        run = self.run_cli("--ignore-graphics", "--strip-headers-footers", watermarked_one.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["fallback_pages"], [])
        self.assert_no_fallback_warning(result, run.stderr)
        output = watermarked_one.with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn(body_one, output)
        self.assertNotIn("Downloaded from archive on 2026-12-16.", output)

    def test_hybrid_page_fallback_deduplicates_shared_text_and_keeps_separate_ocr(self):
        hybrid = self.inputs / "hybrid.pdf"
        shared_body = (
            "Double layered research monograph paragraph with well over fifty visible characters."
        )
        separate_invisible = (
            "Separate invisible archival OCR annotation block with more than fifty characters."
        )
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((72, 160), shared_body, fontsize=11)
            page.insert_text((72, 160), shared_body, fontsize=11, render_mode=3)
            page.insert_text((72, 260), separate_invisible, fontsize=11, render_mode=3)
            document.save(hybrid)

        run = self.run_cli(hybrid.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["fallback_pages"], [1])
        expected_warning = (
            "Page 1 fell back to direct text extraction "
            "because layout extraction omitted embedded text."
        )
        self.assert_single_fallback_warning(result, run.stderr, expected_warning)
        output = hybrid.with_suffix(".md").read_text(encoding="utf-8")
        self.assertEqual(output.count(shared_body), 1)
        self.assertIn(separate_invisible, output)

    def test_fallback_page_obeys_keep_raw_and_no_clean(self):
        source = self.inputs / "watermarked_mojibake.pdf"
        raw_body = (
            "Archival Caf\u00c3\u00a9 ledger entry preserving invisible OCR history beyond fifty characters."
        )
        cleaned_body = (
            "Archival Caf\u00e9 ledger entry preserving invisible OCR history beyond fifty characters."
        )
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((72, 200), raw_body, fontsize=11, render_mode=3)
            page.insert_text((72, 760), "Downloaded from archive on 2026-12-16.", fontsize=10)
            document.save(source)

        expected_warning = (
            "Page 1 fell back to direct text extraction "
            "because layout extraction omitted embedded text."
        )
        keep_raw_run = self.run_cli("--keep-raw", source.name)
        self.assertEqual(keep_raw_run.returncode, 0, keep_raw_run.stderr)
        [keep_raw_result] = json.loads(keep_raw_run.stdout)["results"]
        self.assertEqual(keep_raw_result["status"], "completed")
        self.assertEqual(keep_raw_result["fallback_pages"], [1])
        self.assert_single_fallback_warning(keep_raw_result, keep_raw_run.stderr, expected_warning)
        cleaned_output = source.with_suffix(".md").read_text(encoding="utf-8")
        raw_output = source.with_suffix(".md.raw").read_text(encoding="utf-8")
        self.assertIn(cleaned_body, cleaned_output)
        self.assertNotIn(raw_body, cleaned_output)
        self.assertIn(raw_body, raw_output)

        no_clean_run = self.run_cli("--overwrite", "--no-clean", source.name)
        self.assertEqual(no_clean_run.returncode, 0, no_clean_run.stderr)
        [no_clean_result] = json.loads(no_clean_run.stdout)["results"]
        self.assertEqual(no_clean_result["status"], "completed")
        self.assertEqual(no_clean_result["fallback_pages"], [1])
        self.assert_single_fallback_warning(no_clean_result, no_clean_run.stderr, expected_warning)
        uncleaned_output = source.with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn(raw_body, uncleaned_output)
        self.assertNotIn(cleaned_body, uncleaned_output)

    def test_page_range_reports_physical_fallback_page_numbers(self):
        source, bodies = self.write_watermarked_scan("watermarked_range.pdf", pages=3)

        run = self.run_cli("--pages", "2-3", source.name)

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["fallback_pages"], [2, 3])
        expected_warning = (
            "Pages 2-3 fell back to direct text extraction "
            "because layout extraction omitted embedded text."
        )
        self.assert_single_fallback_warning(result, run.stderr, expected_warning)
        range_path = self.inputs / "watermarked_range.pages-2-3.md.range"
        range_output = range_path.read_text(encoding="utf-8")
        self.assertNotIn("<!-- page: 1 -->", range_output)
        self.assertIn("<!-- page: 2 -->", range_output)
        self.assertIn("<!-- page: 3 -->", range_output)
        self.assertIn(bodies[1], range_output)
        self.assertIn(bodies[2], range_output)

    def test_fallback_preserves_ruled_vector_table_in_markdown_and_text(self):
        table_pdf = self.inputs / "watermarked_table.pdf"
        body = (
            "Invisible OCR body paragraph describing regional production totals across two rows."
        )
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((72, 100), body, fontsize=11, render_mode=3)
            rows = [("Region", "Value"), ("North", "42")]
            for row, y in enumerate((200, 230)):
                for col, x in enumerate((72, 172)):
                    page.insert_text((x + 10, y + 19), rows[row][col], fontsize=11, render_mode=3)
            for y in (200, 230, 260):
                page.draw_line((72, y), (272, y))
            for x in (72, 172, 272):
                page.draw_line((x, 200), (x, 260))
            page.insert_text((72, 760), "Downloaded from archive on 2026-12-16.", fontsize=10)
            document.save(table_pdf)

        expected_warning = (
            "Page 1 fell back to direct text extraction "
            "because layout extraction omitted embedded text."
        )
        for output_format, expected_row in (("md", "|North|42|"), ("txt", "North\t42")):
            with self.subTest(output_format=output_format):
                run = self.run_cli("--overwrite", "--format", output_format, table_pdf.name)
                self.assertEqual(run.returncode, 0, run.stderr)
                [result] = json.loads(run.stdout)["results"]
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["fallback_pages"], [1])
                self.assert_single_fallback_warning(result, run.stderr, expected_warning)
                output = table_pdf.with_suffix(f".{output_format}").read_text(encoding="utf-8")
                self.assertIn(body, output)
                self.assertIn(expected_row, output)

    def write_suspect_fixture(self, filename, *pages):
        font_candidates = (
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
            Path("/usr/share/fonts/truetype/freefont/FreeSans.ttf"),
            Path("/Library/Fonts/Arial Unicode.ttf"),
            Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
            Path("C:/Windows/Fonts/arial.ttf"),
        )
        font_path = next((path for path in font_candidates if path.is_file()), None)
        if font_path is None:
            raise unittest.SkipTest("No system Unicode TrueType font available")
        source = self.inputs / filename
        with pymupdf.open() as document:
            for text in pages:
                page = document.new_page()
                page.insert_font(fontname="uni", fontfile=str(font_path))
                page.insert_text((72, 120), text, fontname="uni", fontsize=11)
            document.save(source)
        return source

    CLEAN_SUSPECT_FIXTURE = (
        "Historical economic research examines regional trade balances across decades.\n"
        "Archival census records document industrial output growth and labor shifts.\n"
        "Empirical studies verify primary sources before publishing statistical summaries."
    )
    UNCLEAN_SUSPECT_FIXTURE = (
        "Historical economic research examines regional trade balances across decades.\n"
        "Archival census records w0rd t4ble d2ta r3port v5lue s6mple.\n"
        "r\u0435port t\u0430ble v\u0430lue d\u0430ta m\u0435tric s\u0430mple."
    )

    def test_extract_page_range_reports_physical_suspect_page_numbers(self):
        source = self.write_suspect_fixture(
            "suspect_range.pdf",
            self.CLEAN_SUSPECT_FIXTURE,
            self.UNCLEAN_SUSPECT_FIXTURE,
            self.UNCLEAN_SUSPECT_FIXTURE,
            self.UNCLEAN_SUSPECT_FIXTURE,
            self.CLEAN_SUSPECT_FIXTURE,
            self.UNCLEAN_SUSPECT_FIXTURE,
        )
        expected_warning = (
            "Pages 2-4, 6 have suspect embedded text "
            "(possible rotated table or degraded OCR). Consider OCR."
        )

        run = self.run_cli(
            "--pages", "2-6", source.name, launcher=self.deny_network_launcher(),
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["failed_ranges"], [])
        self.assertEqual(result["suspect_pages"], [2, 3, 4, 6])
        self.assertEqual(result["warnings"], [expected_warning])
        self.assertIn(expected_warning, run.stderr)
        output = (self.inputs / "suspect_range.pages-2-6.md.range").read_text(encoding="utf-8")
        self.assertNotIn("<!-- page: 1 -->", output)
        for number in range(2, 7):
            self.assertIn(f"<!-- page: {number} -->", output)

    def test_extract_publishes_mixed_and_all_suspect_pdfs_offline_with_advisory_warnings(self):
        cases = (
            (
                "mixed_suspect.pdf",
                (self.CLEAN_SUSPECT_FIXTURE, self.UNCLEAN_SUSPECT_FIXTURE),
                [2],
                "Page 2 has suspect embedded text "
                "(possible rotated table or degraded OCR). Consider OCR.",
            ),
            (
                "all_suspect.pdf",
                (self.UNCLEAN_SUSPECT_FIXTURE, self.UNCLEAN_SUSPECT_FIXTURE),
                [1, 2],
                "Pages 1-2 have suspect embedded text "
                "(possible rotated table or degraded OCR). Consider OCR.",
            ),
        )
        for filename, pages, expected_pages, expected_warning in cases:
            with self.subTest(filename=filename):
                source = self.write_suspect_fixture(filename, *pages)
                run = self.run_cli(source.name, launcher=self.deny_network_launcher())
                self.assertEqual(run.returncode, 0, run.stderr)
                [result] = json.loads(run.stdout)["results"]
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["failed_ranges"], [])
                self.assertEqual(result["suspect_pages"], expected_pages)
                self.assertEqual(result["warnings"], [expected_warning])
                self.assertIn(expected_warning, run.stderr)
                markdown = source.with_suffix(".md").read_text(encoding="utf-8")
                self.assertIn("<!-- page: 1 -->", markdown)
                self.assertIn("<!-- page: 2 -->", markdown)

    def test_importing_pdf_module_does_not_load_ocr_or_openai(self):
        import_check = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys, pdfextractor.pdf; "
                    'assert "openai" not in sys.modules '
                    'and "pdfextractor.ocr" not in sys.modules'
                ),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(import_check.returncode, 0, import_check.stderr)
