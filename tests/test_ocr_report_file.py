"""Exercise optional OCR reports through the installed CLI."""

import json
import os
import unittest

from test_ocr import MODEL, OCRCliFixture, completion


class OCRReportFileTests(OCRCliFixture, unittest.TestCase):
    def test_home_relative_ocr_paths_match_preview_and_require_approval(self):
        home = self.root / "home é"
        home.mkdir()
        source = self.pdf("SYNTHETIC SOURCE", name="home é/study")
        prompt = home / "brief é.txt"
        prompt.write_text("Read this synthetic page only.", encoding="utf-8")
        destination = home / "saved papers" / "study.md"
        report_file = home / "result é.json"
        args = (
            "--prompt-file", "~/brief é.txt", "--output-dir", "~/saved papers",
            "--save-report", "~/result é.json", "~/study.pdf",
        )
        profile = {"HOME": str(home), "USERPROFILE": str(home)}

        preview = self.ocr("--dry-run", *args, **profile)
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        planned = json.loads(preview.stdout)
        self.assertEqual(planned["prompt_file"], str(prompt))
        self.assertEqual(planned["report_destination"], str(report_file.resolve()))
        self.assertEqual(planned["results"][0]["input"], str(source))
        self.assertEqual(planned["results"][0]["destination"], str(destination))
        self.assertFalse(destination.exists())
        self.assertFalse(report_file.exists())
        self.assertEqual(self.uploads(), [])

        denied = self.ocr(*args, **profile)
        self.assertEqual(denied.returncode, 2, denied.stdout + denied.stderr)
        self.assertFalse(self.requests.exists())
        self.assertFalse(destination.exists())
        self.assertFalse(report_file.exists())

        accepted = self.ocr("--yes", *args, **profile)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        completed = json.loads(accepted.stdout)
        self.assertNotIn("prompt_file", completed)
        self.assertIn(f"OCR prompt file: {prompt}", accepted.stderr)
        self.assertEqual(completed["results"][0]["destination"], str(destination))
        self.assertEqual(json.loads(report_file.read_text(encoding="utf-8")), completed)
        self.assertIn("<!-- page: 1 -->", destination.read_text(encoding="utf-8"))
        [upload] = self.uploads()
        self.assertIn("Read this synthetic page only.", json.dumps(upload))
        self.assertFalse((self.root / "~").exists())

    def test_report_matches_cli_json_for_each_execution_outcome(self):
        success = {"status": 200, "body": completion()}
        failure = {"status": 200, "body": completion("Discarded text", finish_reason="length")}
        for name, expected, code, responses in (
            ("complete", "completed", 0, [success, success]),
            ("partial", "partial", 1, [success, failure]),
            ("failed", "failed", 1, [failure, failure]),
            ("cancelled", "partial", 1, [success, {**success, "interrupt": True}]),
        ):
            with self.subTest(name=name):
                source = self.pdf("FIRST PAGE", "SECOND PAGE", name=name)
                destination = self.root / "reports" / f"{name}.json"
                run = self.ocr("--yes", "--save-report", destination, source, responses=responses)

                self.assertEqual(run.returncode, code, run.stdout + run.stderr)
                report = json.loads(run.stdout)
                self.assertEqual(json.loads(destination.read_text()), report)
                self.assertEqual(report["report_destination"], str(destination.resolve()))
                [result] = report["results"]
                self.assertEqual(result["status"], expected)
                self.assertNotIn("report_error", report)
                self.assertIn(str(destination.resolve()), run.stderr)
                self.assertEqual(len(self.uploads()), 2)
                self.assertNotIn("Discarded text", destination.read_text())
                if name == "cancelled":
                    self.assertIn("cancelled", result["error"].lower())
                self.assertEqual(sorted(destination.parent.glob(f"{name}*")), [destination])

    def test_invalid_destinations_are_rejected_before_requests_or_writes(self):
        source = self.pdf("SYNTHETIC SOURCE")
        source_bytes = source.read_bytes()
        existing = self.root / "existing.json"
        existing.write_bytes(b"keep this report")
        directory = self.root / "directory.json"
        directory.mkdir()
        dangling = self.root / "dangling.json"
        dangling.symlink_to(self.root / "missing.json")
        report_alias = self.root / "ALIAS-CAFE\u0301.json"
        report_target = self.root / "alias-café.json"
        planned_raw_partial = self.root / "study.md.raw.partial"
        planned_raw_partial.symlink_to(report_target)
        for destination, message in (
            ("report.md", ".json"), ("report.txt", ".json"), ("report.JSON", ".json"),
            (source, ".json"), (existing, "exists"), (directory, "exists"),
            (dangling, "exists"), (existing / "nested.json", "directory"),
            (dangling / "nested.json", "directory"),
            (self.root / "missing" / ".." / existing.name, "exists"),
            (report_target, "collides"), (report_alias, "collides"),
        ):
            for overwrite in ((), ("--overwrite",)):
                with self.subTest(destination=destination, overwrite=overwrite):
                    run = self.ocr("--yes", "--keep-raw", *overwrite, "--save-report", destination, source)

                    self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
                    self.assertIn(message, json.loads(run.stdout)["error"])
                    self.assertFalse(self.requests.exists())
                    self.assertEqual(source.read_bytes(), source_bytes)
                    self.assertEqual(existing.read_bytes(), b"keep this report")
                    self.assertTrue(dangling.is_symlink())
                    self.assertTrue(planned_raw_partial.is_symlink())
                    self.assertFalse(source.with_suffix(".md").exists())
                    self.assertFalse(report_target.exists())

    def test_report_cannot_block_a_planned_output_directory_or_alias_an_input(self):
        source = self.pdf("SYNTHETIC SOURCE")
        output_directory = self.root / "future-outputs.json"
        run = self.ocr("--yes", "--output-dir", output_directory, "--save-report", output_directory, source)
        self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
        self.assertIn("collides", json.loads(run.stdout)["error"])
        self.assertFalse(output_directory.exists())
        self.assertFalse(self.requests.exists())

        renamed_source = self.root / "SYNTHÉTIC.json"
        source.rename(renamed_source)
        source_bytes = renamed_source.read_bytes()
        alias = self.root / "synthe\u0301tic.json"
        run = self.ocr("--yes", "--overwrite", "--save-report", alias, renamed_source)
        self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
        expected = "exists" if alias.exists() else "collides"
        self.assertIn(expected, json.loads(run.stdout)["error"])
        self.assertEqual(renamed_source.read_bytes(), source_bytes)
        self.assertFalse(self.requests.exists())

    def test_cli_rejects_report_destinations_inside_notebook_upload_cache(self):
        source = self.pdf("SYNTHETIC SOURCE")
        scratch = self.root / "scratch"
        scratch.mkdir()
        for cache, env in (
            (self.root / "upload-cache", {"GRADIO_TEMP_DIR": str(self.root / "upload-cache")}),
            (scratch / "gradio", {"GRADIO_TEMP_DIR": "", "TMPDIR": str(scratch)}),
        ):
            with self.subTest(cache=cache):
                alias = cache.with_name(cache.name.upper()) / "new" / "report.json"
                run = self.ocr("--yes", "--overwrite", "--save-report", alias, source, **env)

                self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
                self.assertIn("outside the upload cache", json.loads(run.stdout)["error"])
                self.assertFalse(self.requests.exists())
                self.assertFalse(alias.parent.exists())
                self.assertFalse(source.with_suffix(".md").exists())

    def test_unwritable_report_ancestor_is_rejected_before_provider_requests(self):
        source = self.pdf("SYNTHETIC SOURCE")
        parent = self.root / "read-only"
        parent.mkdir()
        parent.chmod(0o555)
        self.addCleanup(parent.chmod, 0o755)
        if os.access(parent, os.W_OK):
            self.skipTest("test requires permission checks on read-only directories")
        destination = parent / "new" / "report.json"

        run = self.ocr("--yes", "--save-report", destination, source)

        self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
        self.assertIn("OCR report parent", json.loads(run.stdout)["error"])
        self.assertFalse(self.requests.exists())
        self.assertFalse(destination.parent.exists())
        self.assertFalse(source.with_suffix(".md").exists())

    def test_report_is_omitted_on_preview_decline_or_without_option(self):
        source = self.pdf("SYNTHETIC SOURCE")
        destination = self.root / "reports" / "inspection.json"
        preview = self.ocr("--dry-run", "--save-report", destination, source)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(json.loads(preview.stdout)["report_destination"], str(destination.resolve()))
        self.assertFalse(destination.parent.exists())
        self.assertFalse(self.uploads())

        declined = self.run_cli(
            "ocr", "--model", MODEL, "--save-report", destination, source,
            approval="n\n", TEST_STDOUT_TTY="1",
        )
        self.assertEqual(declined.returncode, 2, declined.stderr)
        before_approval = declined.stderr.split("Approve this OpenRouter upload?")[0]
        self.assertIn(str(destination.resolve()), before_approval)
        self.assertFalse(destination.parent.exists())
        self.assertFalse(source.with_suffix(".md").exists())
        self.assertFalse(self.uploads())

        omitted = self.ocr("--yes", source)
        self.assertEqual(omitted.returncode, 0, omitted.stderr)
        self.assertNotIn("report_destination", json.loads(omitted.stdout))
        self.assertFalse(destination.parent.exists())
        self.assertEqual(list(self.root.glob("*.json")), [])

    def test_all_skipped_saves_the_report_without_a_key_or_approval(self):
        source = self.pdf("SYNTHETIC SOURCE")
        transcription = source.with_suffix(".md")
        transcription.write_bytes(b"keep this transcription")
        destination = self.root / "skipped.json"
        run = self.ocr("--non-interactive", "--save-report", destination, source, OPENROUTER_API_KEY="")

        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        report = json.loads(run.stdout)
        [result] = report["results"]
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(report["batch"]["document_counts"]["skipped"], 1)
        self.assertEqual(json.loads(destination.read_text()), report)
        self.assertEqual(list(self.root.glob("*.json")), [destination])
        self.assertEqual(transcription.read_bytes(), b"keep this transcription")
        self.assertFalse(self.requests.exists())

    def test_late_competing_report_is_kept_even_with_overwrite(self):
        source = self.pdf("SYNTHETIC SOURCE")
        for overwrite in ((), ("--overwrite",)):
            with self.subTest(overwrite=overwrite):
                destination = self.root / "competing.json"
                run = self.ocr(
                    "--yes", *overwrite, "--save-report", destination, source,
                    TEST_COMPETING_OUTPUT=str(destination),
                )

                self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
                report = json.loads(run.stdout)
                self.assertIn("Could not save OCR report", report["report_error"])
                self.assertIn(report["report_error"], run.stderr)
                self.assertEqual(report["results"][0]["status"], "completed")
                self.assertEqual(destination.read_bytes(), b"Competing publication")
                self.assertIn("Study sample", source.with_suffix(".md").read_text())
                self.assertEqual(len(self.uploads()), 1)
                destination.unlink()
                source.with_suffix(".md").unlink()

    def test_human_report_failure_warns_and_keeps_transcription(self):
        source = self.pdf("SYNTHETIC SOURCE")
        destination = self.root / "competing.json"
        run = self.run_cli(
            "ocr", "--yes", "--model", MODEL, "--save-report", destination, source,
            TEST_COMPETING_OUTPUT=str(destination),
        )

        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertIn(f"Could not save OCR report to {destination.resolve()}", run.stdout)
        self.assertIn("1 completed", run.stdout)
        self.assertEqual(destination.read_bytes(), b"Competing publication")
        self.assertIn("Study sample", source.with_suffix(".md").read_text())
        self.assertEqual(len(self.uploads()), 1)

    def test_late_write_failure_preserves_complete_and_partial_outputs(self):
        first = self.pdf("FIRST DOCUMENT", name="first")
        second = self.pdf("FIRST PAGE", "SECOND PAGE", name="second")
        destination = self.root / "reports" / "unwritable.json"
        success = {"status": 200, "body": completion("Accepted synthetic text")}
        failure = {"status": 200, "body": completion("Discarded text", finish_reason="length")}
        run = self.ocr(
            "--yes", "--keep-raw", "--save-report", destination, first, second,
            responses=[success, success, failure], TEST_UNWRITABLE_OUTPUT=str(destination.parent),
        )

        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        report = json.loads(run.stdout)
        self.assertIn("fixture output volume full", report["report_error"])
        self.assertIn("writable local folder", report["report_error"])
        self.assertIn(report["report_error"], run.stderr)
        completed, partial = report["results"]
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["failed_ranges"], [[2, 2]])
        expected = "<!-- page: 1 -->\n\nAccepted synthetic text"
        for path in (first.with_suffix(".md"), second.with_suffix(".md.partial")):
            self.assertEqual(path.read_bytes(), (expected + "\n").encode())
        for path in (first.with_suffix(".md.raw"), second.with_suffix(".md.raw.partial")):
            self.assertEqual(path.read_bytes(), expected.encode())
        self.assertEqual(len(self.uploads()), 3)
        self.assertEqual(list(destination.parent.iterdir()), [])

    def test_cleanup_error_after_report_publication_keeps_stdout_and_file_in_agreement(self):
        source = self.pdf("SYNTHETIC SOURCE")
        reports = self.root / "reports"
        reports.mkdir()
        alias = self.root / "reports-alias"
        alias.symlink_to(reports, target_is_directory=True)
        destination = alias / "saved.json"
        run = self.ocr(
            "--yes", "--save-report", destination, source,
            TEST_UNREMOVABLE_REPORT_STAGING=str(destination.parent),
        )

        report = json.loads(run.stdout)
        self.assertEqual(json.loads(destination.read_text()), report)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertNotIn("report_error", report)
        self.assertEqual(report["report_destination"], str(destination.resolve()))
        self.assertIn("Study sample", source.with_suffix(".md").read_text())
        self.assertEqual(len(self.uploads()), 1)
        retained_staging = [path for path in reports.iterdir() if path.is_dir()]
        self.assertEqual(len(retained_staging), 1, "fixture should prevent removal of the staging directory")

    def test_interrupt_immediately_after_report_link_keeps_publication_successful(self):
        source = self.pdf("SYNTHETIC SOURCE")
        destination = self.root / "report.json"
        run = self.ocr(
            "--yes", "--save-report", destination, source,
            TEST_INTERRUPT_PUBLICATION=str(destination), TEST_INTERRUPT_PUBLICATION_PHASE="after-link",
        )

        report = json.loads(run.stdout)
        self.assertEqual(json.loads(destination.read_text()), report)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(report["results"][0]["status"], "completed")
        self.assertIn("Study sample", source.with_suffix(".md").read_text())
        self.assertEqual(len(self.uploads()), 1)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_interrupt_before_report_link_preserves_transcription_and_any_competing_file(self):
        for phase in ("before-link", "competing-file"):
            with self.subTest(phase=phase):
                source = self.pdf("SYNTHETIC SOURCE", name=phase)
                destination = self.root / f"{phase}.json"
                run = self.ocr(
                    "--yes", "--save-report", destination, source,
                    TEST_INTERRUPT_PUBLICATION=str(destination), TEST_INTERRUPT_PUBLICATION_PHASE=phase,
                )

                self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
                report = json.loads(run.stdout)
                self.assertIn("was cancelled", report.pop("report_error"))
                self.assertEqual(report["results"][0]["status"], "completed")
                self.assertIn("Study sample", source.with_suffix(".md").read_text())
                self.assertEqual(len(self.uploads()), 1)
                self.assertEqual(list(self.root.glob("*.tmp")), [])
                if phase == "competing-file":
                    self.assertEqual(destination.read_text(), json.dumps(report) + "\n")
                else:
                    self.assertFalse(destination.exists())
