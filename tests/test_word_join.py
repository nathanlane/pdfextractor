"""Exercise source-backed Markdown repair through the installed CLI."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sysconfig
import tempfile
import unittest
from unittest.mock import patch

import pymupdf

from pdfextractor import outputs, pdf, word_join
from pdfextractor.cli import run_command


EVIDENCE = "Efficiency, EFFICIENCY and efficiency."
MARKER = "<!-- page: 1 -->\n"
PDF_LINES = "test of effi\nciency, today"
SPLIT = "test of effi¬ ciency, today"
JSON_FLAGS = ("--json", "--non-interactive")


class RepairCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.markdown = self.root / "papér.md"
        self.source = self.root / "sourcé.pdf"
        self.copy = self.root / "verified.md"

    def markdown_text(self, text=SPLIT, evidence=EVIDENCE, marker=MARKER):
        original = (marker + evidence + "\n\n" + text + "\n").encode()
        self.markdown.write_bytes(original)
        return original

    def make_pdf(self, *contents):
        with pymupdf.open() as document:
            for content in contents:
                page = document.new_page()
                if callable(content):
                    content(page)
                else:
                    page.insert_text((72, 72), content)
            if self.source.exists():
                self.source.unlink()
            document.save(self.source)

    @staticmethod
    def write_pdf_lines(page, lines):
        font = pymupdf.Font(fontname="cjk")
        writer = pymupdf.TextWriter(page.rect)
        for y, line in enumerate(lines):
            writer.append((72, 72 + 13 * y), line, font=font)
        writer.write_text(page)

    def cli(self, *args, repair=True, source=True, json_output=True, markdown=None):
        script = "pdfextractor.exe" if os.name == "nt" else "pdfextractor"
        command = [str(Path(sysconfig.get_path("scripts")) / script), "clean"]
        if json_output:
            command.extend(JSON_FLAGS)
        command.append(str(markdown or self.markdown))
        if repair:
            command.append("--repair")
        if source:
            command.extend(("--source", str(self.source)))
        return subprocess.run(
            [*command, *args], cwd=self.root, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", capture_output=True, timeout=30,
            env={**os.environ, "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8"},
        )

    def report(self, run, *, code=0, joins=0, status="planned"):
        self.assertEqual(run.returncode, code, run.stderr)
        [report] = json.loads(run.stdout)["results"]
        self.assertEqual(report["status"], status)
        self.assertEqual(report["verified_joins"], joins)
        self.assertEqual(report["verified"], code == 0)
        self.assertEqual(report["published"], status == "completed")
        if code == 0:
            self.assertEqual(run.stderr, "")
        return report

    def save(self, *, joins=0):
        return self.report(self.cli("--out", self.copy.name), joins=joins, status="completed")

    def input_hashes(self):
        return [sha256(path.read_bytes()).hexdigest() for path in (self.markdown, self.source)]

    def test_efficiency_default_preview_save_and_rerun(self):
        detail = "Values −4.5%, 1,200, 1990–1999, 1e−8 and `efﬁciency`.  \nKeep this."
        original = self.markdown_text(
            "test of effiÂ¬ ciency, today\n" + detail,
            "Earlier efﬁciency,\nthen efﬁciency, and efﬁciency.",
        )
        def source_page(page):
            self.write_pdf_lines(page, [
                "Earlier efﬁciency,", "then efﬁciency, and efﬁciency.", "test of effi", "ciency, today",
            ])

        self.make_pdf(source_page)
        hashes = self.input_hashes()
        normal = self.report(self.cli("--out", self.copy.name, repair=False, source=False), status="completed")
        normalized = original.decode().replace("efﬁciency", "efficiency", 3).replace("effiÂ¬", "effi¬")
        self.assertEqual(self.copy.read_bytes(), normalized.encode())
        self.assertNotIn("word_join", normal["counts"])
        self.copy.unlink()

        flags = ("--out", self.copy.name)
        preview = self.report(self.cli(*flags, "--dry-run"), joins=1)
        self.assertFalse(self.copy.exists())
        self.assertEqual(preview["destination"], str(self.copy))
        self.assertEqual(preview["coverage"]["pdf_pages_checked"], 1)
        [finding] = [item for item in preview["findings"] if item["rule"] == "word_join"]
        self.assertEqual((finding["page"], finding["line"]), (1, 5))
        self.assertIn("Verified joins: 1", self.cli(json_output=False).stdout)

        saved = self.save(joins=1)
        self.assertEqual(saved["findings"], preview["findings"])
        self.assertEqual(saved["coverage"], preview["coverage"])
        self.assertEqual(saved["destination"], str(self.copy))
        self.assertEqual(self.copy.read_bytes(), normalized.replace("effi¬ ciency", "efficiency").encode())
        self.assertEqual(self.input_hashes(), hashes)
        rerun = self.report(self.cli(markdown=self.copy))
        self.assertFalse(rerun["changed"])
        self.assertFalse(any(item["rule"] == "word_join" for item in rerun["findings"]))

    def test_mode_errors_and_input_aliases(self):
        original = self.markdown_text()
        self.make_pdf(PDF_LINES)
        hashes = self.input_hashes()
        absent = self.report(
            self.cli("--out", self.copy.name, source=False), status="completed",
        )
        self.assertEqual(absent["counts"]["missing_source"], 1)
        self.assertEqual(self.copy.read_bytes(), original)
        self.copy.unlink()

        for bad in ("missing.pdf", "damaged.pdf"):
            if bad == "damaged.pdf":
                (self.root / bad).write_bytes(b"unreadable")
            run = self.cli("--source", str(self.root / bad), "--out", self.copy.name, source=False)
            self.report(run, code=1, status="failed")
            self.assertIn("Could not open the source PDF", run.stderr)
            self.assertFalse(self.copy.exists())
        misuse = self.cli("--out", self.copy.name, repair=False)
        self.assertEqual(misuse.returncode, 2, misuse.stderr)
        self.assertIn("--source requires --repair", misuse.stderr)
        self.assertFalse(self.copy.exists())

        for path in (self.markdown, self.source):
            link = self.root / ("alias-" + path.name)
            link.symlink_to(path)
            for alias in (path.name, link.name, path.name.upper(), path.name.replace("é", "e\u0301")):
                for mode in ((), ("--dry-run",)):
                    with self.subTest(alias=alias, mode=mode):
                        before = sorted(self.root.iterdir())
                        run = self.cli("--out", alias, *mode)
                        self.assertEqual(run.returncode, 2, run.stderr)
                        self.assertEqual(json.loads(run.stdout)["results"], [])
                        self.assertEqual(sorted(self.root.iterdir()), before)
                        self.assertEqual(self.input_hashes(), hashes)

    def test_markers_absent_invalid_and_gapped(self):
        self.make_pdf(PDF_LINES, PDF_LINES, "Unrelated page")
        original = self.markdown_text(evidence="Earlier efﬁciency, efﬁciency and efﬁciency.", marker="")
        report = self.save()
        self.assertEqual(self.copy.read_bytes(), original.decode().replace("ﬁ", "fi").encode())
        self.assertEqual(report["counts"]["missing_markers"], 1)
        self.assertEqual(report["coverage"]["pdf_pages_checked"], 0)
        self.copy.unlink()

        for pages in ((1, 1), (3, 2)):
            self.markdown_text(marker="".join(f"<!-- page: {number} -->\n" for number in pages))
            for mode in ((), ("--dry-run",)):
                run = self.cli("--out", self.copy.name, *mode)
                self.report(run, code=1, status="failed")
                self.assertIn("Duplicate or decreasing physical page marker at line 2", run.stderr)
                self.assertFalse(self.copy.exists())

        original = self.markdown_text(
            "An unmarked continuation follows.\f" + SPLIT
            + "\n\n<!-- page: 3 -->\n" + SPLIT
            + "\n\nlast effi¬\n<!-- page: 5 -->\nciency with context\n\n" + SPLIT
        )
        report = self.save()
        self.assertEqual(self.copy.read_bytes(), original)
        self.assertEqual(report["counts"]["uncertain_page"], 1)
        self.assertEqual(report["counts"]["pdf_disagreement"], 1)
        self.assertEqual(report["coverage"]["pdf_pages_checked"], 1)
        self.assertEqual(report["coverage"]["pdf_pages_unavailable"], 1)
        self.assertEqual(report["counts"]["pdf_page_unavailable"], 1)

    def test_candidate_boundaries_and_exact_possessives(self):
        valid = ["effi¬ ciency,", "effi\u00ad ciency’s,", "effi¬\nciency's,", "Effi\u00ad\nciency,"]
        excluded = [
            "effi\u00adciency", "self-effi¬ ciency", "effi¬ ciency-based",
            "еффи¬ циент", "еffi¬ ciency", "effi¬ Ciency", "effi-\nciency",
            "effi¬  ciency", "effi¬\n ciency", "effi¬\n    ciency",
            "effi¬  \nciency", "effi¬\\\nciency", "effi¬\n\nciency",
            "effi¬\f ciency", "effi¬\n<!-- page: 6 -->\nciency",
        ]
        pages = [
            f"<!-- page: {i} -->\ntest of {variant} today\n"
            for i, variant in enumerate(valid, start=1)
        ]
        appendix = "<!-- page: 5 -->\n" + "\n\n".join(f"test of {variant} today" for variant in excluded)
        self.make_pdf(
            PDF_LINES,
            lambda page: self.write_pdf_lines(page, ["test of effi", "ciency’s, today"]),
            PDF_LINES.replace("ciency,", "ciency's,"),
            PDF_LINES.replace("effi", "Effi"), PDF_LINES, PDF_LINES,
        )
        self.markdown.write_text(EVIDENCE + "\n\n" + "\n".join(pages) + appendix, encoding="utf-8")
        original = self.markdown.read_text(encoding="utf-8")
        report = self.save(joins=4)
        self.assertEqual(report["counts"]["visible_hyphen_split"], 1)
        self.assertEqual(report["counts"]["word_join"], 4)
        expected = original
        for variant in valid:
            expected = expected.replace(variant, variant.replace("¬", "").replace("\u00ad", "").replace(" ", "").replace("\n", ""), 1)
        self.assertEqual(self.copy.read_bytes(), expected.encode())

    def test_source_agreement_requires_exact_tokens(self):
        for markdown, source, matches in (
            ("test of effi¬ ciency, today's", PDF_LINES, False),
            (SPLIT, "test of effi\nciency, today's", False),
            ("test of effi¬ ciency's, today", PDF_LINES, False),
            (SPLIT, "test of effi\nciency's, today", False),
            ("test today's effi¬ ciency, today", "test today effi\nciency, today", False),
            ("test today effi¬ ciency, today", "test today's effi\nciency, today", False),
            ("test of effi¬ ciency, today's", "test of effi\nciency, today’s", False),
            ("test of 'effi¬ ciency', today", "test of effi\nciency', today", False),
            ("test of 'effi¬ ciency', today", "test of 'effi\nciency, today", False),
            ("test of 'effi¬ ciency', today", "test of 'effi\nciency', today", True),
            ("test of effi¬ ciency, today's", "test of effi\nciency, today's", True),
            ("café's effi¬ ciency's, findings’", "cafe\u0301's effi\nciency's, ﬁndings’", True),
            (SPLIT, "test of effi\nciency; today.", True),
        ):
            with self.subTest(markdown=markdown, source=source):
                original = self.markdown_text(markdown)
                self.make_pdf(lambda page: self.write_pdf_lines(page, source.splitlines()))
                report = self.save(joins=int(matches))
                if matches:
                    self.assertEqual(self.copy.read_bytes(), original.replace("¬ ".encode(), b"", 1))
                else:
                    self.assertEqual(report["counts"]["pdf_disagreement"], 1)
                    self.assertEqual(self.copy.read_bytes(), original)
                self.copy.unlink()

    def test_frozen_spelling_thresholds_and_hyphenated_competitor(self):
        self.make_pdf(PDF_LINES)
        for words, reason in (
            ("Efficiency,", "intact_count_1"),
            ("Efficiency and EFFICIENCY’S.", "intact_count_2"),
            ("Efficiency, EFFICIENCY and efficiency. Effi-ciency’s.", "hyphenated_spelling"),
            ("Efficiency, EFFICIENCY and efficiency. Self-efficiency.", None),
            ("Efficiency's, EFFICIENCY’S and efficiency.", None),
        ):
            with self.subTest(words=words):
                original = self.markdown_text(
                    SPLIT + "\n\nAn efficiency¬ broken spelling and odd¬ efficiency.",
                    evidence=words + " `efficiency efficiency efficiency`\n\n# efficiency efficiency efficiency",
                )
                report = self.save(joins=int(reason is None))
                if reason:
                    [finding] = [
                        entry for entry in report["findings"]
                        if entry["rule"] == reason and entry["line"] == 6
                    ]
                    self.assertEqual(finding["page"], 1)
                    self.assertEqual(self.copy.read_bytes(), original)
                else:
                    self.assertEqual(self.copy.read_bytes(), original.replace(SPLIT.encode(), SPLIT.replace("¬ ", "").encode()))
                self.copy.unlink()

    def test_adjacent_splits_only_gain_fresh_context_on_rerun(self):
        examples = (
            (
                "before effi¬ ciency govern¬ ment end",
                "before effi\nciency end\n\n"
                "efficiency govern\nment end",
                "before efficiency govern¬ ment end",
            ),
            (
                "begin govern¬ ment effi¬ ciency after",
                "begin effi\nciency after\n\n"
                "begin govern\nment efficiency",
                "begin govern¬ ment efficiency after",
            ),
        )
        for text, source, intermediate in examples:
            with self.subTest(order=text):
                self.make_pdf(source)
                original = self.markdown_text(text, evidence=EVIDENCE + " Government government GOVERNMENT.")
                run = self.cli("--out", self.copy.name)
                self.report(run, code=1, status="failed")
                self.assertIn("fresh rerun changes word_join at line 4", run.stderr)
                self.assertFalse(self.copy.exists())
                self.assertEqual(self.markdown.read_bytes(), original)

                # Removing the other split gives a positive control for the new neighbor.
                self.markdown_text(intermediate, evidence=EVIDENCE + " Government government GOVERNMENT.")
                self.report(self.cli(), joins=1)

    def test_normalized_pdf_keys_and_vetoes(self):
        def unicode_page(page):
            self.write_pdf_lines(page, ["cafe\u0301 effi¬", "ciency, ﬁndings"])

        self.make_pdf(unicode_page)
        with pdf.open_pdf(self.source) as document:
            spans = [
                span["text"] for block in pdf.page_text_blocks(document[0])
                for line in block["lines"] for span in line["spans"]
            ]
            self.assertEqual(spans, ["cafe\u0301 effi¬", "ciency, ﬁndings"])
        self.markdown_text("café effi¬ ciency, findings")
        self.save(joins=1)
        self.assertIn("café efficiency, findings", self.copy.read_text(encoding="utf-8"))
        self.copy.unlink()

        def image_only(page):
            pixel = pymupdf.Pixmap(pymupdf.csRGB, 1, 1, b"\xff\xff\xff", False)
            page.insert_image(pymupdf.Rect(50, 50, 100, 100), pixmap=pixel)

        original = self.markdown_text()
        for contents, reason in (
            ("effi\nciency, today", "pdf_disagreement"),
            ("test of effi\nciency,", "pdf_disagreement"),
            ("test of effi\nciency, tomorrow", "pdf_disagreement"),
            (PDF_LINES + "\n\n" + PDF_LINES, "pdf_ambiguous_text"),
            ("test of effi-\nciency, today", "pdf_visible_hyphen"),
            (image_only, "pdf_no_text"),
        ):
            with self.subTest(reason=reason, contents=contents):
                self.make_pdf(contents)
                report = self.save()
                self.assertEqual(report["counts"][reason], 1)
                self.assertEqual(self.copy.read_bytes(), original)
                if reason == "pdf_no_text":
                    self.assertEqual(report["coverage"]["pdf_pages_without_text"], 1)
                self.copy.unlink()

    def test_source_agreement_requires_the_actual_nearest_whole_words(self):
        self.markdown_text("test don't effi¬ ciency, дом today")
        for before, after, matches in (
            ("don't", "дом", True), ("doesn't", "дом", False), ("don't", "том", False),
        ):
            with self.subTest(before=before, after=after):
                lines = [f"test {before} effi", f"ciency, {after} today"]
                self.make_pdf(lambda page: self.write_pdf_lines(page, lines))
                report = self.report(self.cli(), joins=int(matches))
                if not matches:
                    self.assertEqual(report["counts"]["pdf_disagreement"], 1)
        self.markdown_text("effi¬ ciency, дом today")
        report = self.report(self.cli())
        self.assertEqual(report["counts"]["missing_context"], 1)

    def run_locally(self, *flags):
        """Invoke the CLI in-process for instrumented PDF and publication failures."""
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = run_command([
                "clean", *JSON_FLAGS, str(self.markdown), "--repair", "--source", str(self.source), *flags,
            ])
        return subprocess.CompletedProcess([], code, stdout.getvalue(), stderr.getvalue())

    def test_line_edges_intervening_lines_and_rotation(self):
        self.markdown_text()

        def rotated(page):
            page.insert_text((72, 72), PDF_LINES)
            page.set_rotation(90)

        for text in ("test of effi !\nciency, today", "test of effi\n! ciency, today", rotated):
            with self.subTest(text=text):
                self.make_pdf(text)
                report = self.report(self.cli())
                self.assertEqual(report["counts"]["pdf_ambiguous_layout"], 1)

    def test_geometry_uses_retained_spans_and_consecutive_lines_in_one_block(self):
        self.markdown_text()
        self.make_pdf(PDF_LINES)
        get_text = pymupdf.Page.get_text

        def geometry(page, *args, **kwargs):
            raw = get_text(page, *args, **kwargs)
            [block] = raw["blocks"]
            first, second = block["lines"]
            if case == "vertical":
                second["dir"], second["wmode"] = (0.0, 1.0), 1
            elif case == "nonincreasing":
                second["spans"][0]["origin"] = first["spans"][0]["origin"]
            elif case in {"disjoint", "filtered_overlap"}:
                span = second["spans"][0]
                span["bbox"] = (210, 75, 271, 91)
                span["origin"] = (210, span["origin"][1])
                second["bbox"] = span["bbox"]
                if case == "filtered_overlap":
                    bleed = {**span, "text": "discard", "bbox": (72, -40, 95, -20)}
                    second["spans"].insert(0, bleed)
                    second["bbox"] = (72, -40, 271, 91)
                    self.assertEqual(second["bbox"][0], first["bbox"][0])
            elif case == "intervening":
                span = first["spans"][0]
                block["lines"].insert(1, {**first, "spans": [{**span, "text": "…"}]})
            elif case == "separate_blocks":
                block["lines"].pop()
                raw["blocks"].append({**block, "lines": [second]})
            elif case == "columns":
                span = second["spans"][0]
                span["bbox"] = (100, 75, 165, 91)
                span["origin"] = (100, span["origin"][1])
                self.assertLess(span["bbox"][0], first["spans"][0]["bbox"][2])
            return raw

        for case in (
            "control", "vertical", "nonincreasing", "disjoint", "filtered_overlap",
            "intervening", "separate_blocks", "columns",
        ):
            with self.subTest(case=case), patch.object(pymupdf.Page, "get_text", geometry):
                report = self.report(self.run_locally(), joins=int(case == "control"))
                if case != "control":
                    self.assertEqual(report["counts"]["pdf_ambiguous_layout"], 1)

    def test_other_block_overlap_alone_vetoes_join(self):
        original = self.markdown_text()

        def interleaving_block(page):
            page.insert_text((72, 72), PDF_LINES)
            page.insert_text((110, 76), "overlap")

        self.make_pdf(interleaving_block)
        with pdf.open_pdf(self.source) as document:
            first, second, other = word_join.read_pdf_page(document[0], lambda text: text).lines
        self.assertEqual((first.text, second.text), tuple(PDF_LINES.splitlines()))
        self.assertEqual(first.block, second.block)
        self.assertNotEqual(first.block, other.block)
        self.assertTrue(first.horizontal and second.horizontal)
        height = max(first.height, second.height)
        self.assertLessEqual(abs(first.left - second.left), height)
        self.assertGreater(second.baseline, first.baseline)
        self.assertLessEqual(second.baseline - first.baseline, 2 * height)
        self.assertLess(max(first.left, second.left), min(first.right, second.right))
        self.assertLess(first.baseline, other.baseline)
        self.assertLess(other.baseline, second.baseline)
        self.assertLess(other.left, max(first.right, second.right))
        self.assertGreater(other.right, min(first.left, second.left))

        vetoed = self.save()
        self.assertEqual(vetoed["counts"]["pdf_ambiguous_layout"], 1)
        self.assertEqual(self.copy.read_bytes(), original)
        self.copy.unlink()

        self.make_pdf(PDF_LINES)
        self.save(joins=1)
        self.assertEqual(self.copy.read_bytes(), original.replace("¬ ".encode(), b""))

    def test_zero_joins_coverage_locations_and_redaction(self):
        sentinel = "PRIVATE-CANDIDATE-CONTEXT"
        address = "hidden-download.example"
        self.make_pdf("No matching source")
        self.markdown_text(
            f"{sentinel} test of effi¬ ciency, today\n\n"
            "This content downloaded from\n"
            f"\0\0{address} 2031-01-20T00:00 UTC\0\0\n"
            "All use subject to https://about.jstor.org/terms",
        )
        for json_output in (True, False):
            run = self.cli("--out", self.copy.name, "--dry-run", json_output=json_output)
            self.assertEqual(run.returncode, 0, run.stderr)
            for private in (sentinel, address, "2031-01-20", "about.jstor.org", "effi¬", "test of"):
                self.assertNotIn(private, run.stdout + run.stderr)
            self.assertFalse(self.copy.exists())
            if json_output:
                report = self.report(run)
                self.assertEqual(report["coverage"]["pdf_pages_checked"], 1)
                [finding] = [entry for entry in report["findings"] if entry["rule"] == "pdf_disagreement"]
                self.assertEqual((finding["line"], finding["page"]), (4, 1))
            else:
                self.assertIn("Verified joins: 0", run.stdout)
                self.assertIn("pdf_pages_checked=1", run.stdout)
                self.assertIn("page 1, line 4 (prose, 1): Repair skipped", run.stdout)

    def test_pdf_open_on_demand_and_closed_before_shared_publication_or_on_failure(self):
        self.make_pdf("Irrelevant", PDF_LINES, "Irrelevant")
        original = self.markdown_text(
            SPLIT + "\n\nAnother test of effi¬ ciency, tomorrow.", marker="<!-- page: 2 -->\n",
        )
        real_open, real_blocks, real_publish = pdf.open_pdf, word_join.page_text_blocks, outputs.publish_output

        for fail in (False, True):
            with self.subTest(fail=fail):
                handles, pages = [], []

                def open_source(path):
                    handles.append(real_open(path))
                    return handles[-1]

                def read_blocks(page, **kwargs):
                    pages.append(page.number + 1)
                    if fail:
                        raise RuntimeError("PRIVATE-READER-DETAILS")
                    return real_blocks(page, **kwargs)

                def publish(destination, text, **kwargs):
                    self.assertTrue(handles[0].is_closed)
                    self.assertEqual(kwargs["overwrite"], False)
                    return real_publish(destination, text, **kwargs)

                with (
                    patch.object(pdf, "open_pdf", side_effect=open_source) as opened,
                    patch.object(word_join, "page_text_blocks", side_effect=read_blocks),
                    patch.object(outputs, "publish_output", side_effect=publish) as publisher,
                ):
                    preview = self.run_locally("--out", str(self.copy), "--dry-run")
                    self.assertFalse(self.copy.exists())
                    run = self.run_locally("--out", str(self.copy))
                    self.assertEqual(opened.call_count, 2)
                    self.assertEqual(pages, [2, 2])
                    self.assertTrue(all(handle.is_closed for handle in handles))
                    self.assertNotIn("PRIVATE-READER-DETAILS", run.stdout + run.stderr)
                    if fail:
                        self.report(preview, code=1, status="failed")
                        self.report(run, code=1, status="failed")
                        self.assertIn("Could not read source PDF page 2", run.stderr)
                        publisher.assert_not_called()
                        self.assertFalse(self.copy.exists())
                    else:
                        self.report(preview, joins=1)
                        self.report(run, joins=1, status="completed")
                        publisher.assert_called_once()
                        self.assertEqual(self.copy.read_bytes(), original.replace("¬ ".encode(), b"", 1))
                        self.copy.unlink()

    def test_source_with_an_invalid_page_count_fails_with_a_report(self):
        original = self.markdown_text()
        self.make_pdf(*[PDF_LINES] * 12)
        # PyMuPDF will not save this count, so replace it with one of equal length.
        self.source.write_bytes(self.source.read_bytes().replace(b"/Count 12", b"/Count -2"))

        run = self.cli()

        self.report(run, code=1, status="failed")
        self.assertIn("Could not read source PDF page", run.stderr)
        self.assertEqual(self.markdown.read_bytes(), original)

    def test_verifier_rejects_proposed_deletion_inside_protected_text(self):
        original = self.markdown_text("`" + SPLIT + "`")
        self.make_pdf(PDF_LINES)
        start = original.decode().index("¬")
        proposal = word_join.Split(start, start + 2, 1, "effi", "ciency", "of", "today")
        with patch.object(word_join, "propose_joins", return_value=([(proposal, "")], {})):
            run = self.run_locally("--out", str(self.copy))
        self.report(run, code=1, status="failed")
        self.assertIn("invalid word_join deletion at line 4", run.stderr)
        self.assertFalse(self.copy.exists())
        self.assertEqual(self.markdown.read_bytes(), original)
