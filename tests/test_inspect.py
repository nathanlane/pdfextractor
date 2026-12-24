import json
import os
from pathlib import Path
import subprocess
import sysconfig
import tempfile
import unittest

import pymupdf

from pdfextractor.pdf import COVERAGE_DICT_FLAGS, page_coverage, page_text_blocks


DIGITAL_TEXT = "Research notes contain forty or more embedded characters per line."
CLEAN_PROSE_PAGE = (
    "Historical economic research examines regional trade balances across decades.\n"
    "Archival census records document industrial output growth and labor shifts.\n"
    "Empirical studies verify primary sources before publishing statistical summaries."
)
MIXED_UNCLEAN_PAGE = (
    "Historical economic research examines regional trade balances across decades.\n"
    "Archival census records w0rd t4ble d2ta r3port v5lue s6mple.\n"
    "r\u0435port t\u0430ble v\u0430lue d\u0430ta m\u0435tric s\u0430mple."
)
UNICODE_FONT_CANDIDATES = (
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
    Path("/usr/share/fonts/truetype/freefont/FreeSans.ttf"),
    Path("/Library/Fonts/Arial Unicode.ttf"),
    Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
    Path("C:/Windows/Fonts/arial.ttf"),
)


def find_unicode_ttf() -> Path:
    for candidate in UNICODE_FONT_CANDIDATES:
        if candidate.is_file():
            return candidate
    raise unittest.SkipTest("No system Unicode TrueType font available")


class InspectCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inputs = self.root / "papers here"
        self.home = self.root / "home é"
        self.config = self.root / "config"
        for directory in (self.inputs, self.home, self.config):
            directory.mkdir()

    def write_pdf(self, filename, *pages):
        with pymupdf.open() as document:
            for text in pages:
                page = document.new_page()
                if isinstance(text, bytes):
                    page.insert_image(page.rect, stream=text)
                elif text is not None:
                    page.insert_text((72, 72), text)
            document.save(self.inputs / filename)

    def scan_image(self):
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((72, 72), DIGITAL_TEXT)
            return page.get_pixmap().tobytes("png")

    def run_cli(self, *args):
        executable = "pdfextractor.exe" if os.name == "nt" else "pdfextractor"
        return subprocess.run(
            [Path(sysconfig.get_path("scripts")) / executable, *args],
            cwd=self.inputs,
            env={
                "PATH": os.defpath,
                "HOME": str(self.home),
                "USERPROFILE": str(self.home),
                "XDG_CONFIG_HOME": str(self.config),
                "NO_COLOR": "1",
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_installed_inspection_reports_embedded_text_without_writes(self):
        self.write_pdf("digital.pdf", DIGITAL_TEXT, DIGITAL_TEXT)
        before = (self.inputs / "digital.pdf").read_bytes()

        run = self.run_cli("inspect", "--json", "--non-interactive", "digital.pdf")

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["input"], "digital.pdf")
        self.assertEqual(result["page_count"], 2)
        self.assertEqual(result["total_pages"], 2)
        self.assertEqual(result["character_count"], 114)
        self.assertEqual(result["suspect_pages"], [])
        self.assertEqual(result["warnings"], [])
        self.assertIn("digital.pdf", run.stderr)
        self.assertEqual(list(self.inputs.iterdir()), [self.inputs / "digital.pdf"])
        self.assertEqual((self.inputs / "digital.pdf").read_bytes(), before)
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(list(self.config.iterdir()), [])

    def test_only_a_current_home_prefix_expands_in_direct_arguments(self):
        (self.inputs / "~").mkdir()
        (self.inputs / "~draft-99").mkdir()
        self.write_pdf(self.home / "paper.pdf", DIGITAL_TEXT)
        self.write_pdf("~/paper.pdf", DIGITAL_TEXT, DIGITAL_TEXT)
        self.write_pdf("~draft-99/paper.pdf", *([DIGITAL_TEXT] * 3))
        self.write_pdf("paper.pdf", *([DIGITAL_TEXT] * 4))

        paths = ("~/paper.pdf", "./~/paper.pdf", "~draft-99/paper.pdf", "paper.pdf")
        expected = [
            (str(self.home / "paper.pdf"), 1),
            (str(self.inputs.resolve() / "~" / "paper.pdf"), 2),
            (str(Path("~draft-99/paper.pdf")), 3),
            ("paper.pdf", 4),
        ]
        if os.name == "nt":
            paths += (r"~\paper.pdf",)
            expected.append(expected[0])
        paths += (str(self.inputs / "paper.pdf"),)
        expected.append((str(self.inputs / "paper.pdf"), 4))

        machine = self.run_cli("inspect", "--json", *paths)
        human = self.run_cli("inspect", *paths)
        self.assertEqual(machine.returncode, 0, machine.stderr)
        self.assertEqual(human.returncode, 0, human.stderr)
        results = json.loads(machine.stdout)["results"]
        self.assertEqual(
            [(result["input"], result["page_count"]) for result in results], expected,
        )
        for path, count in expected:
            self.assertIn(f"{path}: {count} pages", human.stdout)

    def test_web_urls_are_rejected_without_echoing_credentials_or_writing_files(self):
        self.write_pdf("local.pdf", DIGITAL_TEXT)
        url = "https://example.invalid/paper.pdf?q=private-marker"
        for args in (
            ("inspect", url),
            ("extract", "local.pdf", f"  {url.upper()}  "),
            ("extract", "--output-dir", url, "local.pdf"),
            ("ocr", "--yes", "--save-report", "report.json", url),
            ("ocr", "--dry-run", "--save-report", url + ".json", "missing.pdf"),
            ("lint", url.replace("https:", "http:")),
        ):
            with self.subTest(args=args):
                run = self.run_cli(*args, "--non-interactive", "--json")
                self.assertEqual(run.returncode, 2, run.stderr)
                report = json.loads(run.stdout)
                self.assertEqual(report["results"], [])
                self.assertIn("local", report["error"])
                self.assertNotIn("private-marker", (run.stdout + run.stderr).lower())
                self.assertEqual(list(self.inputs.iterdir()), [self.inputs / "local.pdf"])

    def test_page_selection_uses_one_based_physical_numbers(self):
        self.write_pdf("pages.pdf", DIGITAL_TEXT, "A", "BC", "DEF")
        for selection, page_count, character_count in (("2", 1, 1), ("3-4", 2, 5)):
            with self.subTest(selection=selection):
                run = self.run_cli("inspect", "--json", "--pages", selection, "pages.pdf")
                self.assertEqual(run.returncode, 0, run.stderr)
                [result] = json.loads(run.stdout)["results"]
                self.assertEqual(result["page_count"], page_count)
                self.assertEqual(result["total_pages"], 4)
                self.assertEqual(result["character_count"], character_count)

    def test_inspection_distinguishes_sparse_and_empty_pages(self):
        self.write_pdf("mixed.pdf", "a" * 49, "b" * 50, None, "   ", self.scan_image())

        run = self.run_cli("inspect", "--json", "mixed.pdf")

        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["character_count"], 99)
        self.assertEqual(result["sparse_pages"], [1])
        self.assertEqual(result["empty_pages"], [3, 4, 5])
        self.assertEqual(len(result["warnings"]), 4)
        self.assertTrue(all("OCR" in warning for warning in result["warnings"]))

    def test_unreadable_pdf_fails_individually_and_scan_inspection_succeeds(self):
        self.write_pdf("before.pdf", DIGITAL_TEXT)
        (self.inputs / "unreadable.pdf").write_bytes(b"%PDF-1.4\nnot a readable PDF")
        self.write_pdf("scan.pdf", self.scan_image())
        before = {path.name: path.read_bytes() for path in self.inputs.iterdir()}

        run = self.run_cli(
            "inspect", "--json", "before.pdf", "unreadable.pdf", "scan.pdf"
        )

        self.assertEqual(run.returncode, 1, run.stderr)
        first, unreadable, scan = json.loads(run.stdout)["results"]
        self.assertEqual(first["status"], "completed")
        self.assertEqual(unreadable["input"], "unreadable.pdf")
        self.assertEqual(unreadable["status"], "failed")
        self.assertIn("unreadable.pdf", run.stderr)
        self.assertEqual(scan["input"], "scan.pdf")
        self.assertEqual(scan["status"], "completed")
        self.assertEqual(scan["character_count"], 0)
        self.assertEqual(scan["empty_pages"], [1])
        self.assertEqual({path.name: path.read_bytes() for path in self.inputs.iterdir()}, before)

    def test_damaged_page_tree_fails_alone_in_a_batch(self):
        self.write_pdf("good.pdf", DIGITAL_TEXT)
        for key, value, error in (("Kids", "[null]", "page tree"), ("Count", "2", "not in document")):
            with self.subTest(key=key):
                with pymupdf.open(self.inputs / "good.pdf") as document:
                    root = int(document.xref_get_key(document.pdf_catalog(), "Pages")[1].split()[0])
                    document.xref_set_key(root, key, value)
                    document.save(self.inputs / "damaged.pdf")

                run = self.run_cli("inspect", "--json", "damaged.pdf", "good.pdf")

                self.assertEqual(run.returncode, 1, run.stderr)
                damaged, good = json.loads(run.stdout)["results"]
                self.assertEqual(damaged["status"], "failed")
                self.assertIn(error, damaged["error"])
                self.assertEqual(good["status"], "completed")

    def test_range_too_large_for_one_readable_pdf_rejects_entire_batch(self):
        self.write_pdf("ten.pdf", *([None] * 10))
        self.write_pdf("five.pdf", *([None] * 5))
        before = {path.name: path.read_bytes() for path in self.inputs.iterdir()}

        run = self.run_cli("inspect", "--json", "--pages", "1-10", "ten.pdf", "five.pdf")

        self.assertEqual(run.returncode, 2, run.stderr)
        payload = json.loads(run.stdout)
        self.assertEqual(payload["results"], [])
        self.assertIn("five.pdf", payload["error"])
        self.assertIn("5 pages", payload["error"])
        self.assertNotIn("Inspecting ten.pdf", run.stderr)
        self.assertEqual({path.name: path.read_bytes() for path in self.inputs.iterdir()}, before)

    def test_invalid_arguments_are_json_preflight_errors(self):
        self.write_pdf("digital.pdf", DIGITAL_TEXT)
        for arguments in (
            (),
            ("--unknown", "digital.pdf"),
            ("--pages", "0", "digital.pdf"),
            ("--pages", "2-1", "digital.pdf"),
            ("--pages", "1,2", "digital.pdf"),
        ):
            with self.subTest(arguments=arguments):
                run = self.run_cli("inspect", "--json", *arguments)
                self.assertEqual(run.returncode, 2, run.stderr)
                payload = json.loads(run.stdout)
                self.assertEqual(payload["results"], [])
                self.assertTrue(payload["error"])

    def test_help_lists_inspection_and_its_noninteractive_options(self):
        root_help = self.run_cli("--help")
        inspect_help = self.run_cli("inspect", "--help")

        self.assertEqual(root_help.returncode, 0, root_help.stderr)
        self.assertIn("inspect", root_help.stdout)
        self.assertEqual(inspect_help.returncode, 0, inspect_help.stderr)
        for flag in ("--pages", "--non-interactive", "--json"):
            self.assertIn(flag, inspect_help.stdout)

    def test_overflowing_on_page_span_is_counted_while_off_page_bleed_is_excluded(self):
        pdf_path = self.inputs / "overflow.pdf"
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
            document.save(pdf_path)

        whole = self.run_cli("inspect", "--json", pdf_path.name)
        self.assertEqual(whole.returncode, 0, whole.stderr)
        [whole_result] = json.loads(whole.stdout)["results"]
        self.assertEqual(whole_result["page_count"], 2)
        self.assertEqual(whole_result["total_pages"], 2)
        self.assertEqual(whole_result["character_count"], 104)
        self.assertEqual(whole_result["sparse_pages"], [2])
        self.assertEqual(whole_result["empty_pages"], [])

        selected = self.run_cli("inspect", "--json", "--pages", "2", pdf_path.name)
        self.assertEqual(selected.returncode, 0, selected.stderr)
        [page_result] = json.loads(selected.stdout)["results"]
        self.assertEqual(page_result["page_count"], 1)
        self.assertEqual(page_result["total_pages"], 2)
        self.assertNotIn("page_start", page_result)
        self.assertNotIn("page_end", page_result)
        self.assertEqual(page_result["character_count"], 29)
        self.assertEqual(page_result["sparse_pages"], [2])
        self.assertEqual(page_result["empty_pages"], [])

    def test_page_text_blocks_preserves_zero_area_on_page_spans_and_excludes_off_page_spans(self):
        class StubPage:
            rect = pymupdf.Rect(0, 0, 200, 200)

            def get_text(self, mode, *, flags, clip):
                assert mode == "dict"
                assert clip == pymupdf.INFINITE_RECT()
                return {
                    "blocks": [
                        {
                            "bbox": (0, 0, 320, 200),
                            "lines": [
                                {
                                    "dir": (1.0, 0.0),
                                    "spans": [
                                        {"text": "NORMAL", "bbox": (20, 40, 80, 52)},
                                        {"text": "ZEROHEIGHT", "bbox": (50, 100, 120, 100)},
                                        {"text": "ZEROWIDTH", "bbox": (50, 80, 50, 100)},
                                        {"text": "POINT", "bbox": (50, 100, 50, 100)},
                                        {"text": "OVERFLOWZERO", "bbox": (150, 100, 260, 100)},
                                        {"text": "OFFPOINT", "bbox": (250, 100, 250, 100)},
                                        {"text": "OFFSEGMENT", "bbox": (250, 100, 320, 100)},
                                        {
                                            "text": "SENTINEL",
                                            "bbox": (
                                                2147483520.0,
                                                2147483520.0,
                                                -2147483648.0,
                                                -2147483648.0,
                                            ),
                                        },
                                        {"text": "OFFNORMAL", "bbox": (250, 80, 320, 100)},
                                    ],
                                }
                            ],
                        }
                    ]
                }

        page = StubPage()
        blocks = page_text_blocks(page)
        kept = [
            span["text"]
            for block in blocks
            for line in block["lines"]
            for span in line["spans"]
        ]
        expected = ["NORMAL", "ZEROHEIGHT", "ZEROWIDTH", "POINT", "OVERFLOWZERO"]
        self.assertEqual(kept, expected)
        counts, coverage = page_coverage([page], range(1, 2))
        expected_count = sum(len(text) for text in expected)
        self.assertEqual(counts, {1: expected_count})
        self.assertEqual(coverage["character_count"], expected_count)

    def write_unicode_pdf(self, filename, *pages):
        font_path = find_unicode_ttf()
        path = self.inputs / filename
        with pymupdf.open() as document:
            for text in pages:
                page = document.new_page()
                if text is not None:
                    page.insert_font(fontname="uni", fontfile=str(font_path))
                    page.insert_text((72, 72), text, fontname="uni", fontsize=11)
            document.save(path)
        return path

    def test_low_clean_ratio_flags_suspect_pages_with_collapsed_range_warning(self):
        pdf = self.write_unicode_pdf(
            "suspect_ranges.pdf",
            CLEAN_PROSE_PAGE,
            MIXED_UNCLEAN_PAGE,
            MIXED_UNCLEAN_PAGE,
            MIXED_UNCLEAN_PAGE,
            CLEAN_PROSE_PAGE,
            MIXED_UNCLEAN_PAGE,
        )
        expected_warning = (
            "Pages 2-4, 6 have suspect embedded text "
            "(possible rotated table or degraded OCR). Consider OCR."
        )

        machine = self.run_cli("inspect", "--json", "--non-interactive", pdf.name)
        self.assertEqual(machine.returncode, 0, machine.stderr)
        [result] = json.loads(machine.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["empty_pages"], [])
        self.assertEqual(result["sparse_pages"], [])
        self.assertEqual(result["suspect_pages"], [2, 3, 4, 6])
        self.assertEqual(result["warnings"], [expected_warning])

        human = self.run_cli("inspect", pdf.name)
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertEqual(
            human.stdout.strip(),
            f"{pdf.name}: 6 pages, {result['character_count']} characters",
        )
        self.assertIn(f"{pdf.name}: {expected_warning}", human.stderr)

    def test_empty_sparse_and_suspect_classifications_are_mutually_exclusive(self):
        # 25 single-char garbled tokens (>= 20-token gate) totaling 25 chars (< 50-char gate)
        sparse_garbled = " ".join(["x", "q", "z", "k", "m"] * 5)
        pdf = self.write_unicode_pdf(
            "exclusive.pdf", None, sparse_garbled, MIXED_UNCLEAN_PAGE,
        )

        run = self.run_cli("inspect", "--json", "--non-interactive", pdf.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["empty_pages"], [1])
        self.assertEqual(result["sparse_pages"], [2])
        self.assertEqual(result["suspect_pages"], [3])
        self.assertEqual(
            set(result["empty_pages"]) & set(result["sparse_pages"]), set(),
        )
        self.assertEqual(
            set(result["empty_pages"]) & set(result["suspect_pages"]), set(),
        )
        self.assertEqual(
            set(result["sparse_pages"]) & set(result["suspect_pages"]), set(),
        )

    def test_multiline_corrupt_characters_flag_page_while_single_line_is_exempt(self):
        font_path = find_unicode_ttf()
        pdf_path = self.inputs / "broken_tounicode.pdf"
        broken_part_a = "BrokenGlyphSequenceA"  # 20 glyphs
        broken_part_b = "BrokenGlyphSequenceB"  # 20 glyphs
        expected_fffd = len(broken_part_a) + len(broken_part_b)  # 40 glyphs (~16.2% of page)
        with pymupdf.open() as document:
            page1 = document.new_page()
            page1.insert_text((72, 72), CLEAN_PROSE_PAGE, fontname="helv", fontsize=11)
            page1.insert_font(fontname="broken", fontfile=str(font_path))
            page1.insert_text((72, 200), broken_part_a, fontname="broken", fontsize=11)
            page1.insert_text((72, 230), broken_part_b, fontname="broken", fontsize=11)

            page2 = document.new_page()
            page2.insert_text((72, 72), CLEAN_PROSE_PAGE, fontname="helv", fontsize=11)
            page2.insert_font(fontname="broken", fontfile=str(font_path))
            page2.insert_text(
                (72, 200), broken_part_a + broken_part_b, fontname="broken", fontsize=11,
            )

            document.subset_fonts()
            stripped = 0
            for page_index in range(len(document)):
                for font in document.get_page_fonts(page_index):
                    xref = font[0]
                    if document.xref_get_key(xref, "ToUnicode")[0] != "null":
                        document.xref_set_key(xref, "ToUnicode", "null")
                        stripped += 1
            self.assertGreater(stripped, 0)
            document.save(pdf_path)

        with pymupdf.open(pdf_path) as document:
            decoded_stats = []
            for page in document:
                blocks = page_text_blocks(page, flags=COVERAGE_DICT_FLAGS)
                fffd_chars = 0
                fffd_lines = 0
                total_chars = 0
                for block in blocks:
                    for line in block["lines"]:
                        line_text = "".join(span["text"] for span in line["spans"])
                        total_chars += sum(not char.isspace() for char in line_text)
                        line_fffd = line_text.count("\ufffd")
                        if line_fffd:
                            fffd_chars += line_fffd
                            fffd_lines += 1
                decoded_stats.append((fffd_chars, fffd_lines, total_chars))

        (p1_fffd, p1_lines, p1_total), (p2_fffd, p2_lines, p2_total) = decoded_stats
        self.assertEqual(p1_fffd, expected_fffd)
        self.assertEqual(p2_fffd, expected_fffd)
        self.assertEqual(p1_lines, 2)
        self.assertEqual(p2_lines, 1)
        self.assertGreaterEqual(p1_fffd / p1_total, 0.15)
        self.assertGreaterEqual(p2_fffd / p2_total, 0.15)

        run = self.run_cli("inspect", "--json", "--non-interactive", pdf_path.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["suspect_pages"], [1])
        self.assertEqual(
            result["warnings"],
            [
                "Page 1 has suspect embedded text "
                "(possible rotated table or degraded OCR). Consider OCR."
            ],
        )

    def test_single_character_fragmentation_flags_page_above_threshold_with_clean_ratio(self):
        clean_words = ["research"] * 75
        fragments = ["x", "b", "k", "m", "q"] * 5  # 25 non-a/i non-digit non-separator
        lines = []
        for idx in range(0, 75, 15):
            lines.append(" ".join(clean_words[idx : idx + 15]))
        lines.append(" ".join(fragments))
        self.write_pdf("fragmented.pdf", "\n".join(lines))

        run = self.run_cli("inspect", "--json", "--non-interactive", "fragmented.pdf")
        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["suspect_pages"], [1])

        control_tokens = ["a", "I", "5", "7", "9"] * 5
        control_lines = lines[:-1] + [" ".join(control_tokens)]
        self.write_pdf("fragmented_control.pdf", "\n".join(control_lines))
        control_run = self.run_cli("inspect", "--json", "--non-interactive", "fragmented_control.pdf")
        self.assertEqual(control_run.returncode, 0, control_run.stderr)
        [control_result] = json.loads(control_run.stdout)["results"]
        self.assertEqual(control_result["suspect_pages"], [])

    def test_degraded_vertical_lines_flag_only_rotated_mid_clean_page(self):
        # 37 clean words + 13 multi-char unclean tokens = 50 tokens (clean = 0.74 in [0.68, 0.80))
        tokens = ["research"] * 37 + ["w0rd"] * 13
        text_lines = [" ".join(tokens[i : i + 10]) for i in range(0, 50, 10)]
        pdf_path = self.inputs / "vertical_signal.pdf"
        with pymupdf.open() as document:
            page1 = document.new_page()
            for idx, line in enumerate(text_lines):
                page1.insert_text((100 + idx * 24, 700), line, fontsize=11, rotate=90)

            page2 = document.new_page()
            for idx, line in enumerate(text_lines):
                page2.insert_text((72, 100 + idx * 24), line, fontsize=11, rotate=0)

            page3 = document.new_page()
            jp_line = "台湾の経済発展は一九六〇年代に急速に進んだ。"
            for idx in range(25):
                page3.insert_text(
                    (60 + idx * 18, 700), jp_line, fontname="china-s", fontsize=10, rotate=90,
                )
            document.save(pdf_path)

        run = self.run_cli("inspect", "--json", "--non-interactive", pdf_path.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["suspect_pages"], [1])

    def test_false_positive_guardrails_pass_clean_tables_multilingual_cjk_and_bullets(self):
        font_path = find_unicode_ttf()
        pdf_path = self.inputs / "clean_guardrails.pdf"
        with pymupdf.open() as document:
            # Page 1: clean numerical statistical table
            page1 = document.new_page()
            page1.insert_text(
                (72, 72),
                "Period S$ US$ HK$ Growth Index Share Decade Ordinal\n"
                "1965-80 S$1,053 US$5 $10 -0.1 12.5% 1960s 21st\n"
                "1980-95 S$ 2,410 +3.4 18.2% 1980s 22nd\n"
                "1995-10 S$ 4,825 -0.8 24.7% 1990s 23rd",
                fontsize=11,
            )

            # Page 2: accented Latin (including NFD e\u0301 and ª/º), Cyrillic, CJK, and Hangul
            page2 = document.new_page()
            page2.insert_font(fontname="uni", fontfile=str(font_path))
            page2.insert_text(
                (72, 72),
                "Économie française comparative study of São Paulo trade networks.\n"
                "E\u0301tude re\u0301sume\u0301 N\u00ba D\u00aa compare Moscow Москва экономика data.\n"
                "Bilingual citations preserve accented names and regional terms.",
                fontname="uni",
                fontsize=11,
            )
            page2.insert_text(
                (72, 160),
                "1960年 経済発展 統計年鑑 貿易収支 産業構造",
                fontname="china-s",
                fontsize=11,
            )
            page2.insert_text(
                (72, 190),
                "한국의 경제 발전과 무역 통계 분석",
                fontname="korea-s",
                fontsize=11,
            )

            # Page 3: 25 lines of unspaced Japanese prose (Han, Hiragana, Katakana/ー, 〇/々/〆)
            page3 = document.new_page()
            jp_line = "台湾の経済発展は一九六〇年代に急速に進んだ。人々やデータ分析・〆切。"
            for idx in range(25):
                page3.insert_text(
                    (72, 60 + idx * 24), jp_line, fontname="japan", fontsize=10,
                )

            # Page 4: bullet-separated title page (20 clean words + 10 spaced separators)
            page4 = document.new_page()
            page4.insert_text(
                (72, 72),
                "Economic • History — Monograph Series\n"
                "Trade • Balance — Archival Ledger\n"
                "Regional • Output — Census Survey\n"
                "Annual • Summary — Index Notes\n"
                "Volume • Tables — Report Edition",
                fontsize=11,
            )
            document.save(pdf_path)

        run = self.run_cli("inspect", "--json", "--non-interactive", pdf_path.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["empty_pages"], [])
        self.assertEqual(result["sparse_pages"], [])
        self.assertEqual(result["suspect_pages"], [])
        self.assertEqual(result["warnings"], [])

        # Control: multi-char symbol tokens stay unclean while keeping fragmentation at 0.0
        # (20 clean + 10 multi-char symbols -> 20/30 = 0.667 < 0.68, frag = 0.0 <= 0.22)
        self.write_pdf(
            "symbol_soup.pdf",
            "Economic ^~ History )> Monograph Series\n"
            "Trade [] Balance >< Archival Ledger\n"
            "Regional ^~ Output )> Census Survey\n"
            "Annual [] Summary >< Index Notes\n"
            "Volume ^~ Tables )> Report Edition",
        )
        soup_run = self.run_cli("inspect", "--json", "--non-interactive", "symbol_soup.pdf")
        self.assertEqual(soup_run.returncode, 0, soup_run.stderr)
        [soup_result] = json.loads(soup_run.stdout)["results"]
        self.assertEqual(soup_result["suspect_pages"], [1])

        # Control: separators are excluded from the 20-token gate
        # (15 unclean tokens >= 50 chars + 10 spaced separators -> 15 < 20 evaluated tokens)
        self.write_pdf(
            "separator_gate.pdf",
            "w0rd1 • t4ble2 — d2ta3\n"
            "r3port4 • v5lue5 — s6mple6\n"
            "m7tric7 • c8nsus8 — l9dger9\n"
            "t0tal1 • s2ries2 — i3dex3\n"
            "n4tes4 • f5gure5 — c6art6",
        )
        gate_run = self.run_cli("inspect", "--json", "--non-interactive", "separator_gate.pdf")
        self.assertEqual(gate_run.returncode, 0, gate_run.stderr)
        [gate_result] = json.loads(gate_run.stdout)["results"]
        self.assertGreaterEqual(gate_result["character_count"], 50)
        self.assertEqual(gate_result["sparse_pages"], [])
        self.assertEqual(gate_result["suspect_pages"], [])
        self.assertEqual(gate_result["warnings"], [])

    def test_page_range_inspection_reports_physical_suspect_page_numbers(self):
        pdf = self.write_unicode_pdf(
            "suspect_range_selection.pdf",
            CLEAN_PROSE_PAGE,
            MIXED_UNCLEAN_PAGE,
            MIXED_UNCLEAN_PAGE,
            MIXED_UNCLEAN_PAGE,
            CLEAN_PROSE_PAGE,
            MIXED_UNCLEAN_PAGE,
        )
        expected_warning = (
            "Pages 2-4, 6 have suspect embedded text "
            "(possible rotated table or degraded OCR). Consider OCR."
        )

        run = self.run_cli(
            "inspect", "--pages", "2-6", "--json", "--non-interactive", pdf.name,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        self.assertEqual(result["page_count"], 5)
        self.assertEqual(result["total_pages"], 6)
        self.assertEqual(result["suspect_pages"], [2, 3, 4, 6])
        self.assertEqual(result["warnings"], [expected_warning])

    def test_page_coverage_reads_dict_once_per_page_with_cid_flag_cleared(self):
        calls = []

        class StubPage:
            rect = pymupdf.Rect(0, 0, 612, 792)

            def __init__(self, lines):
                self._lines = lines

            def get_text(self, mode, *, flags, clip):
                calls.append((mode, flags, clip))
                return {
                    "blocks": [
                        {
                            "bbox": (0, 0, 500, 500),
                            "lines": [
                                {
                                    "dir": (1.0, 0.0),
                                    "spans": [{"text": text, "bbox": (72, 72, 400, 84)}],
                                }
                                for text in self._lines
                            ],
                        }
                    ]
                }

        clean_lines = CLEAN_PROSE_PAGE.splitlines()
        pua_multi = StubPage([*clean_lines, "\ue000" * 15, "\x07" * 15])
        pua_single = StubPage([*clean_lines, "\ue000" * 15 + " " + "\x07" * 15])

        counts, coverage = page_coverage([pua_multi, pua_single], range(1, 3))
        self.assertEqual(len(calls), 2)
        for mode, flags, clip in calls:
            self.assertEqual(mode, "dict")
            self.assertEqual(flags, COVERAGE_DICT_FLAGS)
            self.assertEqual(flags & pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE, 0)
            self.assertEqual(clip, pymupdf.INFINITE_RECT())
        self.assertEqual(counts[1], counts[2])
        self.assertEqual(coverage["suspect_pages"], [1])
