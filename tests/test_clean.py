"""Exercise Markdown preview and publication with synthetic inputs."""

import codecs
from contextlib import redirect_stderr, redirect_stdout
import errno
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from unittest.mock import patch

from ftfy import ExplainedText, fix_encoding_and_explain
import pymupdf

from pdfextractor import outputs, postprocess
from pdfextractor.cli import run_command


# Faults that cannot be expressed by file contents enter through the same main()
# as the installed script, with the real preflight, verifier and writer.
INJECT_FAULT = """
import json
import sys
from unittest.mock import patch

from ftfy import ExplainedText
from pdfextractor import outputs, postprocess
from pdfextractor.cli import main

fault, before, after = json.loads(sys.argv.pop(1))
transform = postprocess._transform
transport_edits = postprocess._transport_edits
prose_edits = postprocess._prose_edits
decoder = postprocess.fix_encoding_and_explain
publish_staged = outputs._publish_staged

def wrong_candidate(text):
    candidate, journal, lines, skips = transform(text)
    return candidate.replace(before, after), journal, lines, skips

def wrong_edits(text):
    edits = transport_edits(text)
    if fault == "overlap":
        return edits + [edits[0]]
    if fault == "rerun" and text.startswith("\\ufeff"):
        return edits
    start = text.index(before)
    return edits + [postprocess.Edit("line_ending", start, before, after, 2)]

def wrong_prose_edits(lines, rule, changes):
    edits = prose_edits(lines, rule, changes)
    if rule != "nfc":
        return edits
    if fault == "prose_overlap":
        return edits + [edits[0]]
    line = next(line for line in lines if before in line.text)
    return edits + [postprocess.Edit(rule, line.start + line.text.index(before),
                                     before, after, line.number, line.page)]

def injected_encoding(span, config):
    if span != before:
        return decoder(span, config)
    return ExplainedText(after, [("encode", "sloppy-windows-1252"), ("decode", "utf-8")])

def competing_writer(staged, destination, *, overwrite):
    assert not overwrite
    assert staged.read_bytes() == b"safe\\n"
    with destination.open("xb") as stream:
        stream.write(b"winner")
    publish_staged(staged, destination, overwrite=overwrite)

if fault == "race":
    target = patch.object(outputs, "_publish_staged", competing_writer)
elif fault == "publish":
    target = patch.object(outputs, "_publish_staged", side_effect=OSError("publication refused"))
elif fault == "replay":
    target = patch.object(postprocess, "_transform", wrong_candidate)
elif fault.startswith("prose_"):
    target = patch.object(postprocess, "_prose_edits", wrong_prose_edits)
elif fault == "encoding":
    target = patch.object(postprocess, "fix_encoding_and_explain", injected_encoding)
else:
    target = patch.object(postprocess, "_transport_edits", wrong_edits)

with target:
    sys.exit(main())
"""


class CleanCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "paper.md"

    def write(self, original):
        data = original.encode("utf-8") if isinstance(original, str) else original
        self.source.write_bytes(data)
        return data

    def cli(self, *args, mode="json", source="paper.md", fault=None):
        name = "pdfextractor.exe" if os.name == "nt" else "pdfextractor"
        launch = [str(Path(sysconfig.get_path("scripts")) / name)]
        if fault is not None:
            launch = [sys.executable, "-c", INJECT_FAULT, json.dumps(fault)]
        flags = ("--json", "--non-interactive") if mode == "json" else ()
        return subprocess.run(
            [*launch, "clean", *flags, source, *args],
            cwd=self.root, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", timeout=20,
            env={
                **os.environ,
                "NO_COLOR": "1",
                "PYTHONIOENCODING": "utf-8",
                "HOME": str(self.root),
                "USERPROFILE": str(self.root),
                "XDG_CONFIG_HOME": str(self.root / "config"),
            },
        )

    def result(self, run, code, status, *, changed, published, verified):
        self.assertEqual(run.returncode, code, run.stderr)
        envelope = json.loads(run.stdout)
        self.assertEqual(set(envelope), {"results"})
        [result] = envelope["results"]
        self.assertEqual(
            {key: result[key] for key in ("status", "changed", "published", "verified")},
            dict(status=status, changed=changed, published=published, verified=verified),
        )
        return result

    def test_transport_changes_only_bom_and_cr_conventions(self):
        original = self.write(
            "\ufeff<!-- page: 3 -->\r\n\r"
            "  Ｏ cafÃ© &amp; [1] −4.5%\t  \r\n"
            "hard break\\\r"
            "left\fafter feed\u2028line\u2029paragraph\u00a0space\ufeffmiddle\r\n"
            "<!-- page: 8 -->\r"
            "| A | B |\r| --- | --- |\r| ﬁ | 1,200 |  "
        )
        expected = (
            "<!-- page: 3 -->\n\n"
            "  Ｏ cafÃ© &amp; [1] −4.5%\t  \n"
            "hard break\\\n"
            "left\fafter feed\u2028line\u2029paragraph\u00a0space\ufeffmiddle\n"
            "<!-- page: 8 -->\n"
            "| A | B |\n| --- | --- |\n| ﬁ | 1,200 |  "
        ).encode("utf-8")

        preview = self.cli()
        planned = self.result(preview, 0, "planned", changed=True, published=False, verified=True)
        self.assertEqual(list(self.root.iterdir()), [self.source])

        saved = self.cli("--out", "paper.cleaned.md")
        completed = self.result(saved, 0, "completed", changed=True, published=True, verified=True)
        copy = self.root / "paper.cleaned.md"
        self.assertEqual(completed["destination"], str(copy))
        self.assertEqual(completed["findings"], planned["findings"])
        self.assertEqual(completed["counts"]["initial_bom"], 1)
        self.assertEqual(completed["counts"]["line_ending"], 8)
        self.assertEqual(saved.stderr, "")
        self.assertEqual(copy.read_bytes(), expected)
        self.assertEqual(self.source.read_bytes(), original)

        rerun = self.cli(source=copy.name)
        self.result(rerun, 0, "planned", changed=False, published=False, verified=True)

    def test_preview_missing_parent_and_save_unchanged_copy(self):
        original = self.write("Develop¬ ment\n\n`ﬁ` and café, no final LF  ")
        preview = self.cli("--out", "new/paper.md", "--dry-run")
        planned = self.result(preview, 0, "planned", changed=False, published=False, verified=True)
        self.assertEqual(planned["destination"], str(self.root / "new/paper.md"))
        self.assertFalse((self.root / "new").exists())

        saved = self.cli("--out", "new/paper.md")
        completed = self.result(saved, 0, "completed", changed=False, published=True, verified=True)
        self.assertEqual(completed["counts"], planned["counts"])
        self.assertEqual(completed["findings"], planned["findings"])
        self.assertEqual(completed["counts"], {"suspicious_split": 1, "protected_ligature": 1})
        self.assertEqual((self.root / "new/paper.md").read_bytes(), original)
        self.assertEqual(self.source.read_bytes(), original)

    def test_strict_decoding(self):
        invalid = (
            (b"before\xffafter", "invalid UTF-8"),
            (codecs.BOM_UTF16_LE + b"a\0", "signature"),
            (codecs.BOM_UTF16_BE + b"\0a", "signature"),
            (codecs.BOM_UTF32_LE + b"a\0\0\0", "signature"),
            (codecs.BOM_UTF32_BE + b"\0\0\0a", "signature"),
            (b"A\0" * 8, "alternating NUL"),
            (b"prefix\0A" + b"\0B" * 8 + b"suffix", "alternating NUL"),
        )
        for data, reason in invalid:
            with self.subTest(data=data):
                self.write(data)
                run = self.cli("--out", "copy.md")
                self.result(run, 1, "failed", changed=None, published=False, verified=False)
                self.assertIn(reason, run.stderr)
                self.assertFalse((self.root / "copy.md").exists())
                self.assertEqual(self.source.read_bytes(), data)

        data = self.write(b"\x00" * 24 + "Literal �\0padding".encode("utf-8"))
        saved = self.cli("--out", "copy.md")
        report = self.result(saved, 0, "completed", changed=False, published=True, verified=True)
        self.assertEqual(report["counts"], {"nul": 25, "replacement_character": 1})
        self.assertEqual((self.root / "copy.md").read_bytes(), data)

    def test_period_four_decoding_and_padding_controls(self):
        for data in ("ABCDEFGH".encode("utf-32-le"), "ABCDEFGH".encode("utf-32-be"),
                     b"ab\0c" * 8, b"a\0\0b" * 8):
            original = self.write(data)
            for args in ((), ("--out", "copy.md")):
                with self.subTest(data=data, args=args):
                    run = self.cli(*args)
                    self.result(run, 1, "failed", changed=None, published=False, verified=False)
                    self.assertIn("period-4 NUL", run.stderr)
                    self.assertFalse((self.root / "copy.md").exists())
                    self.assertEqual(self.source.read_bytes(), original)

        for body, counts in (
            ("This content downloaded from\n" + "\0" * 32
             + "archive.example 2031-01-20T00:00 UTC" + "\0" * 32
             + "\nAll use subject to https://about.jstor.org/terms", {"padding": 1}),
            ("Ordinary prose with a\0NUL and another\0one.", {"nul": 2}),
            ("ABCDEF\0G", {"nul": 1}),
            ("A\0\0\0" * 7, {"nul": 21}),
        ):
            with self.subTest(counts=counts):
                self.write(body)
                changed = "padding" in counts
                preview = self.result(self.cli(), 0, "planned", changed=changed, published=False, verified=True)
                self.assertEqual(preview["counts"], counts)
                save = self.result(self.cli("--out", "copy.md"), 0, "completed", changed=changed,
                                   published=True, verified=True)
                self.assertEqual(save["counts"], counts)
                copy = self.root / "copy.md"
                self.assertEqual(copy.read_text(), body.replace("\0", "") if changed else body)
                copy.unlink()

    def test_period_four_mixed_masks_are_rejected(self):
        for encoding in ("utf-32-le", "utf-32-be"):
            original = self.write("Это мой дом и сад.".encode(encoding))
            copy = self.root / f"{encoding}.md"
            for args in ((), ("--out", copy.name)):
                with self.subTest(encoding=encoding, args=args):
                    run = self.cli(*args)
                    self.result(run, 1, "failed", changed=None, published=False, verified=False)
                    self.assertIn("period-4 NUL", run.stderr)
                    self.assertFalse(copy.exists())
                    self.assertEqual(self.source.read_bytes(), original)

    def test_double_bom_fails_in_both_modes(self):
        original = self.write("\ufeff\ufeff<!-- page: 7 -->\nWord")
        for args in ((), ("--out", "copy.md")):
            with self.subTest(args=args):
                run = self.cli(*args)
                self.result(run, 1, "failed", changed=None, published=False, verified=False)
                self.assertIn("fresh rerun changes initial_bom at line 1, page 7", run.stderr)
                self.assertFalse((self.root / "copy.md").exists())
                self.assertEqual(self.source.read_bytes(), original)

    def test_split_character_counts_are_exclusive(self):
        for marker in ("\u00ad", "\u00ac"):
            self.write(f"effi{marker} ciency and one\u200b invisible character.\n")
            text = self.cli(mode="text")
            self.assertEqual(text.returncode, 0, text.stderr)
            self.assertIn("suspicious_split=1", text.stdout)
            self.assertIn("zero_width=1", text.stdout)
            report = self.result(self.cli(), 0, "planned", changed=False, published=False, verified=True)
            self.assertEqual(report["counts"], {"suspicious_split": 1, "zero_width": 1})

    def test_verified_joins_line_only_for_repair(self):
        self.write("<!-- page: 4 -->\nNo split words.\n")
        for args in ((), ("--dry-run", "--out", "copy.md")):
            run = self.cli(*args, mode="text")
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertNotIn("Verified joins:", run.stdout)
        repaired = self.cli("--repair", mode="text")
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        self.assertIn("Verified joins: 0", repaired.stdout)
        report = self.result(self.cli("--repair"), 0, "planned", changed=False, published=False, verified=True)
        self.assertEqual(report["verified_joins"], 0)
        self.assertEqual(set(report), {
            "input", "destination", "status", "changed", "verified", "published", "counts",
            "coverage", "findings", "error", "verified_joins",
        })
        self.assertFalse((self.root / "copy.md").exists())

    def test_prose_encoding_nfc_and_ligatures(self):
        original = (
            "A cafÃ©.\n"
            "Latin cafe\u0301 and A\u030a\u0301.\n"
            "Greek α\u0301, Cyrillic И\u0306, Ａ\u0301, K\u0301, Å and Ｏ.\n"
            "Keep &eacute;, “curly quotes”, \u200b\u200d and a\u034f\u0301.\n"
            "Expand ﬁ ﬂ ﬀ ﬃ ﬄ alongside æ Æ œ Ĳ ﬅ ﬆ."
        )
        expected = original.replace("cafÃ©", "café").replace("cafe\u0301", "café")
        expected = expected.replace("A\u030a\u0301", "Ǻ").replace("ﬁ ﬂ ﬀ ﬃ ﬄ", "fi fl ff ffi ffl")
        self.write(original)
        preview = self.result(self.cli(), 0, "planned", changed=True, published=False, verified=True)
        self.assertFalse((self.root / "copy.md").exists())
        save = self.result(
            self.cli("--out", "copy.md"), 0, "completed", changed=True, published=True, verified=True,
        )
        self.assertEqual(
            {rule: save["counts"][rule] for rule in ("encoding", "nfc", "ligature", "zero_width")},
            {"encoding": 1, "nfc": 2, "ligature": 5, "zero_width": 3},
        )
        self.assertEqual(save["counts"], preview["counts"])
        self.assertEqual(save["findings"], preview["findings"])
        self.assertEqual((self.root / "copy.md").read_bytes(), expected.encode())
        self.assertEqual(self.source.read_bytes(), original.encode())
        self.result(self.cli(source="copy.md"), 0, "planned", changed=False, published=False, verified=True)

    def test_encoding_refusals_keep_whole_spans_and_preserve_safe_neighbors(self):
        original = (
            "cafÃ© `keep` dÃ©jÃ \n"
            "bad ï¿½ text\n"
            "test À€ end\n"
            "mixed cafÃ© Ａ\n"
            "xâ€‹y\n"
            "cafÃ©@note `keep` cafÃ©\n"
            "foo*â€™*bar\n"
            "Recovered curly quote: letâ€™s."
        )
        self.write(original)
        report = self.result(
            self.cli("--out", "copy.md"), 0, "completed", changed=True, published=True, verified=True,
        )
        expected = original.replace("cafÃ© `keep` dÃ©jÃ ", "café `keep` déjà")
        expected = expected.replace("@note `keep` cafÃ©", "@note `keep` café").replace("letâ€™s", "let’s")
        self.assertEqual((self.root / "copy.md").read_bytes(), expected.encode())
        self.assertEqual(
            [(item["line"], item["rule"]) for item in report["findings"] if item["rule"].startswith("encoding_")],
            [(2, "encoding_control"), (3, "encoding_inverse"), (4, "encoding_inconsistent"),
             (5, "encoding_control"), (6, "encoding_markup"), (7, "encoding_markup")],
        )

    def test_decoder_options_and_injected_explanations(self):
        with patch.object(postprocess, "fix_encoding_and_explain", wraps=fix_encoding_and_explain) as decoder:
            self.assertEqual(postprocess._encoding_proposal("cafÃ©"), ("café", ""))
        span, config = decoder.call_args.args
        self.assertEqual(span, "cafÃ©")
        for option in ("restore_byte_a0", "replace_lossy_sequences", "decode_inconsistent_utf8", "fix_c1_controls"):
            self.assertIs(getattr(config, option), False)

        utf8 = [("encode", "latin-1"), ("decode", "utf-8")]
        cases = (
            ("cÃ©", "é", utf8, "encoding_inverse"),
            ("Ã©", "é", [*utf8, ("apply", "unused")], "encoding_operation"),
            ("Ã©", "é", [*utf8, ("transcode", "unused")], "encoding_operation"),
            ("Ã©", "é", [*utf8, ("unknown", "unused")], "encoding_operation"),
            ("!]|", "]|!", [("encode", "cp037"), ("decode", "cp500")], "encoding_punctuation"),
        )
        for original, decoded, plan, reason in cases:
            with self.subTest(reason=reason, plan=plan):
                with patch.object(postprocess, "fix_encoding_and_explain", return_value=ExplainedText(decoded, plan)):
                    self.assertEqual(postprocess._encoding_proposal(original), (original, reason))

    def test_reversible_injected_control_and_markup_proposals_are_skipped(self):
        for text, span, proposed, reason in (
            ("xâ€‹y", "xâ€‹y", "x\u200by", "encoding_control"),
            ("cafÃ©@note", "cafÃ©", "café", "encoding_markup"),
        ):
            with self.subTest(reason=reason):
                original = self.write(text)
                run = self.cli("--out", "copy.md", fault=("encoding", span, proposed))
                report = self.result(run, 0, "completed", changed=False, published=True, verified=True)
                self.assertEqual(report["counts"], {reason: 1})
                copy = self.root / "copy.md"
                self.assertEqual(copy.read_bytes(), original)
                copy.unlink()

    def test_terminal_jstor_padding_at_page_and_document_end(self):
        notice = (
            "This content downloaded from \t\n"
            "\0\0\0    192.0.2.14 on Thu, 17 Dec 2026 14:30:02 UTC\0\0\0\n"
            "All use subject to https://about.jstor.org/terms  \t"
        )
        for original, line, page in (
            (notice, 2, None),
            ("<!-- page: 7 -->\n\n" + notice + "\n\n<!-- page: 10 -->\nOther prose", 4, 7),
        ):
            with self.subTest(page=page):
                self.write(original.replace("\n", "\r\n"))
                report = self.result(
                    self.cli("--out", "copy.md"), 0, "completed", changed=True, published=True, verified=True,
                )
                self.assertEqual(report["counts"]["padding"], 1)
                self.assertNotIn("nul", report["counts"])
                [finding] = [item for item in report["findings"] if item["rule"] == "padding"]
                self.assertEqual((finding["line"], finding.get("page"), finding["area"]), (line, page, "notice"))
                copy = self.root / "copy.md"
                self.assertEqual(copy.read_bytes(), original.replace("\0", "").encode())
                copy.unlink()

    def test_other_notice_padding_and_prose_nuls_remain(self):
        start = "This content downloaded from"
        end = "All use subject to https://about.jstor.org/terms"
        middle = "\0\0archive.example 2031-01-20T00:00 UTC\0\0"
        notice = f"{start}\n{middle}\n{end}"
        prefix = "pro\0se\n\n"
        variants = (
            (notice.replace(start, start + " elsewhere"), 4, "prose", 4),
            (notice.replace(end, end + "."), 4, "prose", 4),
            (notice.replace(middle, middle[:-1]), 4, "notice", 3),
            (notice.replace(middle, middle.rstrip("\0")), 4, "notice", 2),
            (notice.replace("2031-01-20T00:00", "sometime"), 4, "notice", 4),
            (notice.replace(" UTC", " GMT"), 4, "notice", 4),
            (notice + "\n\nMore prose", 4, "notice", 4),
            (notice + "\fMore prose", 4, "notice", 4),
            (notice + "\n\n<!-- page: 7 -->\nMore prose", 4, "notice", 4),
            ("\n".join("> " + line for line in notice.split("\n")), 4, "protected", 4),
            ("```md\n" + notice + "\n```", 5, "protected", 4),
            ("Open `code\n" + notice, 5, "protected", 4),
            ("| Ambiguous | table |\n\n" + notice, 6, "protected", 4),
        )
        for variant, line, area, count in variants:
            with self.subTest(line=line, area=area, count=count, variant=variant):
                original = self.write(prefix + variant)
                report = self.result(
                    self.cli("--out", "copy.md"), 0, "completed", changed=False, published=True, verified=True,
                )
                self.assertEqual(report["counts"], {"nul": count + 1})
                prefix_area = "protected" if variant.startswith("| Ambiguous") else "prose"
                self.assertEqual(
                    [(item["line"], item["area"], item["count"]) for item in report["findings"]],
                    [(1, prefix_area, 1), (line, area, count)],
                )
                copy = self.root / "copy.md"
                self.assertEqual(copy.read_bytes(), original)
                copy.unlink()

    def test_hand_counted_protection_without_page_markers(self):
        original = self.write(
            "Ordinary ﬁ prose.\r\n\r"
            "# Heading cafÃ© ﬁ\n\n"
            "- List cafÃ© ﬁ\nLazy cafe\u0301 ﬁ continuation\n\n"
            "> Quote cafe\u0301 ﬁ\n\n"
            "| Label | Value |\n| --- | ---: |\n| Cell cafÃ© ﬁ | 4.5 |\n\n"
            "[^note]: Footnote cafÃ© ﬁ\n\n"
            "```md\n<!-- page: 99 -->\nCode cafe\u0301 ﬁ\n```\n\n"
            "$$\nMath cafe\u0301 ﬁ\n$$\n\n"
            "<div>HTML cafÃ© ﬁ</div>\n\n"
            "See `code cafÃ© ﬁ` and $xcafe\u0301ﬁ$ and [label cafÃ© ﬁ](https://example.test/ﬁ) and "
            "https://example.test/cafÃ©ﬁ and <https://example.test/cafÃ©ﬁ> and <kbd>cafe\u0301ﬁ</kbd> and "
            "&filig; and [@ﬁ] here.\n\n"
            "Setext cafÃ© ﬁ\n===\n"
        )
        run = self.cli("--out", "copy.md")
        report = self.result(run, 0, "completed", changed=True, published=True, verified=True)
        self.assertEqual(report["coverage"], {
            "blocks_examined": 11, "eligible_spans": 10, "protected_blocks": 9, "protected_inline_spans": 8,
            "pages_examined": 0, "pages_protected": 0,
        })
        ligatures = {
            finding["line"]: finding["count"] for finding in report["findings"]
            if finding["rule"] == "protected_ligature"
        }
        self.assertEqual(ligatures, {
            3: 1, 5: 1, 6: 1, 8: 1, 12: 1, 14: 1, 18: 1, 22: 1, 25: 1, 27: 8, 29: 1,
        })
        for finding in report["findings"]:
            self.assertNotIn("page", finding)
        self.assertEqual(report["counts"]["protected_ligature"], 18)
        self.assertEqual(
            (self.root / "copy.md").read_bytes(),
            original.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            .replace("Ordinary ﬁ".encode(), b"Ordinary fi"),
        )

    def test_multiline_literal_spans_do_not_supply_page_numbers(self):
        self.write(
            "<!-- page: 2 -->\r\n\r\n"
            "<div>\r\n<!-- page: 91 -->\r\nHTML ﬁ\r\n</div>\r\n\r\n"
            "Before `ﬁ code\r\nnext ﬁ` after.\r\n\r\n"
            "<!-- page: 9 -->\r\nordinary ﬁ"
        )
        report = self.result(self.cli(), 0, "planned", changed=True, published=False, verified=True)
        self.assertEqual(report["coverage"]["pages_examined"], 2)
        self.assertEqual(report["coverage"]["protected_inline_spans"], 1)
        self.assertEqual(
            [(item["page"], item["line"]) for item in report["findings"] if item["rule"] == "protected_ligature"],
            [(2, 5), (2, 8), (2, 9)],
        )

    def test_uncertain_table_protects_its_entire_region(self):
        uncertain = "Before ﬁ\n\n| Header | Value |\n| --- | --- |\n| Broken ﬁ |\n\nAfter ﬁ\n"
        cases = (
            ("<!-- page: 5 -->\n" + uncertain + "<!-- page: 19 -->\nSafe ﬁ", {2, 6, 8}, 5, 1),
            (uncertain, {1, 5, 7}, None, 0),
            (uncertain + "\fSafe ﬁ", {1, 5, 7}, None, 1),
        )
        for original, protected, page, eligible in cases:
            with self.subTest(page=page, eligible=eligible):
                self.write(original)
                report = self.result(
                    self.cli("--out", "copy.md"), 0, "completed", changed=bool(eligible),
                    published=True, verified=True,
                )
                self.assertEqual(report["coverage"]["eligible_spans"], eligible)
                findings = [item for item in report["findings"] if item["rule"] == "protected_ligature"]
                self.assertEqual({finding["line"] for finding in findings}, protected)
                self.assertEqual({finding.get("page") for finding in findings}, {page})
                copy = self.root / "copy.md"
                self.assertEqual(copy.read_bytes(), original.replace("Safe ﬁ", "Safe fi").encode())
                copy.unlink()

    def test_audit_locations_counts_and_redaction_in_both_formats(self):
        sentinel = "PRIVATE-BODY-EXCERPT"
        address = "secret-address.example.invalid"
        timestamp = "2031-01-20T00:00 UTC"
        original = self.write(
            "\ufeff<!-- page: 7 -->\r\n"
            f"{sentinel} cafÃ©\r"
            "NFC cafe\u0301\r\n"
            "Ligature ﬁ\r\n"
            "\u200b\x01\ufeff� \0\0\0\0 govern-\r"
            "ment\r\n\r\n"
            "This content downloaded from\r\n"
            f"\0\0{address} {timestamp}\0\0\r\n"
            "All use subject to https://about.jstor.org/terms"
        )
        for mode in ("text", "json"):
            with self.subTest(mode=mode):
                run = self.cli("--out", "fresh/copy.md", "--dry-run", mode=mode)
                self.assertEqual(run.returncode, 0, run.stderr)
                for private in (sentinel, address, timestamp, "about.jstor.org", "govern-", "This content downloaded"):
                    self.assertNotIn(private, run.stdout + run.stderr)
                self.assertEqual(run.stderr, "")
                self.assertFalse((self.root / "fresh").exists())
                if mode == "text":
                    for rule in ("encoding", "nfc", "padding", "ligature"):
                        self.assertIn(f"{rule}=1", run.stdout)
                    for finding in (
                        "page 7, line 2 (prose, 1): Recovered reversible encoding damage.",
                        "page 7, line 3 (prose, 1): Normalized Latin letters and combining marks to NFC.",
                        "page 7, line 4 (prose, 1): Expanded a Latin ligature.",
                        "page 7, line 9 (notice, 1): Removed paired padding.",
                        "page 7, line 5 (prose, 4): NUL remains.",
                        "page 7, line 5 (prose, 1): Possible word split remains.",
                    ):
                        self.assertIn(finding, run.stdout)
                    continue

                report = self.result(run, 0, "planned", changed=True, published=False, verified=True)
                self.assertEqual(report["counts"], {
                    "initial_bom": 1, "line_ending": 9, "encoding": 1, "nfc": 1, "padding": 1,
                    "ligature": 1, "nul": 4, "internal_bom": 1,
                    "control": 1, "replacement_character": 1, "zero_width": 1, "suspicious_split": 1,
                })
                remaining = {
                    (item["rule"], item["line"], item["area"]): (item["count"], item["page"])
                    for item in report["findings"] if item["area"] != "transport"
                }
                self.assertEqual(remaining, {
                    ("encoding", 2, "prose"): (1, 7), ("nfc", 3, "prose"): (1, 7),
                    ("ligature", 4, "prose"): (1, 7), ("padding", 9, "notice"): (1, 7),
                    ("nul", 5, "prose"): (4, 7), ("internal_bom", 5, "prose"): (1, 7),
                    ("control", 5, "prose"): (1, 7), ("replacement_character", 5, "prose"): (1, 7),
                    ("zero_width", 5, "prose"): (1, 7), ("suspicious_split", 5, "prose"): (1, 7),
                })
                self.assertTrue(all(item["reason"] for item in report["findings"]))
        self.assertEqual(self.source.read_bytes(), original)

    def test_cli_states_and_usage_errors_in_both_formats(self):
        for mode in ("text", "json"):
            for original, args, status, changed, published in (
                ("safe\n", (), "planned", False, False),
                ("safe\r", ("--out", f"{mode}-changed.md"), "completed", True, True),
                ("safe\n", ("--out", f"{mode}-same.md"), "completed", False, True),
            ):
                with self.subTest(mode=mode, status=status, original=original):
                    self.write(original)
                    run = self.cli(*args, mode=mode)
                    if mode == "json":
                        self.result(run, 0, status, changed=changed, published=published, verified=True)
                    else:
                        self.assertEqual(run.returncode, 0, run.stderr)
                        self.assertIn(status, run.stdout)
                        self.assertIn(f"changed={str(changed).lower()}", run.stdout)
                        self.assertIn(f"published={str(published).lower()}", run.stdout)
                    self.assertEqual(run.stderr, "")

            (self.root / "directory.md").mkdir(exist_ok=True)
            for missing in ("missing.md", "directory.md"):
                with self.subTest(mode=mode, missing=missing):
                    run = self.cli(mode=mode, source=missing)
                    if mode == "json":
                        self.result(run, 1, "failed", changed=None, published=False, verified=False)
                    else:
                        self.assertEqual(run.returncode, 1)
                        self.assertIn("failed, changed=unknown, verified=false, published=false", run.stdout)
                    self.assertIn("Could not read", run.stderr)

            secret = "https://example.invalid/?private-token"
            for source, args in (
                (secret, ()), ("paper.md", ("--out", secret)), ("paper.md", (f"--unknown={secret}",)),
            ):
                with self.subTest(mode=mode, source=source, args=args):
                    run = self.cli(*args, mode=mode, source=source)
                    self.assertEqual(run.returncode, 2, run.stderr)
                    self.assertNotIn("private-token", run.stdout + run.stderr)
                    self.assertTrue(run.stderr)
                    if mode == "json":
                        envelope = json.loads(run.stdout)
                        self.assertEqual(envelope["results"], [])
                        self.assertTrue(envelope["error"])
                    else:
                        self.assertEqual(run.stdout, "")

    def test_preflight_refuses_existing_paths_and_aliases(self):
        original = self.write("safe\r")
        (self.root / "existing.md").write_bytes(b"existing")
        os.link(self.source, self.root / "hard-alias.md")
        for path in ("existing.md", "paper.md", "PAPER.md", "hard-alias.md", "new/../paper.md", "new/.."):
            with self.subTest(path=path):
                run = self.cli("--out", path)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertEqual(json.loads(run.stdout)["results"], [])
        self.assertEqual((self.root / "existing.md").read_bytes(), b"existing")
        self.assertEqual((self.root / "hard-alias.md").read_bytes(), original)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertFalse((self.root / "new").exists())

    def test_preflight_refuses_dangling_destinations_and_parents(self):
        self.write("safe\r")
        link = self.root / "dangling"
        try:
            link.symlink_to(self.root / "missing", target_is_directory=True)
        except (NotImplementedError, OSError) as error:
            self.skipTest(f"Cannot create a symlink here: {error}")
        for path in ("dangling", "dangling/copy.md"):
            with self.subTest(path=path):
                run = self.cli("--out", path, "--dry-run")
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertEqual(json.loads(run.stdout)["results"], [])
                self.assertTrue(link.is_symlink())
                self.assertFalse((self.root / "missing").exists())

    def test_publication_refuses_late_collision_and_leaves_no_partial(self):
        original = self.write("safe\r")
        for fault, expected, reason in (
            ("race", ["copy.md", "paper.md"], "competing writer"),
            ("publish", ["paper.md"], "Publication failed"),
        ):
            with self.subTest(fault=fault):
                run = self.cli("--out", "copy.md", fault=(fault, "", ""))
                self.result(run, 1, "failed", changed=True, published=False, verified=True)
                self.assertIn(reason, run.stderr)
                self.assertEqual(sorted(path.name for path in self.root.iterdir()), expected)
                self.assertEqual(self.source.read_bytes(), original)
                if fault == "race":
                    copy = self.root / "copy.md"
                    self.assertEqual(copy.read_bytes(), b"winner")
                    copy.unlink()

    def test_publication_reports_cancellation_and_os_error_category(self):
        body = "private-body-sentinel"
        address = "archive.example"
        original = self.write(
            f"{body}\n\nThis content downloaded from\n\0\0{address} 2031-01-20T00:00 UTC\0\0\n"
            "All use subject to https://about.jstor.org/terms"
        )
        copy = self.root / "copy.md"
        for mode in ("text", "json"):
            for fault, expected in (
                (KeyboardInterrupt(), "Cancelled."),
                (PermissionError(body), "PermissionError"),
                (OSError(errno.ENOSPC, body), "ENOSPC"),
            ):
                with self.subTest(mode=mode, fault=type(fault).__name__), patch.object(
                    outputs, "_publish_staged", side_effect=fault,
                ):
                    run = self.run_locally("--out", str(copy), mode=mode)
                    self.assertEqual(run.returncode, 1, run.stderr)
                    streams = run.stdout + run.stderr
                    self.assertIn(expected, streams)
                    for private in (body, address, "2031-01-20", "about.jstor.org", "This content downloaded"):
                        self.assertNotIn(private, streams)
                    if isinstance(fault, KeyboardInterrupt):
                        self.assertNotIn("Publication failed", streams)
                        if mode == "json":
                            self.assertEqual(json.loads(run.stdout), {"results": [], "error": "Cancelled."})
                    else:
                        self.assertIn("Publication failed", run.stderr)
                        if mode == "json":
                            self.result(run, 1, "failed", changed=True, published=False, verified=True)
                    self.assertFalse(copy.exists())
                    self.assertEqual(self.source.read_bytes(), original)

    def test_numeric_expression_verification_reports_first_original_location(self):
        for second in ("", "Other pages pp. 56â€“78\n"):
            original = self.write("<!-- page: 7 -->\nIntro.\npp. 12â€“34\n" + second)
            for args in ((), ("--out", "copy.md")):
                with self.subTest(args=args, second=bool(second)):
                    run = self.cli(*args)
                    self.result(run, 1, "failed", changed=None, published=False, verified=False)
                    self.assertIn("encoding: ordered numeric expressions changed at line 3, page 7", run.stderr)
                    self.assertNotIn("line 4", run.stderr)
                    self.assertFalse((self.root / "copy.md").exists())
                    self.assertEqual(self.source.read_bytes(), original)

        self.write("<!-- page: 7 -->\nA number â€œ12â€\x9d.\n")
        report = self.result(self.cli(), 0, "planned", changed=True, published=False, verified=True)
        self.assertEqual(report["counts"], {"encoding": 1})

    def test_markup_verification_reports_rule_and_original_location(self):
        original = self.write("<!-- page: 7 -->\nIntro.\nfóo*bar*baz\n")
        with patch.object(postprocess, "_latin_nfc_changes", side_effect=lambda span: [
            (span.index("fóo"), span.index("fóo") + 3, "fóo "),
        ] if "fóo" in span else []):
            self.assert_fault_rejected(original, "nfc: markup interpretation changed at line 3, page 7")

    def test_verification_checks_withhold_candidate_in_preview_and_save(self):
        original = self.write(
            "\ufeff<!-- page: 7 -->\n"
            "Values −4.5%, 1,200, 1990–1999, 1e−8, $42, 12% and 34%.  \n\n"
            "| Label | Value |\n| --- | --- |\n| cell | 10 |\n"
        )
        cases = (
            ("replay", "Values", "Changed", "edit replay"),
            ("overlap", "", "", "overlapping edits"),
            ("edit", "cell", "changed cell", "protected bytes"),
            ("edit", "page: 7", "page: 8", "page markers"),
            ("edit", ".  \n", ". \n", "hard breaks"),
            ("edit", "−4.5%", "+4.5%", "numeric expressions"),
            ("edit", "1,200", "1200", "numeric expressions"),
            ("edit", "4.5", "45", "numeric expressions"),
            ("edit", "1990–1999", "1990−1999", "numeric expressions"),
            ("edit", "1e−8", "1e+8", "numeric expressions"),
            ("edit", "$42", "€42", "numeric expressions"),
            ("edit", "12%", "12", "numeric expressions"),
            ("edit", "12% and 34%", "34% and 12%", "numeric expressions"),
            ("edit", "Values", "Changed", "N1 transport"),
            ("edit", "Values", "Values", "N1 transport at line 2"),
            ("rerun", "Values", "Changed", "fresh rerun"),
        )
        for args in ((), ("--out", "copy.md")):
            for fault, before, after, reason in cases:
                with self.subTest(args=args, fault=fault, before=before, after=after):
                    run = self.cli(*args, fault=(fault, before, after))
                    self.result(run, 1, "failed", changed=None, published=False, verified=False)
                    self.assertIn(reason, run.stderr)
                    self.assertFalse((self.root / "copy.md").exists())
                    self.assertEqual(self.source.read_bytes(), original)

        preview = self.cli()
        self.result(preview, 0, "planned", changed=True, published=False, verified=True)
        save = self.cli("--out", "copy.md")
        self.result(save, 0, "completed", changed=True, published=True, verified=True)
        self.assertEqual((self.root / "copy.md").read_bytes(), original.removeprefix(codecs.BOM_UTF8))

    def test_pass_composition_and_fresh_rerun_verification(self):
        original = self.write("<!-- page: 4 -->\naÌ€\n")
        run = self.cli("--out", "copy.md")
        report = self.result(run, 0, "completed", changed=True, published=True, verified=True)
        self.assertEqual(report["counts"], {"encoding": 1, "nfc": 1})
        self.assertEqual(
            [(item["rule"], item["page"], item["line"]) for item in report["findings"]],
            [("encoding", 4, 2), ("nfc", 4, 2)],
        )
        copy = self.root / "copy.md"
        self.assertEqual(copy.read_bytes(), "<!-- page: 4 -->\nà\n".encode())
        self.assertEqual(self.source.read_bytes(), original)
        copy.unlink()

        original = self.write("<!-- page: 4 -->\ncafÃ© ﬁ\n")
        for args in ((), ("--out", "copy.md")):
            run = self.cli(*args)
            self.result(run, 1, "failed", changed=None, published=False, verified=False)
            self.assertIn("fresh rerun changes encoding at line 2", run.stderr)
            self.assertFalse(copy.exists())
            self.assertEqual(self.source.read_bytes(), original)

    def test_later_pass_protection_numbers_and_overlap_block_publication(self):
        original = self.write("<!-- page: 4 -->\naÌ€\nValues −4.5% and `literal`.\n")
        for fault, before, after, reason in (
            ("prose_edit", "literal", "changed", "protected bytes"),
            ("prose_edit", "−4.5%", "+4.5%", "numeric expressions"),
            ("prose_overlap", "", "", "overlapping edits (nfc) at line 2, page 4"),
        ):
            with self.subTest(reason=reason):
                run = self.cli("--out", "copy.md", fault=(fault, before, after))
                self.result(run, 1, "failed", changed=None, published=False, verified=False)
                self.assertIn(reason, run.stderr)
                self.assertFalse((self.root / "copy.md").exists())
                self.assertEqual(self.source.read_bytes(), original)

    def run_locally(self, *args, mode="json"):
        """Invoke the CLI in-process for instrumented normalization failures."""
        stdout, stderr = StringIO(), StringIO()
        flags = ["--json", "--non-interactive"] if mode == "json" else []
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = run_command([
                "clean", *flags, str(self.source), *args,
            ])
        return subprocess.CompletedProcess([], code, stdout.getvalue(), stderr.getvalue())

    def assert_fault_rejected(self, original, reason):
        for args in ((), ("--out", str(self.root / "copy.md"))):
            run = self.run_locally(*args)
            self.result(run, 1, "failed", changed=None, published=False, verified=False)
            self.assertIn(reason, run.stderr)
            self.assertFalse((self.root / "copy.md").exists())
            self.assertEqual(self.source.read_bytes(), original)

    def test_nfc_and_ligature_edits_require_rule_specific_replacements(self):
        original = self.write("Latin cafe\u0301, A\u030a\u0301 and Ａ\u0301. Expand ﬁ alongside æ.\n")
        copy = self.root / "copy.md"
        control = self.run_locally("--out", str(copy))
        self.result(control, 0, "completed", changed=True, published=True, verified=True)
        self.assertEqual(copy.read_bytes(), "Latin café, Ǻ and Ａ\u0301. Expand fi alongside æ.\n".encode())
        copy.unlink()

        for rule, generator, before, after in (
            ("nfc", "_latin_nfc_changes", "Ａ\u0301", "Á"),
            ("nfc", "_latin_nfc_changes", "e\u0301", "e"),
            ("nfc", "_latin_nfc_changes", "A\u030a", "Å"),
            ("ligature", "_ligature_changes", "ﬁ", "fl"),
            ("ligature", "_ligature_changes", "æ", "ae"),
        ):
            with self.subTest(rule=rule, before=before), patch.object(
                postprocess, generator,
                side_effect=lambda span: [(span.index(before), span.index(before) + len(before), after)]
                if before in span else [],
            ):
                self.assert_fault_rejected(original, f"invalid {rule} replacement")

    def test_padding_edits_require_paired_runs_and_terminal_notice(self):
        payload = "archive.example 2031-01-20T00:00 UTC"
        middle = f"\0\0{payload}\0\0"
        notice = f"This content downloaded from\n{middle}\nAll use subject to https://about.jstor.org/terms"
        original = self.write(notice)
        copy = self.root / "copy.md"
        control = self.run_locally("--out", str(copy))
        report = self.result(control, 0, "completed", changed=True, published=True, verified=True)
        self.assertEqual(report["counts"], {"padding": 1})
        self.assertEqual(copy.read_bytes(), notice.replace(middle, payload).encode())
        self.assertEqual(self.source.read_bytes(), original)
        copy.unlink()

        unequal = middle[:-1]
        for original, before, reason in (
            (notice.replace(middle, unequal), unequal, "protected bytes"),
            (middle, middle, "exceeds verified padding"),
            (notice + "\n\nMore prose", middle, "protected bytes"),
            (notice.replace("UTC", "GMT"), middle.replace("UTC", "GMT"), "protected bytes"),
        ):
            with self.subTest(original=original):
                self.check_padding_fault(original, before, before.strip("\0"), reason)

    def check_padding_fault(self, original, before, after, reason, page=None):
        data = self.write(original)
        start = original.index(before)
        edit = postprocess.Edit("padding", start, before, after, original[:start].count("\n") + 1, page)

        def wrong_padding(lines):
            return [edit] if any(line.start == start and line.text == before for line in lines) else []

        with patch.object(postprocess, "_padding_edits", side_effect=wrong_padding):
            self.assert_fault_rejected(data, reason)

    def test_padding_pass_preserves_markers_hard_breaks_and_notice_payload(self):
        original = (
            "<!-- page: 7 -->\n\nHard break.  \n\n"
            "This content downloaded from\n"
            "\0\0archive.example 2031-01-20T00:00 UTC\0\0\n"
            "All use subject to https://about.jstor.org/terms"
        )
        for before, after, reason in (
            ("<!-- page: 7 -->", "<!-- page: 8 -->", "page markers"),
            ("Hard break.  ", "Hard break. ", "hard breaks"),
            ("\0\0archive.example 2031-01-20T00:00 UTC\0\0",
             "changed.example 2031-01-20T00:00 UTC", "protected bytes"),
        ):
            with self.subTest(reason=reason):
                self.check_padding_fault(original, before, after, reason, page=7)

    def test_clean_reads_physical_markers_from_installed_extract(self):
        pdf_path = self.root / "paper.pdf"
        with pymupdf.open() as document:
            document.new_page().insert_text((72, 72), "First page of the research paper.")
            document.new_page().insert_text((72, 72), "Second page contains an effi¬ ciency split for audit.")
            document.save(pdf_path)

        name = "pdfextractor.exe" if os.name == "nt" else "pdfextractor"
        extract = subprocess.run(
            [str(Path(sysconfig.get_path("scripts")) / name), "extract", "--json", "--non-interactive", pdf_path.name],
            cwd=self.root, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=20,
            env={**os.environ, "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8"},
        )
        self.assertEqual(extract.returncode, 0, extract.stderr)
        [produced] = json.loads(extract.stdout)["results"]
        self.assertEqual(produced["total_pages"], 2)
        self.assertEqual(self.root / produced["destination"], self.source)
        original = self.source.read_bytes()
        report = self.result(self.cli(), 0, "planned", changed=False, published=False, verified=True)
        self.assertEqual(report["coverage"]["pages_examined"], 2)
        [finding] = [item for item in report["findings"] if item["rule"] == "suspicious_split"]
        self.assertEqual(finding["page"], 2)
        preview = self.cli(mode="text")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("pages_examined=2", preview.stdout)
        self.assertIn(f"page 2, line {finding['line']} (prose, 1): Possible word split remains.", preview.stdout)
        self.assertEqual(self.source.read_bytes(), original)
