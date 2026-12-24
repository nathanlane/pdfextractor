import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sysconfig
import tempfile
import unittest

import pymupdf


CLI = Path(sysconfig.get_path("scripts")) / (
    "pdfextractor.exe" if os.name == "nt" else "pdfextractor"
)
MODEL = "author/pdf-reader"
KEY = "dummy-upload-token"
TRANSCRIPTION = "Study sample — 101 participants. [1]"
OCR_CLOCK_FIXTURE = """
import os
import json
from pathlib import Path
import time

clock = 0

def advance_clock(seconds):
    global clock
    clock += int(seconds * 1_000_000_000)

if delays := json.loads(os.environ.get("TEST_CLOCK_DELAYS", "null")):
    import pymupdf

    time.monotonic_ns = lambda: clock
    open_pdf = pymupdf.open

    def open_after_preparation(*args, **kwargs):
        if args and isinstance(args[0], Path):
            advance_clock(delays.get("preparation", 0))
        return open_pdf(*args, **kwargs)

    def delay_publication(publish):
        def publish_with_delay(source, target, **kwargs):
            result = publish(source, target, **kwargs)
            if Path(target).suffix in {".md", ".range", ".partial"}:
                advance_clock(delays.get("publication", 0))
            return result
        return publish_with_delay

    pymupdf.open = open_after_preparation
    os.link = delay_publication(os.link)
    os.replace = delay_publication(os.replace)
"""


def completion(content=TRANSCRIPTION, *, finish_reason="stop", refusal=None):
    return {
        "id": "ocr-fixture",
        "object": "chat.completion",
        "created": 0,
        "model": MODEL,
        "choices": [{
            "index": 0,
            "finish_reason": finish_reason,
            "message": {"role": "assistant", "content": content, "refusal": refusal},
        }],
    }


class OCRCliFixture:
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.requests = self.root / "requests.jsonl"
        (self.root / "sitecustomize.py").write_text(
            OCR_CLOCK_FIXTURE + """
import io
import json
import os
from pathlib import Path
import signal
import socket
import time
import urllib.request
from urllib.error import HTTPError

import httpx2

if os.environ.get("TEST_PNG_ENCODING_FAILURE"):
    import pymupdf

    encode = pymupdf.Pixmap.tobytes

    def reject_large_test_raster(self, *args, **kwargs):
        if self.width > self.height:
            raise RuntimeError("Fixture encoder failure")
        return encode(self, *args, **kwargs)

    pymupdf.Pixmap.tobytes = reject_large_test_raster

if os.environ.get("TEST_TERMINAL"):
    import sys
    sys.stdin.isatty = lambda: True
    sys.stderr.isatty = lambda: True
    sys.stdout.isatty = lambda: bool(os.environ.get("TEST_STDOUT_TTY"))

if interrupt_page := os.environ.get("TEST_INTERRUPT_BEFORE_PAGE"):
    import sys

    write = sys.stderr.write

    def interrupt_before_page(text):
        if f" page {interrupt_page}/" in text:
            signal.raise_signal(signal.SIGINT)
        return write(text)

    sys.stderr.write = interrupt_before_page

if progress_error_page := os.environ.get("TEST_PROGRESS_ERROR_BEFORE_PAGE"):
    import sys

    write = sys.stderr.write

    def fail_progress(text):
        if f" page {progress_error_page}/" in text:
            sys.stderr.write = write
            raise OSError("private raw progress error")
        return write(text)

    sys.stderr.write = fail_progress

def record(entry):
    with Path(os.environ["TEST_REQUESTS"]).open("a") as stream:
        stream.write(json.dumps(entry) + "\\n")

if os.environ.get("TEST_LINK_UNSUPPORTED"):
    import errno

    def unsupported_link(*args, **kwargs):
        raise OSError(errno.ENOTSUP, "fixture hard links unsupported")

    os.link = unsupported_link

if destination := os.environ.get("TEST_INTERRUPT_PUBLICATION"):
    link = os.link
    interrupted_path = Path(destination).resolve()

    def interrupt_publication(source, target, **kwargs):
        if Path(target).resolve() == interrupted_path:
            os.link = link
            phase = os.environ.get("TEST_INTERRUPT_PUBLICATION_PHASE")
            if phase == "after-link":
                link(source, target, **kwargs)
            elif phase == "competing-file":
                with Path(target).open("xb") as competitor:
                    competitor.write(Path(source).read_bytes())
            signal.raise_signal(signal.SIGINT)
        return link(source, target, **kwargs)

    os.link = interrupt_publication

if output := os.environ.get("TEST_UNWRITABLE_OUTPUT"):
    import errno
    import tempfile

    make_directory = tempfile.mkdtemp

    def reject_staging(suffix=None, prefix=None, dir=None):
        if dir is not None and Path(dir).resolve() == Path(output).resolve():
            raise OSError(errno.ENOSPC, "fixture output volume full", output)
        return make_directory(suffix=suffix, prefix=prefix, dir=dir)

    tempfile.mkdtemp = reject_staging

if report_directory := os.environ.get("TEST_UNREMOVABLE_REPORT_STAGING"):
    import errno
    import shutil

    remove = shutil.rmtree
    blocked_directory = Path(report_directory).resolve()

    def reject_report_staging_cleanup(path, *args, **kwargs):
        if Path(path).parent.resolve() == blocked_directory:
            raise PermissionError(errno.EACCES, "fixture staging cleanup denied", path)
        return remove(path, *args, **kwargs)

    shutil.rmtree = reject_report_staging_cleanup

def catalogue(request, **kwargs):
    expected = os.environ.get(
        "TEST_CATALOGUE_URL", "https://openrouter.ai/api/v1/models?output_modalities=all",
    )
    assert request.full_url == expected, request.full_url
    record({"method": "GET", "url": request.full_url})
    if os.environ.get("TEST_INTERRUPT_CATALOGUE"):
        signal.raise_signal(signal.SIGINT)
    if os.environ.get("TEST_CATALOGUE_ERROR"):
        assert request.get_header("Authorization") == f"Bearer {os.environ['OPENROUTER_API_KEY']}"
        raise RuntimeError("Fixture catalogue failure")
    body = os.environ["TEST_CATALOGUE"].encode()
    if status := int(os.environ.get("TEST_CATALOGUE_STATUS", "0")):
        raise HTTPError(request.full_url, status, "fixture", {}, io.BytesIO(body))
    return io.BytesIO(body)

def completion(request):
    record({
        "method": request.method,
        "url": str(request.url),
        "authorization": request.headers.get("authorization"),
        "body": json.loads(request.content),
    })
    if destination := os.environ.get("TEST_COMPETING_OUTPUT"):
        Path(destination).write_text("Competing publication")
    attempts = sum(
        json.loads(line)["method"] == "POST"
        for line in Path(os.environ["TEST_REQUESTS"]).read_text().splitlines()
    )
    responses = json.loads(os.environ["TEST_RESPONSES"])
    response = responses[attempts - 1]
    if release := response.get("wait_for_file"):
        deadline = time.monotonic() + 15
        while not Path(release).exists():
            if time.monotonic() > deadline:
                raise AssertionError("Notebook did not release the simulated provider response.")
            time.sleep(0.02)
    advance_clock(response.get("seconds", 0))
    if response.get("interrupt"):
        signal.raise_signal(signal.SIGINT)
    if response.get("timeout"):
        raise httpx2.ReadTimeout("private timeout details", request=request)
    if response.get("connection_failure"):
        raise httpx2.ConnectError("private connection details", request=request)
    if response.get("proxy_failure"):
        raise httpx2.ProxyError("private proxy negotiation details", request=request)
    headers = {"retry-after-ms": "1", **response.get("headers", {})}
    if reflection := response.get("reflect_attachment"):
        attachment = json.loads(request.content)["messages"][0]["content"][1]
        if attachment["type"] == "file":
            payload = attachment["file"]["file_data"]
        else:
            payload = attachment["image_url"]["url"]
        if reflection == "identifier":
            encoded = payload.split(",", 1)[1]
            headers["x-request-id"] = "req_" + encoded[:16]
        else:
            headers["x-request-id"] = payload[:72]
    if raw := response.get("raw"):
        return httpx2.Response(response["status"], content=raw,
                               headers={"content-type": "application/json", **headers})
    return httpx2.Response(response["status"], json=response["body"], headers=headers)

client_init = httpx2.Client.__init__

def mock_client(self, *args, **kwargs):
    kwargs["transport"] = httpx2.MockTransport(completion)
    kwargs["trust_env"] = False
    client_init(self, *args, **kwargs)

def guard_network(connect):
    def checked(sock, address):
        if os.environ.get("TEST_ALLOW_LOOPBACK") and (
            sock.family == socket.AF_UNIX
            or address[0] in {"127.0.0.1", "::1", "localhost"}
        ):
            return connect(sock, address)
        raise AssertionError("Unexpected network connection")
    return checked

socket.socket.connect = guard_network(socket.socket.connect)
socket.socket.connect_ex = guard_network(socket.socket.connect_ex)
urllib.request.urlopen = catalogue
httpx2.Client.__init__ = mock_client
""",
            encoding="utf-8",
        )

    def pdf(self, *pages, name="study"):
        path = self.root / f"{name}.pdf"
        with pymupdf.open() as document:
            for content in pages:
                page = document.new_page(width=360, height=360)
                if isinstance(content, str):
                    page.insert_text((36, 72), content)
                elif content is not None:
                    page.insert_image(pymupdf.Rect(36, 36, 72, 72), stream=content)
            document.save(path)
        return path

    def cli_environment(self, *, responses=None, modalities=("file", "text"), **overrides):
        return {
            "PATH": os.defpath,
            "HOME": str(self.root / "home"),
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "NO_COLOR": "1",
            "PYTHONPATH": str(self.root),
            "OPENROUTER_API_KEY": KEY,
            "TEST_REQUESTS": str(self.requests),
            "TEST_RESPONSES": json.dumps(responses if responses is not None else [
                {"status": 200, "body": completion()},
            ]),
            "TEST_CATALOGUE": json.dumps({"data": [{
                "id": MODEL,
                "name": "PDF Reader",
                "architecture": {
                    "input_modalities": modalities,
                    "output_modalities": ["text"],
                },
            }]}),
            **overrides,
        }

    def run_cli(self, *args, approval=None, **options):
        self.requests.unlink(missing_ok=True)
        return subprocess.run(
            [CLI, *args],
            cwd=self.root,
            env={"TEST_TERMINAL": "1" if approval is not None else "", **self.cli_environment(**options)},
            stdin=subprocess.DEVNULL if approval is None else None,
            input=approval,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def ocr(self, *args, **kwargs):
        return self.run_cli("ocr", "--json", "--model", MODEL, *args, **kwargs)

    def uploads(self):
        if not self.requests.exists():
            return []
        return [
            entry for entry in map(json.loads, self.requests.read_text().splitlines())
            if entry["method"] == "POST"
        ]


class OpenRouterCliTests(OCRCliFixture, unittest.TestCase):
    def test_reports_accepted_unicode_words_and_characters_before_formatting(self):
        pdf = self.pdf("SYNTHETIC SAMPLE")
        responses = [{"status": 200, "body": completion("Head\n猫 — | 42 |\nEnd")}]
        for index, flags in enumerate(((), ("--no-clean", "--no-page-markers", "--keep-raw"))):
            with self.subTest(flags=flags):
                args = ("ocr", "--yes", "--model", MODEL, *flags, pdf)
                run = self.run_cli(
                    *args, "--json", "--output-dir", f"json-{index}", responses=responses,
                )
                self.assertEqual(run.returncode, 0, run.stderr)
                report = json.loads(run.stdout)
                for scope in (report["results"][0], report["batch"]):
                    self.assertEqual(scope["character_count"], 13)
                    self.assertEqual(scope["word_count"], 4)

                text = self.run_cli(*args, "--output-dir", f"text-{index}", responses=responses)
                self.assertEqual(text.returncode, 0, text.stderr)
                self.assertEqual(text.stdout.count("Transcribed words: 4. Transcribed characters: 13."), 2)
                for output in (self.root / f"text-{index}").iterdir():
                    self.assertNotIn("Transcribed words:", output.read_text())

    def test_cleaned_transcription_counts_text_before_mojibake_repair(self):
        pdf = self.pdf("SYNTHETIC SAMPLE")
        source = "cafÃ© â€”"
        responses = [{"status": 200, "body": completion(source)}]
        for folder, flags, published in (("repaired", (), "café —"), ("raw", ("--no-clean",), source)):
            with self.subTest(flags=flags):
                run = self.ocr("--yes", "--output-dir", self.root / folder, *flags, pdf, responses=responses)
                self.assertEqual(run.returncode, 0, run.stderr)
                report = json.loads(run.stdout)
                result, = report["results"]
                for scope in (result, report["batch"]):
                    self.assertEqual((scope["word_count"], scope["character_count"]), (2, 8))
                text = Path(result["saved_destination"]).read_text()
                self.assertEqual(text.removeprefix("<!-- page: 1 -->\n\n").strip(), published)

    def test_times_each_document_including_publication_and_uses_weighted_batch_rate(self):
        one = self.pdf("FIRST")
        three = self.pdf("TEXT", None, "REJECTED", name="three")
        responses = [
            {"status": 200, "body": completion("One"), "seconds": 4},
            {"status": 200, "body": completion("猫 | 42"), "seconds": 2},
            {"status": 200, "body": completion(""), "seconds": 2},
            {"status": 200, "body": completion("Rejected words", finish_reason="length"), "seconds": 2},
        ]
        for index, (delays, expected) in enumerate((
            ({"preparation": 0, "publication": 0}, ((4, 4), (6, 2), (10, 2.5))),
            ({"preparation": 10, "publication": 1}, ((5, 5), (7, 7 / 3), (12, 3))),
        )):
            with self.subTest(delays=delays):
                args = ("ocr", "--yes", "--model", MODEL, one, three)
                settings = dict(responses=responses, TEST_CLOCK_DELAYS=json.dumps(delays))
                run = self.run_cli(*args, "--json", "--output-dir", f"json-{index}", **settings)
                self.assertEqual(run.returncode, 1, run.stderr)
                report = json.loads(run.stdout)
                first, mixed = report["results"]
                self.assertEqual(mixed["page_counts"], {
                    "transcribed": 1, "verified_blank": 1, "failed": 1, "unattempted": 0,
                })

                text = self.run_cli(*args, "--output-dir", f"text-{index}", **settings)
                self.assertEqual(text.returncode, 1, text.stderr)
                for scope, (elapsed, rate), (words, characters) in zip(
                    (first, mixed, report["batch"]), expected, ((1, 3), (2, 4), (3, 7)), strict=True,
                ):
                    self.assertEqual(scope["elapsed_seconds"], elapsed)
                    self.assertAlmostEqual(scope["seconds_per_attempted_page"], rate)
                    self.assertEqual((scope["word_count"], scope["character_count"]), (words, characters))
                    self.assertIn(f"Transcribed words: {words}. Transcribed characters: {characters}.", text.stdout)
                    self.assertIn(
                        f"{elapsed:.2f} seconds elapsed, {rate:.2f} seconds per attempted page.", text.stdout,
                    )

    def test_reconciles_accepted_rejected_and_unattempted_pages(self):
        pdf = self.pdf("ONE", None, "THREE", "FOUR")
        billable = completion("Rejected transcription", finish_reason="length")
        billable["usage"] = {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4, "cost": 0.01}
        responses = [{"status": 200, "body": reply} for reply in (completion(), completion(""), billable)]
        run = self.ocr(
            "--yes", pdf, TEST_INTERRUPT_BEFORE_PAGE="4", responses=responses,
        )

        self.assertEqual(run.returncode, 1, run.stderr)
        report = json.loads(run.stdout)
        result, = report["results"]
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["page_counts"], {
            "transcribed": 1, "verified_blank": 1, "failed": 1, "unattempted": 1,
        })
        self.assertEqual(result["failed_ranges"], [[3, 4]])
        self.assertEqual([failure["page"] for failure in result["failures"]], [3])
        self.assertEqual(result["unattempted_ranges"], [
            {"start": 4, "end": 4, "reason": "OCR cancelled by user."},
        ])
        self.assertEqual(len(self.uploads()), 3)
        self.assertEqual(report["batch"]["page_count"], 4)
        self.assertEqual(report["batch"]["page_counts"], result["page_counts"])

        output = self.root / "human"
        human = self.run_cli(
            "ocr", "--model", MODEL, "--yes", "--output-dir", output, pdf,
            TEST_INTERRUPT_BEFORE_PAGE="4", responses=responses,
        )
        self.assertEqual(human.returncode, 1, human.stderr)
        preview, _progress = human.stderr.split("Transcribing", 1)
        self.assertIn(f"openrouter model {MODEL}, PDF engine native", preview)
        self.assertIn(f"planned {output / 'study.md'}", preview)
        self.assertEqual(human.stdout.count(f"OpenRouter model {MODEL}"), 1)
        self.assertIn("1 transcribed, 1 verified blank, 1 failed, 1 unattempted.", human.stdout)
        self.assertIn("Missing pages 3-4.", human.stdout)
        self.assertIn(
            "Page 3 (incomplete response): OpenRouter did not finish transcription normally.", human.stdout,
        )
        self.assertIn("Unattempted pages 4: OCR cancelled by user.", human.stdout)
        self.assertEqual(human.stdout.count("OCR cancelled by user."), 1)
        self.assertEqual(len(self.uploads()), 3)

    def test_marked_ocr_retains_e1736a0_result_fields_and_bytes(self):
        pdf = self.pdf("Other page", "Selected page")
        reply = completion("RÃ©sumÃ©  \r\nTable cell: 12")
        run = self.ocr(
            "--yes", "--pages", "2", "--keep-raw", pdf, responses=[{"status": 200, "body": reply}],
        )

        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual((report["provider"], report["model"], report["parser"]["id"]), ("openrouter", MODEL, "native"))
        result, = report["results"]
        destination = self.root / "study.pages-2-2.md.range"
        raw = destination.with_suffix(".range.raw")
        baseline = {
            "input": str(pdf), "destination": str(destination), "raw_destination": str(raw),
            "page_start": 2, "page_end": 2, "page_count": 1, "total_pages": 2,
            "replacing": False, "raw_replacing": False, "failed_ranges": [],
            "status": "completed", "character_count": 20,
        }
        self.assertEqual({key: result[key] for key in baseline}, baseline)
        self.assertEqual(destination.read_bytes(), "<!-- page: 2 -->\n\nRésumé  \nTable cell: 12\n".encode())
        self.assertEqual(raw.read_bytes(), "<!-- page: 2 -->\n\nRÃ©sumÃ©  \r\nTable cell: 12".encode())
        self.assertIn("Transcribing", run.stderr)

    def test_reports_stopped_queued_selection_by_physical_range(self):
        first = self.pdf(*["Selected only" for _ in range(7)])
        queued = self.pdf(*["Never sent" for _ in range(7)], name="queued")
        responses = [{"status": 200, "body": completion(), "interrupt": True, "seconds": 4}]
        clock = json.dumps({"preparation": 10})
        run = self.ocr(
            "--yes", "--pages", "5-7", first, queued,
            responses=responses, TEST_CLOCK_DELAYS=clock,
        )

        self.assertEqual(run.returncode, 1, run.stderr)
        attempted, stopped = json.loads(run.stdout)["results"]
        failure, = attempted["failures"]
        self.assertEqual(
            (failure["page"], failure["category"], failure["description"]),
            (5, "cancellation", "OCR cancelled by user."),
        )
        self.assertEqual(stopped["failed_ranges"], [[5, 7]])
        self.assertEqual(stopped["failures"], [])
        self.assertEqual(stopped["unattempted_ranges"], [
            {"start": 5, "end": 7, "reason": "OCR cancelled by user."},
        ])
        self.assertEqual(stopped["page_counts"], {
            "transcribed": 0, "verified_blank": 0, "failed": 0, "unattempted": 3,
        })
        self.assertEqual(attempted["seconds_per_attempted_page"], 4)
        self.assertEqual(stopped["elapsed_seconds"], 0)
        self.assertIsNone(stopped["seconds_per_attempted_page"])
        self.assertEqual(len(self.uploads()), 1)
        text = self.run_cli(
            "ocr", "--yes", "--model", MODEL, "--pages", "5-7", first, queued,
            responses=responses, TEST_CLOCK_DELAYS=clock,
        )
        self.assertEqual(text.returncode, 1, text.stderr)
        self.assertEqual(text.stdout.count("0.00 seconds elapsed, seconds per attempted page unavailable."), 1)

    def test_batch_known_subtotal_excludes_skipped_and_unreadable_pdfs(self):
        first = self.pdf("FIRST", "SECOND")
        skipped = self.pdf("SKIPPED", name="skipped")
        skipped.with_suffix(".md").write_text("Existing completed text")
        unreadable = self.root / "unreadable.pdf"
        unreadable.write_text("not a PDF")
        responses = [{"status": 200, "body": completion()}] * 2
        run = self.ocr("--yes", first, skipped, unreadable, responses=responses)

        self.assertEqual(run.returncode, 1, run.stderr)
        report = json.loads(run.stdout)
        expected_batch = {
            "document_counts": {"completed": 1, "partial": 0, "failed": 1, "skipped": 1},
            "page_count": 2,
            "page_counts": {"transcribed": 2, "verified_blank": 0, "failed": 0, "unattempted": 0},
            "page_counts_complete": False,
        }
        self.assertEqual({key: report["batch"][key] for key in expected_batch}, expected_batch)
        completed, retained, invalid = report["results"]
        self.assertEqual(completed["saved_destination"], str(first.with_suffix(".md")))
        self.assertNotIn("saved_destination", retained)
        self.assertIsNone(retained["page_counts"])
        self.assertIsNone(invalid["page_counts"])
        self.assertEqual(len(self.uploads()), 2)

        first.with_suffix(".md").unlink()
        text = self.run_cli("ocr", "--yes", "--model", MODEL, first, skipped, unreadable, responses=responses)
        self.assertEqual(text.returncode, 1, text.stderr)
        self.assertIn("Known selected pages (subtotal): 2.", text.stdout)
        self.assertIn("Batch documents: 1 completed, 0 partial, 1 failed, 1 skipped.", text.stdout)
        self.assertIn("Page counts unavailable.", text.stdout)

    def test_damaged_page_tree_keeps_the_report_of_paid_pages(self):
        first = self.pdf("FIRST", name="first")
        later = self.pdf("LATER", name="later")
        damaged = self.root / "damaged.pdf"
        paid = {**completion(), "usage": {"cost": 0.25}}
        # The second file claims two pages but holds one, which is transcribed.
        for key, value, status, uploads in (("Kids", "[null]", "failed", 2), ("Count", "2", "partial", 3)):
            with self.subTest(key=key):
                with pymupdf.open(first) as document:
                    root = int(document.xref_get_key(document.pdf_catalog(), "Pages")[1].split()[0])
                    document.xref_set_key(root, key, value)
                    document.save(damaged)
                saved_report = self.root / f"{key}.json"

                run = self.ocr(
                    "--yes", "--overwrite", "--save-report", saved_report, first, damaged, later,
                    responses=[
                        {"status": 200, "body": {**paid, "id": f"gen-{number}"}}
                        for number in range(uploads)
                    ],
                )

                self.assertEqual(run.returncode, 1, run.stderr)
                report = json.loads(run.stdout)
                self.assertEqual(
                    [result["status"] for result in report["results"]], ["completed", status, "completed"],
                )
                costs = [page["usage"]["cost"] for result in report["results"] for page in result["page_usage"]]
                self.assertEqual(costs, ["0.25"] * uploads)
                self.assertEqual(json.loads(saved_report.read_text(encoding="utf-8")), report)
                self.assertEqual(len(self.uploads()), uploads)

    def test_fresh_profile_uses_hydrogen_with_the_native_parser(self):
        pdf = self.pdf("FRESH PROFILE")
        catalogue = json.dumps({"data": [{
            "id": "google/gemini-4-hydrogen",
            "name": "Gemini 4 Hydrogen",
            "architecture": {
                "input_modalities": ["file", "text"], "output_modalities": ["text"],
            },
        }]})
        preview = self.run_cli(
            "ocr", "--dry-run", "--non-interactive", pdf, TEST_CATALOGUE=catalogue,
        )
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("openrouter model google/gemini-4-hydrogen", preview.stdout)
        self.assertIn("PDF engine native", preview.stdout)
        self.assertIn("Model selection: compatible.", preview.stdout)
        self.assertEqual(self.uploads(), [])
        self.assertFalse(pdf.with_suffix(".md").exists())

        run = self.run_cli(
            "ocr", "--yes", "--non-interactive", "--json", pdf, TEST_CATALOGUE=catalogue,
        )

        self.assertEqual(run.returncode, 0, run.stderr)
        route = json.loads(run.stdout)
        self.assertEqual(route["provider"], "openrouter")
        self.assertEqual(route["model"], "google/gemini-4-hydrogen")
        self.assertEqual(route["parser"]["id"], "native")
        self.assertEqual(route["selection_status"], "compatible")
        self.assertIn("openrouter model google/gemini-4-hydrogen", run.stderr)
        self.assertIn("PDF engine native", run.stderr)
        request, = self.uploads()
        self.assertEqual(request["url"], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(request["body"]["model"], "google/gemini-4-hydrogen")
        self.assertEqual(request["body"]["plugins"], [
            {"id": "file-parser", "pdf": {"engine": "native"}},
        ])

    def test_inspection_and_key_setup_leave_the_pdf_local(self):
        pdf = self.pdf("LOCAL ONLY")
        installed = self.root / "installed"
        source = Path(__file__).resolve().parents[1] / "src" / "pdfextractor"
        shutil.copytree(source, installed / "pdfextractor")
        pythonpath = os.pathsep.join(map(str, (self.root, installed)))
        config = self.root / "config" / "pdfextractor"
        config.mkdir(parents=True)
        (config / ".env").write_text("OPENROUTER_API_KEY=dummy-user-key\n")
        env = {"OPENROUTER_API_KEY": "", "PYTHONPATH": pythonpath}
        status = self.run_cli("providers", "--non-interactive", "--json", **env)
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(
            {result["id"]: result["key_present"] for result in json.loads(status.stdout)["results"]},
            {"openrouter": True, "deepinfra": False},
        )
        self.assertFalse(self.requests.exists())
        self.assertFalse(pdf.with_suffix(".md").exists())

        inspected = self.run_cli("inspect", "--non-interactive", "--json", pdf, **env)
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        self.assertFalse(self.requests.exists())
        self.assertEqual(list(self.root.glob("study.*")), [pdf])

    def test_colliding_destinations_are_rejected_before_any_upload_or_write(self):
        first = self.pdf("FIRST DOCUMENT")
        nested = self.root / "nested"
        nested.mkdir()
        second = self.pdf("SECOND DOCUMENT", name="nested/study")
        output = self.root / "results"

        run = self.run_cli(
            "ocr", "--json", "--yes", "--non-interactive", "--output-dir", output, first, second,
        )

        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn("collides", json.loads(run.stdout)["error"])
        self.assertFalse(self.requests.exists())
        self.assertFalse(output.exists())
        self.assertEqual(list(self.root.glob("study.*")), [first])
        self.assertEqual(list(nested.iterdir()), [second])

    def test_authorized_request_uploads_only_selected_page_and_publishes(self):
        pdf = self.pdf("PRIVATE PAGE ONE", "AUTHORIZED PAGE TWO", "PRIVATE PAGE THREE")
        run = self.ocr("--yes", "--non-interactive", "--pages", "2", "--format", "txt", pdf)

        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        result, = report["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual((result["page_start"], result["page_end"]), (2, 2))
        self.assertEqual(result["page_count"], 1)
        destination = self.root / "study.pages-2-2.txt.range"
        self.assertEqual(Path(result["destination"]), destination)
        self.assertEqual(destination.read_text().rstrip("\n"), f"<!-- page: 2 -->\n\n{TRANSCRIPTION}")

        request, = self.uploads()
        self.assertEqual(request["url"], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(request["authorization"], f"Bearer {KEY}")
        body = request["body"]
        self.assertEqual(body["model"], MODEL)
        self.assertEqual(body["plugins"], [{"id": "file-parser", "pdf": {"engine": "native"}}])
        self.assertEqual(body["provider"], {"allow_fallbacks": False})
        self.assertEqual((body["temperature"], body["max_tokens"]), (0, 65_536))
        prompt, attachment = body["messages"][0]["content"]
        for item in ("wording", "numbers", "citations", "footnotes", "headings", "tables"):
            self.assertIn(item, prompt["text"])
        self.assertIn("plain text", prompt["text"])
        self.assertEqual(attachment["type"], "file")
        self.assertEqual(attachment["file"]["filename"], "page.pdf")
        header, payload = attachment["file"]["file_data"].split(",", 1)
        self.assertEqual(header, "data:application/pdf;base64")
        with pymupdf.open(stream=base64.b64decode(payload), filetype="pdf") as sent:
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0].get_text().strip(), "AUTHORIZED PAGE TWO")
        self.assertNotIn(KEY, run.stdout + run.stderr)


    def test_outbound_pdf_discards_unused_images_shared_with_other_pages(self):
        pdf = self.root / "scan.pdf"
        with pymupdf.open() as document:
            for color in (b"\xff\x00\x00", b"\x00\x00\xff"):
                page = document.new_page(width=360, height=360)
                raster = pymupdf.Pixmap(pymupdf.csRGB, 2, 2, color * 4, False)
                page.insert_image(pymupdf.Rect(36, 36, 72, 72), pixmap=raster)
            first_image, = document[0].get_images()
            selected_image, = document[1].get_images()
            _, resources = document.xref_get_key(document[1].xref, "Resources")
            document.xref_set_key(int(resources.split()[0]), "XObject", (
                f"<< /{selected_image[7]} {selected_image[0]} 0 R /Other {first_image[0]} 0 R >>"
            ))
            document.xref_set_key(document[0].xref, "Resources", resources)
            # Use a distinct name for the first page so both still render correctly.
            stream, = document[0].get_contents()
            document.update_stream(stream, document.xref_stream(stream).replace(
                f"/{first_image[7]} Do".encode(), b"/Other Do",
            ))
            document[1].insert_text((42, 100), "Authorized text")
            document.save(pdf)

        run = self.ocr("--yes", "--pages", "2", pdf)
        self.assertEqual(run.returncode, 0, run.stderr)
        request, = self.uploads()
        attachment = request["body"]["messages"][0]["content"][1]["file"]["file_data"]
        with pymupdf.open(stream=base64.b64decode(attachment.split(",", 1)[1]), filetype="pdf") as sent:
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0].get_text().strip(), "Authorized text")
            image_xref, = (
                xref for xref in range(1, sent.xref_length())
                if sent.xref_get_key(xref, "Subtype") == ("name", "/Image")
            )
            self.assertEqual(pymupdf.Pixmap(sent, image_xref).pixel(0, 0), (0, 0, 255))

    def test_preview_and_skip_do_not_upload_or_write(self):
        pdf = self.pdf("PREVIEW FEES")
        destination = self.root / "study.md"
        destination.write_text("already here")
        preview = self.ocr(
            "--dry-run", "--overwrite", "--non-interactive", "--pdf-engine", "mistral-ocr", pdf,
        )

        self.assertEqual(preview.returncode, 0, preview.stderr)
        report = json.loads(preview.stdout)
        self.assertEqual(report["provider"], "openrouter")
        self.assertEqual(report["model"], MODEL)
        self.assertEqual(report["parser"]["id"], "mistral-ocr")
        self.assertIn("$2 per 1,000 pages", report["parser"]["fee"])
        result, = report["results"]
        self.assertEqual(result["input"], str(pdf))
        self.assertEqual(result["destination"], str(destination))
        self.assertEqual((result["page_start"], result["page_end"]), (1, 1))
        self.assertEqual(result["status"], "planned")
        self.assertTrue(result["replacing"])
        self.assertEqual(destination.read_text(), "already here")
        self.assertEqual(self.uploads(), [])

        skipped = self.ocr("--non-interactive", pdf, OPENROUTER_API_KEY="")
        self.assertEqual(skipped.returncode, 0, skipped.stderr)
        skipped_report = json.loads(skipped.stdout)
        self.assertEqual(skipped_report["results"][0]["status"], "skipped")
        self.assertEqual(skipped_report["batch"]["document_counts"]["skipped"], 1)
        self.assertEqual(skipped_report["batch"]["page_count"], 0)
        self.assertTrue(skipped_report["batch"]["page_counts_complete"])
        skipped_result = skipped_report["results"][0]
        self.assertNotIn("character_count", skipped_result)
        self.assertNotIn("word_count", skipped_result)
        self.assertNotIn("elapsed_seconds", skipped_result)
        self.assertIsNone(skipped_result["seconds_per_attempted_page"])
        batch = skipped_report["batch"]
        self.assertEqual((batch["elapsed_seconds"], batch["word_count"], batch["character_count"]), (0, 0, 0))
        self.assertIsNone(batch["seconds_per_attempted_page"])
        text = self.run_cli("ocr", "--non-interactive", pdf)
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertEqual(skipped_result["usage"]["submitted_pages"], 0)
        self.assertEqual(batch["usage"]["submitted_pages"], 0)
        self.assertEqual(text.stdout.count("Submitted pages: 0."), 2)
        self.assertEqual(text.stdout.count("Reported charge: unavailable (0/0 pages)."), 2)
        self.assertEqual(text.stdout.count("0.00 seconds elapsed, seconds per attempted page unavailable."), 1)
        self.assertEqual(destination.read_text(), "already here")
        self.assertFalse(self.requests.exists())

        output_dir = self.root / "future"
        preview = self.ocr("--dry-run", "--output-dir", output_dir, pdf)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertFalse(output_dir.exists())
        self.assertEqual(self.uploads(), [])

    def test_ocr_uses_shared_cleanup_and_raw_output(self):
        pdf = self.pdf("LOCAL EXTRACTOR TEXT")
        responses = [{"status": 200, "body": completion("RÃ©sumÃ©  \r\nTable cell: 12")}]
        run = self.ocr("--yes", "--keep-raw", "--no-page-markers", pdf, responses=responses)

        self.assertEqual(run.returncode, 0, run.stderr)
        result, = json.loads(run.stdout)["results"]
        destination = self.root / "study.md"
        raw = self.root / "study.md.raw"
        self.assertEqual(result["raw_destination"], str(raw))
        self.assertEqual(raw.read_bytes(), "RÃ©sumÃ©  \r\nTable cell: 12".encode())
        self.assertEqual(destination.read_bytes(), "Résumé  \nTable cell: 12\n".encode())
        self.assertEqual(list(self.root.glob("*.md")), [destination])

        unclean = self.ocr(
            "--yes", "--overwrite", "--no-clean", "--no-page-markers", pdf, responses=responses,
        )
        self.assertEqual(unclean.returncode, 0, unclean.stderr)
        self.assertEqual(destination.read_bytes(), raw.read_bytes())

    def test_one_approval_covers_selected_pages_in_each_document(self):
        first = self.pdf("PRIVATE FIRST", "FIRST TWO", "FIRST THREE", name="first")
        second = self.pdf("PRIVATE SECOND", "SECOND TWO", "SECOND THREE", name="second")
        texts = ["FIRST TWO", "FIRST THREE", "SECOND TWO", "SECOND THREE"]
        responses = [{"status": 200, "body": completion(text)} for text in texts]

        run = self.run_cli(
            "ocr", "--model", MODEL, "--pages", "2-3", first, second,
            approval="y\n", responses=responses, TEST_STDOUT_TTY="1",
        )

        self.assertEqual(run.returncode, 0, run.stderr)
        preview, progress = run.stderr.split("Approve this OpenRouter upload?")
        for name in ("first", "second"):
            self.assertIn(f"{name}.pages-2-3.md.range", preview)
            self.assertIn(f"{name}.pdf page 2", progress)
            self.assertIn(f"{name}.pdf page 3", progress)
        self.assertEqual(run.stderr.count("Approve this OpenRouter upload?"), 1)
        for source, (second_page, third_page) in zip((first, second), (texts[:2], texts[2:]), strict=True):
            destination = source.with_suffix(".pages-2-3.md.range")
            self.assertIn(f"completed {destination}", run.stdout)
            self.assertEqual(
                destination.read_text(),
                f"<!-- page: 2 -->\n\n{second_page}\n\n<!-- page: 3 -->\n\n{third_page}\n",
            )
        uploaded_text = []
        for request in self.uploads():
            part = request["body"]["messages"][0]["content"][1]
            data = base64.b64decode(part["file"]["file_data"].split(",", 1)[1])
            with pymupdf.open(stream=data, filetype="pdf") as document:
                self.assertEqual(len(document), 1)
                uploaded_text.append(document[0].get_text().strip())
        self.assertEqual(uploaded_text, texts)

    def test_page_failures_keep_only_successes_and_other_files_continue(self):
        mixed = self.pdf("ONE", "TWO", "THREE", "FOUR", "FIVE", name="mixed")
        failed = self.pdf("FAIL ONE", "FAIL TWO", name="failed")
        unreadable = self.root / "unreadable.pdf"
        unreadable.write_text("not a PDF")
        later = self.pdf("LATER", name="later")
        prior = self.root / "mixed.md"
        prior.write_bytes(b"prior full transcription")
        partial = self.root / "mixed.md.partial"
        partial.write_bytes(b"stale partial")
        bad = {"status": 200, "body": completion(finish_reason="length")}
        two, four, final = (
            {"status": 200, "body": completion(text)} for text in ("Page two", "Page four", "Later")
        )

        run = self.ocr(
            "--yes", "--overwrite", "--keep-raw", mixed, failed, unreadable, later,
            responses=[bad, two, bad, four, bad, bad, bad, final],
        )

        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertNotIn("Approve this OpenRouter upload?", run.stderr)
        results = json.loads(run.stdout)["results"]
        self.assertEqual(
            [result["status"] for result in results], ["partial", "failed", "failed", "completed"],
        )
        self.assertEqual(results[0]["failed_ranges"], [[1, 1], [3, 3], [5, 5]])
        self.assertEqual(results[1]["failed_ranges"], [[1, 2]])
        self.assertEqual(results[0]["partial_destination"], str(partial))
        text = "<!-- page: 2 -->\n\nPage two\n\n<!-- page: 4 -->\n\nPage four"
        self.assertEqual(partial.read_text(), text + "\n")
        self.assertEqual((self.root / "mixed.md.raw.partial").read_text(), text)
        self.assertEqual(prior.read_bytes(), b"prior full transcription")
        self.assertEqual(set(self.root.glob("*.md")), {prior, self.root / "later.md"})
        self.assertEqual(list(self.root.glob("failed.md*")), [])
        self.assertEqual(list(self.root.glob("*.tmp")), [])
        self.assertEqual(len(self.uploads()), 8)

    def test_blank_success_with_or_without_markers_does_not_leave_an_empty_partial(self):
        scan = b"P6\n2 2\n255\n" + bytes(12)
        pdf = self.pdf(None, scan)
        responses = [{"status": 200, "body": completion("")}] * 2

        for folder, flags in [("with-markers", ()), ("without-markers", ("--no-page-markers",))]:
            with self.subTest(flags=flags):
                destination = self.root / folder
                run = self.ocr("--yes", "--output-dir", destination, *flags, pdf, responses=responses)

                self.assertEqual(run.returncode, 1, run.stderr)
                result, = json.loads(run.stdout)["results"]
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["failed_ranges"], [[2, 2]])
                self.assertEqual(result["page_counts"], {
                    "transcribed": 0, "verified_blank": 1, "failed": 1, "unattempted": 0,
                })
                self.assertNotIn("partial_destination", result)
                self.assertNotIn("saved_destination", result)
                self.assertEqual(list(destination.glob("study.md*")), [])

    def test_preflight_rejects_the_whole_batch_when_one_pdf_is_too_short(self):
        long_pdf = self.pdf(*[f"LONG PAGE {n}" for n in range(1, 11)], name="ten")
        short_pdf = self.pdf(*[f"SHORT PAGE {n}" for n in range(1, 6)], name="five")
        output_dir = self.root / "not-created"

        run = self.ocr("--yes", "--pages", "1-10", "--output-dir", output_dir, long_pdf, short_pdf)

        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn(str(short_pdf), json.loads(run.stdout)["error"])
        self.assertFalse(output_dir.exists())
        self.assertFalse(self.requests.exists())

    def test_unwritable_output_folder_is_rejected_before_provider_requests(self):
        directory = self.root / "read-only"
        directory.mkdir()
        adjacent = self.pdf("SYNTHETIC SOURCE", name="read-only/study")
        other = self.pdf("OTHER SOURCE", name="other")
        directory.chmod(0o555)
        self.addCleanup(directory.chmod, 0o755)
        if os.access(directory, os.W_OK):
            self.skipTest("test requires permission checks on read-only directories")

        for args in ((other, adjacent), ("--output-dir", directory / "nested", other)):
            with self.subTest(args=args):
                run = self.ocr("--yes", *args)
                self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
                self.assertIn("Choose a writable local folder", json.loads(run.stdout)["error"])
                self.assertFalse(self.requests.exists())
                self.assertFalse(other.with_suffix(".md").exists())
                self.assertEqual(list(directory.iterdir()), [adjacent])

    def test_preflight_checks_every_possible_publication_path(self):
        first = self.pdf("FIRST", name="first")
        second = self.pdf("SECOND", name="second")
        for name in ("second.md", "second.md.partial", "second.md.raw", "second.md.raw.partial"):
            with self.subTest(name=name):
                directory = self.root / f"check-{name}"
                blocked = directory / name
                blocked.mkdir(parents=True)
                run = self.ocr(
                    "--yes", "--keep-raw", "--output-dir", directory, first, second,
                    responses=[{"status": 200, "body": completion()}] * 2,
                )
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertIn(str(blocked), json.loads(run.stdout)["error"])
                self.assertFalse(self.requests.exists())
                self.assertFalse((directory / "first.md").exists())

    def test_competing_publication_preserves_paid_text_and_existing_outputs(self):
        pdf = self.pdf("AUTHORIZED")
        later = self.pdf("LATER", name="later")
        competing = pdf.with_suffix(".md")
        prior_partial = pdf.with_suffix(".md.partial")
        prior_partial.write_text("Earlier partial")
        run = self.ocr(
            "--yes", "--keep-raw", pdf, later, TEST_COMPETING_OUTPUT=str(competing),
            responses=[{"status": 200, "body": completion()}] * 2,
        )

        self.assertEqual(run.returncode, 1, run.stderr)
        result, subsequent = json.loads(run.stdout)["results"]
        self.assertEqual(subsequent["status"], "completed")
        self.assertIn(TRANSCRIPTION, later.with_suffix(".md").read_text())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed_ranges"], [])
        self.assertEqual(result["page_counts"], {
            "transcribed": 1, "verified_blank": 0, "failed": 0, "unattempted": 0,
        })
        self.assertEqual(result["failures"], [])
        self.assertNotIn("saved_destination", result)
        self.assertEqual(competing.read_text(), "Competing publication")
        self.assertEqual(prior_partial.read_text(), "Earlier partial")
        self.assertFalse(pdf.with_suffix(".md.raw").exists())
        recovered = Path(result["partial_destination"])
        raw = Path(result["raw_partial_destination"])
        self.assertTrue(recovered.name.endswith(".md.partial"))
        self.assertTrue(raw.name.endswith(".raw.partial"))
        self.assertIn(TRANSCRIPTION, recovered.read_text())
        self.assertIn(TRANSCRIPTION, raw.read_text())
        self.assertEqual(len(self.uploads()), 2)

    def test_link_unsupported_preserves_paid_text_without_publishing_a_main_output(self):
        pdf = self.pdf("AUTHORIZED")
        run = self.ocr(
            "--yes", pdf, responses=[{"status": 200, "body": completion(), "seconds": 4}],
            TEST_LINK_UNSUPPORTED="1", TEST_CLOCK_DELAYS=json.dumps({"preparation": 10, "publication": 1}),
        )

        self.assertEqual(run.returncode, 1, run.stderr)
        result, = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed_ranges"], [])
        self.assertEqual(result["elapsed_seconds"], 5)
        self.assertEqual(result["seconds_per_attempted_page"], 5)
        self.assertIn("writable local folder that supports hard links", result["error"])
        self.assertIn(TRANSCRIPTION, Path(result["partial_destination"]).read_text())
        self.assertFalse(list(self.root.rglob("*.md")))
        self.assertEqual(len(self.uploads()), 1)

        output = self.root / "human"
        human = self.run_cli(
            "ocr", "--model", MODEL, "--yes", "--keep-raw", "--output-dir", output, pdf,
            TEST_LINK_UNSUPPORTED="1",
        )
        self.assertEqual(human.returncode, 1, human.stderr)
        recovery, = output.glob(".pdfextractor-recovery-*/study.md.partial")
        raw, = output.glob(".pdfextractor-recovery-*/study.md.raw.partial")
        self.assertIn(f"Recovery output: {recovery}", human.stdout)
        self.assertIn(f"Raw recovery output: {raw}", human.stdout)
        self.assertIn("1 transcribed, 0 verified blank, 0 failed, 0 unattempted.", human.stdout)
        self.assertNotIn("Missing pages", human.stdout)

    def test_cancelled_publication_recovers_paid_pages_and_stops_uploading(self):
        prior = self.pdf("ALREADY DONE", name="prior")
        first = self.pdf("FIRST", "SECOND")
        queued = self.pdf("NEVER SEND", name="queued")
        prior_output = prior.with_suffix(".md")
        prior_output.write_bytes(b"Previously published text")
        old_partial = first.with_suffix(".md.partial")
        old_partial.write_bytes(b"Earlier partial text")
        responses = [
            {"status": 200, "body": completion(text)}
            for text in ("Paid first page", "Paid second page", "Unexpected queued page")
        ]

        run = self.ocr(
            "--yes", "--keep-raw", prior, first, queued, responses=responses,
            TEST_INTERRUPT_PUBLICATION=str(first.with_suffix(".md")),
        )

        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(len(self.uploads()), 2)
        skipped, interrupted, remaining = json.loads(run.stdout)["results"]
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(skipped["status"], "skipped")
        self.assertEqual(interrupted["status"], "failed")
        self.assertIn("cancelled", interrupted["error"])
        self.assertEqual(interrupted["failed_ranges"], [])
        self.assertEqual(remaining["status"], "failed")
        self.assertIn("not attempted", remaining["error"])
        self.assertEqual(remaining["failed_ranges"], [[1, 1]])
        recovered = Path(interrupted["partial_destination"])
        raw = Path(interrupted["raw_partial_destination"])
        text = "<!-- page: 1 -->\n\nPaid first page\n\n<!-- page: 2 -->\n\nPaid second page"
        self.assertTrue(recovered.name.endswith(".md.partial"))
        self.assertTrue(raw.name.endswith(".raw.partial"))
        self.assertEqual(recovered.read_text(), text + "\n")
        self.assertEqual(raw.read_text(), text)
        self.assertEqual(prior_output.read_bytes(), b"Previously published text")
        self.assertEqual(old_partial.read_bytes(), b"Earlier partial text")
        self.assertEqual(set(self.root.rglob("*.md")), {prior_output})
        self.assertFalse(first.with_suffix(".md.raw").exists())
        self.assertFalse(list(self.root.rglob("*.tmp")))

    def test_unrecoverable_publication_stops_later_uploads(self):
        first = self.pdf("FIRST")
        later = self.pdf("LATER ONE", "LATER TWO", name="later")
        output = self.root / "output"
        output.mkdir()

        run = self.ocr(
            "--yes", "--output-dir", output, first, later,
            TEST_UNWRITABLE_OUTPUT=str(output),
            responses=[{"status": 200, "body": completion()}] * 3,
        )

        self.assertEqual(run.returncode, 1, run.stderr)
        failed, subsequent = json.loads(run.stdout)["results"]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["failed_ranges"], [])
        self.assertIn("output volume full", failed["error"])
        self.assertIn("Could not save a recovery copy", failed["warnings"][0])
        self.assertIn("output volume full", run.stderr)
        self.assertIn("Could not save a recovery copy", run.stderr)
        self.assertNotIn("partial_destination", failed)
        self.assertEqual(subsequent["status"], "failed")
        self.assertIn("OCR not attempted", subsequent["error"])
        self.assertIn("could not be saved or recovered", subsequent["error"])
        self.assertEqual(subsequent["failed_ranges"], [[1, 2]])
        self.assertEqual(len(self.uploads()), 1)
        self.assertFalse(list(output.iterdir()))

    def test_retry_replaces_stale_partials_and_clears_them_on_success(self):
        pdf = self.pdf("ONE", "TWO")
        partial = self.root / "study.txt.partial"
        raw_partial = self.root / "study.txt.raw.partial"
        partial.write_text("old partial")
        raw_partial.write_text("old raw partial")
        bad = {"status": 200, "body": completion(finish_reason="length")}
        new = {"status": 200, "body": completion("new text")}

        mixed = self.ocr(
            "--yes", "--format", "txt", "--no-page-markers", "--keep-raw", pdf,
            responses=[bad, new],
        )

        self.assertEqual(mixed.returncode, 1, mixed.stderr)
        self.assertEqual(partial.read_text(), "new text")
        self.assertEqual(raw_partial.read_text(), "new text")
        self.assertEqual(list(self.root.glob("*.txt")), [])
        self.assertEqual(list(self.root.glob("*.tmp")), [])

        recovered = self.ocr("--yes", "--format", "txt", pdf, responses=[new, new])

        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        result, = json.loads(recovered.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(self.uploads()), 2)
        self.assertEqual(list(self.root.glob("study.txt*")), [self.root / "study.txt"])

    def test_cancelled_batch_keeps_available_pages_and_stops_uploading(self):
        queued = self.pdf("NEVER SEND", name="queued")
        success = {"status": 200, "body": {
            **completion("Saved page"), "usage": {"cost": 0.10},
        }}
        for successful_pages in (0, 1):
            with self.subTest(successful_pages=successful_pages):
                name = f"cancel-{successful_pages}"
                pdf = self.pdf("FIRST", "SECOND", "THIRD", name=name)
                prior = self.root / f"{name}.md"
                prior.write_bytes(b"existing completed result")
                prior_documents = set(self.root.glob("*.md"))

                run = self.ocr(
                    "--yes", "--overwrite", pdf, queued,
                    responses=[success] * successful_pages + [{**success, "interrupt": True}],
                )

                self.assertEqual(run.returncode, 1, run.stderr)
                report = json.loads(run.stdout)
                interrupted, remaining = report["results"]
                self.assertEqual(interrupted["status"], "partial" if successful_pages else "failed")
                self.assertIn("cancelled", interrupted["error"])
                self.assertEqual(interrupted["failed_ranges"], [[successful_pages + 1, 3]])
                self.assertEqual(remaining["status"], "failed")
                self.assertIn("not attempted", remaining["error"])
                self.assertEqual(remaining["usage"]["submitted_pages"], 0)
                self.assertFalse(remaining["usage"]["uncertain_spend"])
                cancelled = interrupted["page_usage"][-1]
                self.assertEqual(cancelled["page"], successful_pages + 1)
                self.assertTrue(cancelled["uncertain_spend"])
                self.assertIsNone(cancelled["usage"]["cost"])
                for scope in (interrupted, report["batch"]):
                    usage = scope["usage"]
                    self.assertEqual(usage["submitted_pages"], successful_pages + 1)
                    self.assertTrue(usage["uncertain_spend"])
                    self.assertEqual(usage["cost"]["reported_pages"], successful_pages)
                    self.assertEqual(usage["cost"]["value"], "0.1" if successful_pages else None)
                    self.assertEqual(usage["cost"]["subtotal"], bool(successful_pages))
                    self.assertIsNone(usage["cost_per_submitted_page"])
                self.assertEqual(len(self.uploads()), successful_pages + 1)
                self.assertEqual(prior.read_bytes(), b"existing completed result")
                self.assertEqual(set(self.root.glob("*.md")), prior_documents)
                self.assertEqual(list(self.root.glob("*.tmp")), [])
                partial = self.root / f"{name}.md.partial"
                if successful_pages:
                    self.assertEqual(partial.read_text(), "<!-- page: 1 -->\n\nSaved page\n")
                else:
                    self.assertFalse(partial.exists())

    def test_missing_approval_exits_before_work(self):
        pdf = self.pdf("UNAPPROVED")
        for options in ((), ("--non-interactive",)):
            with self.subTest(options=options):
                run = self.ocr(*options, pdf)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertIn("--yes", json.loads(run.stdout)["error"])
                self.assertFalse(self.requests.exists())
        self.assertFalse((self.root / "study.md").exists())

    def test_json_or_redirected_stdout_never_requests_approval(self):
        cases = ((("--json",), "1"), (("--json",), ""), ((), ""))
        for index, (options, stdout_tty) in enumerate(cases):
            with self.subTest(options=options, stdout_tty=stdout_tty):
                pdf = self.pdf("UNAPPROVED", name=f"unapproved-{index}")
                run = self.run_cli(
                    "ocr", *options, pdf, approval="y\n", TEST_STDOUT_TTY=stdout_tty,
                )
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertNotIn("Approve", run.stderr)
                self.assertIn("--yes", run.stdout if options else run.stderr)
                self.assertFalse(self.requests.exists())
                self.assertFalse(pdf.with_suffix(".md").exists())

    def test_interactive_confirmation_follows_preview_once(self):
        pdf = self.pdf("INTERACTIVE")
        later = self.pdf("QUEUED", name="later")
        refused = self.run_cli(
            "ocr", "--model", "author/unlisted", pdf, later, approval="n\n", TEST_STDOUT_TTY="1",
        )

        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertEqual(refused.stderr.count("Approve this OpenRouter upload?"), 1)
        preview = refused.stderr.split("Approve this OpenRouter upload?")[0]
        self.assertIn("study.md", preview)
        self.assertIn("unlisted", preview)
        self.assertFalse((self.root / "study.md").exists())
        self.assertFalse((self.root / "later.md").exists())
        self.assertEqual([json.loads(line)["method"] for line in self.requests.read_text().splitlines()], ["GET"])

        approved = self.run_cli(
            "ocr", "--model", MODEL, pdf, approval="y\n", TEST_STDOUT_TTY="1",
        )
        self.assertEqual(approved.returncode, 0, approved.stderr)
        self.assertEqual(approved.stderr.count("Approve this OpenRouter upload?"), 1)
        self.assertEqual(len(self.uploads()), 1)
        self.assertTrue((self.root / "study.md").exists())

    def test_incompatible_native_model_requires_explicit_alternative(self):
        pdf = self.pdf("DIGITAL SOURCE")
        native = self.ocr("--yes", pdf, modalities=("text",))

        self.assertEqual(native.returncode, 2, native.stderr)
        report = json.loads(native.stdout)
        self.assertEqual(report["selection_status"], "incompatible")
        self.assertIn("file input", report["error"])
        self.assertEqual(self.uploads(), [])
        self.assertFalse((self.root / "study.md").exists())

        prompt = self.root / "prompt.txt"
        prompt.write_text("Transcribe mathematical symbols as written.\n")
        alternative = self.ocr(
            "--yes", "--pdf-engine", "mistral-ocr", "--prompt-file", prompt, "--no-page-markers",
            pdf, modalities=("text",),
        )
        self.assertEqual(alternative.returncode, 0, alternative.stderr)
        request, = self.uploads()
        self.assertEqual(request["body"]["plugins"], [
            {"id": "file-parser", "pdf": {"engine": "mistral-ocr"}}
        ])
        self.assertEqual(
            request["body"]["messages"][0]["content"][0],
            {"type": "text", "text": "Transcribe mathematical symbols as written.\n"},
        )
        self.assertEqual((self.root / "study.md").read_text().rstrip("\n"), TRANSCRIPTION)

    def test_cancelled_catalogue_request_emits_json_without_uploading(self):
        pdf = self.pdf("NEVER SEND THIS PAGE")
        run = self.ocr("--yes", "--keep-raw", pdf, TEST_INTERRUPT_CATALOGUE="1")

        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(json.loads(run.stdout), {"results": [], "error": "Cancelled."})
        self.assertNotIn("Traceback", run.stderr)
        self.assertNotIn(KEY, run.stdout + run.stderr)
        self.assertEqual(self.uploads(), [])
        self.assertEqual(list(self.root.rglob("study.*")), [pdf])

    def test_cancelled_catalogue_request_treats_json_after_separator_as_filename(self):
        self.pdf("NEVER SEND THIS PAGE").rename(self.root / "--json")
        run = self.run_cli("ocr", "--model", MODEL, "--yes", "--", "--json",
                           TEST_INTERRUPT_CATALOGUE="1")

        self.assertEqual(run.returncode, 130, run.stderr)
        self.assertEqual(run.stdout, "")

    def test_unexpected_catalogue_error_keeps_credentials_out_of_traceback(self):
        pdf = self.pdf("NEVER SEND THIS PAGE")
        run = self.ocr("--dry-run", pdf, TEST_CATALOGUE_ERROR="1")

        self.assertEqual(run.returncode, 1)
        self.assertIn("Traceback", run.stderr)
        self.assertIn("Fixture catalogue failure", run.stderr)
        self.assertFalse(KEY in run.stdout or KEY in run.stderr, "CLI exposed a credential")

    def test_catalogue_outage_lists_hydrogen_and_preserves_explicit_flash_lite(self):
        pdf = self.pdf("EXPLICIT FLASH LITE")
        flash_lite = "google/gemini-3.1-flash-lite"
        run = self.run_cli(
            "ocr", "--yes", "--json", "--model", flash_lite, pdf, TEST_CATALOGUE_STATUS="503",
        )

        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["catalogue"], "unavailable")
        self.assertEqual(report["model"], flash_lite)
        self.assertIn({
            "id": "google/gemini-4-hydrogen", "name": "Gemini 4 Hydrogen", "source": "fallback",
        }, report["models"])
        upload, = self.uploads()
        self.assertEqual(upload["body"]["model"], flash_lite)
        self.assertEqual(upload["body"]["plugins"][0]["pdf"]["engine"], "native")

    def test_upload_redirect_does_not_send_the_page_to_another_host(self):
        pdf = self.pdf("AUTHORIZED ONLY FOR OPENROUTER")
        redirect = {
            "status": 307,
            "body": {},
            "headers": {"location": "https://other-provider.invalid/upload"},
        }
        run = self.ocr(
            "--yes", pdf, responses=[redirect, {"status": 200, "body": completion()}],
        )
        self.assertEqual(run.returncode, 1, run.stderr)
        request, = self.uploads()
        self.assertEqual(request["url"], "https://openrouter.ai/api/v1/chat/completions")
        self.assertFalse((self.root / "study.md").exists())

    def test_sdk_retries_transient_errors_with_a_bound(self):
        pdf = self.pdf("RETRY TEST")
        transient = {"status": 429, "body": {"error": {"message": "Fixture rate limit"}}}
        successful = {"status": 200, "body": completion()}
        recovered = self.ocr("--yes", pdf, responses=[transient, successful])

        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertEqual(len(self.uploads()), 2)
        self.assertEqual(self.uploads()[0]["body"], self.uploads()[1]["body"])

        destination = self.root / "study.md"
        first_output = destination.read_bytes()
        failed = self.ocr("--yes", "--overwrite", pdf, responses=[transient] * 3)
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertEqual(len(self.uploads()), 3)
        self.assertEqual(destination.read_bytes(), first_output)

    def test_a_forbidden_page_does_not_prevent_later_documents(self):
        first = self.pdf("RESTRICTED", name="restricted")
        later = self.pdf("NEXT DOCUMENT", name="next")
        run = self.ocr("--yes", first, later, responses=[
            {"status": 403, "body": {"error": {"message": "fixture content filter"}}},
            {"status": 200, "body": completion()},
        ])

        self.assertEqual(run.returncode, 1, run.stderr)
        blocked, next_document = json.loads(run.stdout)["results"]
        self.assertEqual(blocked["status"], "failed")
        self.assertNotIn("credential", blocked["error"])
        self.assertEqual(next_document["status"], "completed")
        self.assertFalse(first.with_suffix(".md").exists())
        self.assertIn(TRANSCRIPTION, later.with_suffix(".md").read_text())
        self.assertEqual(len(self.uploads()), 2)

    def test_invalid_credentials_are_not_retried_or_printed(self):
        pdf = self.pdf("KEY TEST", "STOP HERE")
        queued = self.pdf("ALSO NOT SENT", name="queued")
        rejected = {"error": {"message": f"Provider echoed {KEY}"}}
        responses = [{"status": 401, "body": rejected}, {"status": 200, "body": completion()},
                     {"status": 200, "body": completion()}]
        run = self.ocr("--yes", pdf, queued, responses=responses)

        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(len(self.uploads()), 1)
        results = json.loads(run.stdout)["results"]
        self.assertEqual([result["status"] for result in results], ["failed", "failed"])
        self.assertIn("credential", results[0]["error"])
        self.assertIn("not attempted", results[1]["error"])
        self.assertEqual(results[0]["failed_ranges"], [[1, 2]])
        self.assertEqual(results[1]["failed_ranges"], [[1, 1]])
        self.assertIn("OpenRouter rejected the API credential.", run.stderr)
        self.assertNotIn(KEY, run.stdout + run.stderr)
        self.assertNotIn("Provider echoed", run.stdout + run.stderr)
        self.assertEqual(list(self.root.glob("*.md*")), [])

        catalogue_rejected = self.ocr("--yes", pdf, queued, TEST_CATALOGUE_STATUS="401")
        self.assertEqual(catalogue_rejected.returncode, 2, catalogue_rejected.stderr)
        self.assertEqual(self.uploads(), [])
        self.assertNotIn(KEY, catalogue_rejected.stdout + catalogue_rejected.stderr)

    def test_empty_success_requires_independent_blank_page_evidence(self):
        scan_image = b"P6\n2 2\n255\n" + bytes(12)
        scan = self.pdf(scan_image, name="scan")
        blank = self.pdf(None, name="blank")
        empty = [{"status": 200, "body": completion("  ")}]
        with pymupdf.open(scan) as document:
            self.assertEqual(document[0].get_text(), "")
        scanned = self.ocr("--yes", scan, responses=empty)

        self.assertEqual(scanned.returncode, 1, scanned.stderr)
        result, = json.loads(scanned.stdout)["results"]
        self.assertEqual(result["failed_ranges"], [[1, 1]])
        self.assertFalse((self.root / "scan.md").exists())

        verified = self.ocr("--yes", blank, responses=empty)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        result, = json.loads(verified.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["character_count"], 0)
        self.assertEqual((self.root / "blank.md").read_text().strip(), "<!-- page: 1 -->")

    def test_unusable_completion_fails_even_on_a_blank_page(self):
        pdf = self.pdf(None)
        for body in (
            completion("", finish_reason="length"),
            completion("", finish_reason="content_filter"),
            completion("", refusal=f"Provider refusal with {KEY}"),
            {**completion(), "choices": []},
            {"id": "missing-choices"},
        ):
            with self.subTest(body=body):
                run = self.ocr("--yes", pdf, responses=[{"status": 200, "body": body}])
                self.assertEqual(run.returncode, 1, run.stderr)
                self.assertEqual(json.loads(run.stdout)["results"][0]["status"], "failed")
                self.assertNotIn(KEY, run.stdout + run.stderr)
                self.assertFalse((self.root / "study.md").exists())
                self.assertEqual(list(self.root.glob("*.tmp")), [])


class DeepInfraCliTests(OCRCliFixture, unittest.TestCase):
    def ocr(self, *args, **kwargs):
        env = {
            "DEEPINFRA_API_KEY": KEY,
            "OPENROUTER_API_KEY": "dummy-other-provider",
            "TEST_CATALOGUE_URL": "https://api.deepinfra.com/v1/models?filter=with_meta",
            "TEST_CATALOGUE": json.dumps({"data": [{
                "id": MODEL, "metadata": {"tags": ["chat", "vision"]},
            }]}),
        }
        return super().ocr("--provider", "deepinfra", *args, **{**env, **kwargs})

    def test_preview_and_authorized_upload_use_only_selected_image_and_prompt(self):
        image = b"P6\n2 2\n255\n" + bytes((255, 0, 0)) * 4
        pdf = self.pdf("PRIVATE FIRST", image, "PRIVATE THIRD")
        prompt = self.root / "prompt.txt"
        prompt.write_text("Preserve every mathematical symbol.\n")
        destination = self.root / "study.pages-2-2.txt.range"
        options = ("--non-interactive", "--pages", "2", "--format", "txt", "--prompt-file", prompt)

        unauthorized = self.ocr(*options, pdf)
        self.assertEqual(unauthorized.returncode, 2, unauthorized.stderr)
        self.assertIn("--yes", json.loads(unauthorized.stdout)["error"])
        self.assertFalse(self.requests.exists())

        preview = self.ocr(*options, "--dry-run", pdf, PDFEXTRACTOR_PDF_ENGINE="mistral-ocr")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        report = json.loads(preview.stdout)
        self.assertEqual((report["provider"], report["model"], report["parser"]), ("deepinfra", MODEL, None))
        self.assertEqual(report["results"][0]["destination"], str(destination))
        self.assertNotIn("mistral-ocr", preview.stdout + preview.stderr)
        self.assertEqual(self.uploads(), [])
        self.assertFalse(destination.exists())

        run = self.ocr(*options, "--yes", pdf, PDFEXTRACTOR_PDF_ENGINE="mistral-ocr")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        result, = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual((result["page_start"], result["page_end"], result["page_count"]), (2, 2, 1))
        self.assertEqual(destination.read_text().rstrip("\n"), f"<!-- page: 2 -->\n\n{TRANSCRIPTION}")
        self.assertEqual(list(self.root.glob("*.txt")), [prompt])

        upload, = self.uploads()
        self.assertEqual(upload["url"], "https://api.deepinfra.com/v1/openai/chat/completions")
        self.assertEqual(upload["authorization"], f"Bearer {KEY}")
        body = upload["body"]
        self.assertEqual(body["model"], MODEL)
        self.assertNotIn("plugins", body)
        self.assertNotIn("provider", body)
        self.assertEqual((body["temperature"], body["max_tokens"]), (0, 65_536))
        message, = body["messages"]
        prompt_part, image_part = message["content"]
        self.assertEqual(prompt_part, {"type": "text", "text": "Preserve every mathematical symbol.\n"})
        self.assertEqual(image_part["type"], "image_url")
        header, encoded = image_part["image_url"]["url"].split(",", 1)
        self.assertEqual(header, "data:image/png;base64")
        raster = pymupdf.Pixmap(base64.b64decode(encoded))
        self.assertEqual(raster.pixel(raster.width * 3 // 20, raster.height * 3 // 20), (255, 0, 0))
        self.assertEqual(raster.pixel(raster.width // 2, raster.height // 2), (255, 255, 255))
        self.assertNotIn(KEY, run.stdout + run.stderr)

    def test_failed_image_conversion_preserves_other_pages_and_allows_retry(self):
        pdf = self.root / "study.pdf"
        with pymupdf.open() as document:
            for _ in range(4):
                document.new_page()
            document.new_page().insert_text((36, 72), "First page")
            document.new_page(width=600, height=360).insert_text((36, 72), "Middle page")
            document.new_page().insert_text((36, 72), "Last page")
            document.save(pdf)
        destination = self.root / "study.pages-5-7.md.range"
        partial = self.root / "study.pages-5-7.md.range.partial"
        responses = [
            {"status": 200, "body": completion(text)} for text in ("First page", "Last page")
        ]

        run = self.ocr("--yes", "--pages", "5-7", pdf, responses=responses, TEST_PNG_ENCODING_FAILURE="1")

        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        result, = json.loads(run.stdout)["results"]
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["failed_ranges"], [[6, 6]])
        self.assertIn("render the page as a PNG", result["error"])
        failure, = result["failures"]
        self.assertEqual(
            (failure["page"], failure["category"], failure["description"]),
            (6, "local_error", "Could not render the page as a PNG for DeepInfra."),
        )
        self.assertFalse({"http_status", "request_id", "generation_id", "finish_reason"} & failure.keys())
        self.assertEqual(result["partial_destination"], str(partial))
        self.assertFalse(destination.exists())
        self.assertEqual(partial.read_text(), "<!-- page: 5 -->\n\nFirst page\n\n<!-- page: 7 -->\n\nLast page\n")
        self.assertEqual(len(self.uploads()), 2)

        responses.insert(1, {"status": 200, "body": completion("Middle page")})
        recovered = self.ocr("--yes", "--pages", "5-7", pdf, responses=responses)

        self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
        result, = json.loads(recovered.stdout)["results"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["failed_ranges"], [])
        self.assertEqual(len(self.uploads()), 3)
        self.assertFalse(partial.exists())
        self.assertIn("<!-- page: 6 -->\n\nMiddle page", destination.read_text())

    def test_deepinfra_retries_transient_failure_and_excludes_truncated_middle_page(self):
        pdf = self.pdf("ONE", "TWO", "THREE")
        last = self.pdf("ANOTHER DOCUMENT", name="last")
        previous = self.root / "study.md"
        previous.write_text("Previously published transcription")
        responses = [
            {"status": 429, "body": {"error": {"message": "Rate limited"}}},
            {"status": 200, "body": completion("First response")},
            {"status": 200, "body": completion("Truncated response", finish_reason="length")},
            {"status": 200, "body": completion("Third response")},
            {"status": 200, "body": completion("Last document response")},
        ]

        run = self.ocr("--yes", "--overwrite", pdf, last, responses=responses)

        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        mixed, later = json.loads(run.stdout)["results"]
        self.assertEqual((mixed["status"], later["status"]), ("partial", "completed"))
        self.assertEqual(mixed["failed_ranges"], [[2, 2]])
        self.assertEqual(previous.read_text(), "Previously published transcription")
        self.assertEqual(
            Path(mixed["partial_destination"]).read_text(),
            "<!-- page: 1 -->\n\nFirst response\n\n<!-- page: 3 -->\n\nThird response\n",
        )
        self.assertIn("Last document response", Path(later["destination"]).read_text())
        retry, first, middle, third, later_upload = self.uploads()
        self.assertEqual(retry, first)
        for upload in (middle, third, later_upload):
            self.assertEqual(upload["url"], first["url"])

    def test_deepinfra_credentials_fail_promptly_without_using_openrouter(self):
        pdf = self.pdf("INVALID KEY", "NEVER SENT")
        queued = self.pdf("ALSO NEVER SENT", name="queued")
        rejected = {"status": 401, "body": {"error": {"message": f"Reflected {KEY}"}}}

        run = self.ocr("--yes", pdf, queued, responses=[rejected])

        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        first, second = json.loads(run.stdout)["results"]
        self.assertEqual((first["status"], second["status"]), ("failed", "failed"))
        self.assertEqual(first["failed_ranges"], [[1, 2]])
        self.assertEqual(second["failed_ranges"], [[1, 1]])
        self.assertIn("DeepInfra rejected the API credential", first["error"])
        self.assertIn("not attempted", second["error"])
        upload, = self.uploads()
        self.assertTrue(upload["url"].startswith("https://api.deepinfra.com/"))
        self.assertNotIn(KEY, run.stdout + run.stderr)
        self.assertEqual(list(self.root.glob("*.md*")), [])

        missing = self.ocr("--yes", pdf, DEEPINFRA_API_KEY="")
        self.assertEqual(missing.returncode, 2, missing.stdout + missing.stderr)
        self.assertIn("DEEPINFRA_API_KEY", json.loads(missing.stdout)["error"])
        self.assertFalse(self.requests.exists())

    def test_deepinfra_rejects_incompatible_model_and_explicit_pdf_parser_before_upload(self):
        pdf = self.pdf("AUTHORIZED ONLY FOR IMAGE INPUT")
        unavailable = self.ocr("--yes", pdf, TEST_CATALOGUE=json.dumps({"data": [
            {"id": MODEL, "metadata": {"tags": ["chat"]}},
            {"id": "author/reader", "metadata": {"tags": ["chat", "vision"]}},
        ]}))
        self.assertEqual(unavailable.returncode, 2, unavailable.stdout + unavailable.stderr)
        report = json.loads(unavailable.stdout)
        self.assertEqual(report["selection_status"], "incompatible")
        self.assertEqual([model["id"] for model in report["models"]], ["author/reader"])
        self.assertEqual(self.uploads(), [])

        parser = self.ocr("--yes", "--pdf-engine", "native", pdf)
        self.assertEqual(parser.returncode, 2, parser.stdout + parser.stderr)
        self.assertIn("--pdf-engine applies only to OpenRouter", json.loads(parser.stdout)["error"])
        self.assertFalse(self.requests.exists())
        self.assertFalse(pdf.with_suffix(".md").exists())

    def test_deepinfra_accepts_empty_text_only_from_a_completed_verified_blank(self):
        image = b"P6\n2 2\n255\n" + bytes(12)
        scan = self.pdf(image, name="scan")
        blank = self.pdf(None, name="blank")
        with pymupdf.open(scan) as document:
            self.assertEqual(document[0].get_text(), "")

        for body in (
            completion("Refused response", refusal="Fixture refusal"),
            completion("Filtered response", finish_reason="content_filter"),
            completion("Truncated response", finish_reason="length"),
            {"id": "missing-choices"},
            {**completion(), "choices": []},
            completion("  "),
        ):
            with self.subTest(body=body):
                response = {"status": 200, "body": body}
                normal_empty = body == completion("  ")
                run = self.ocr("--yes", scan, blank, responses=[response, response])

                self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
                scanned, verified = json.loads(run.stdout)["results"]
                self.assertEqual(scanned["status"], "failed")
                self.assertEqual(scanned["failed_ranges"], [[1, 1]])
                self.assertFalse(scan.with_suffix(".md").exists())
                self.assertEqual(len(self.uploads()), 2)
                if normal_empty:
                    self.assertEqual(verified["status"], "completed")
                    self.assertEqual(verified["character_count"], 0)
                    self.assertEqual(blank.with_suffix(".md").read_text().strip(), "<!-- page: 1 -->")
                else:
                    self.assertEqual(verified["status"], "failed")
                    self.assertEqual(verified["failed_ranges"], [[1, 1]])
                    self.assertEqual(list(self.root.glob("*.md*")), [])


class OCRRoutePrecedenceTests(OCRCliFixture, unittest.TestCase):
    def test_fresh_and_overridden_routes_match_the_paid_request(self):
        saved_openrouter = (
            'provider = "openrouter"\nmodel = "author/saved-pdf"\npdf_engine = "cloudflare-ai"\n'
        )
        saved_deepinfra = 'provider = "deepinfra"\nmodel = "author/saved-image"\n'
        openrouter_env = {
            "PDFEXTRACTOR_PROVIDER": "openrouter", "PDFEXTRACTOR_MODEL": "author/env-pdf",
            "PDFEXTRACTOR_PDF_ENGINE": "mistral-ocr",
        }
        cases = [
            ("fresh DeepInfra", "", ("--provider", "deepinfra"), {},
             ("deepinfra", "Qwen/Qwen3-VL-235B-A22B-Instruct", None)),
            ("saved OpenRouter", saved_openrouter, (), {},
             ("openrouter", "author/saved-pdf", "cloudflare-ai")),
            ("saved DeepInfra", saved_deepinfra, (), {},
             ("deepinfra", "author/saved-image", None)),
            ("saved DeepInfra model stays with DeepInfra", saved_deepinfra, ("--provider", "openrouter"), {},
             ("openrouter", "google/gemini-4-hydrogen", "native")),
            ("saved OpenRouter model and engine stay with OpenRouter", saved_openrouter,
             ("--provider", "deepinfra"), {}, ("deepinfra", "Qwen/Qwen3-VL-235B-A22B-Instruct", None)),
            ("environment model and engine over saved settings", saved_openrouter, (), openrouter_env,
             ("openrouter", "author/env-pdf", "mistral-ocr")),
            ("explicit model and engine over environment", saved_openrouter,
             ("--model", "author/explicit-pdf", "--pdf-engine", "native"), openrouter_env,
             ("openrouter", "author/explicit-pdf", "native")),
            ("explicit provider over environment and saved settings", saved_openrouter,
             ("--provider", "deepinfra", "--model", "author/explicit-image"), openrouter_env,
             ("deepinfra", "author/explicit-image", None)),
        ]
        config = self.root / "config" / "pdfextractor" / "config.toml"
        config.parent.mkdir(parents=True)
        endpoints = {
            "openrouter": (
                "https://openrouter.ai/api/v1/models?output_modalities=all",
                "https://openrouter.ai/api/v1/chat/completions",
            ),
            "deepinfra": (
                "https://api.deepinfra.com/v1/models?filter=with_meta",
                "https://api.deepinfra.com/v1/openai/chat/completions",
            ),
        }
        for index, (label, saved, options, env, route) in enumerate(cases):
            with self.subTest(case=label):
                if saved:
                    config.write_text(saved)
                else:
                    config.unlink(missing_ok=True)
                pdf = self.pdf("TEST ROUTE", name=f"route-{index}")
                provider, model, parser = route
                catalogue, endpoint = endpoints[provider]

                run = self.run_cli(
                    "ocr", "--json", "--yes", "--non-interactive", *options, pdf,
                    DEEPINFRA_API_KEY="dummy-deepinfra-token", TEST_CATALOGUE_URL=catalogue,
                    TEST_CATALOGUE_STATUS="503", **env,
                )

                self.assertEqual(run.returncode, 0, run.stderr)
                report = json.loads(run.stdout)
                self.assertEqual((report["provider"], report["model"]), (provider, model))
                request, = self.uploads()
                self.assertEqual(request["url"], endpoint)
                self.assertEqual(request["body"]["model"], model)
                if parser is None:
                    self.assertIsNone(report["parser"])
                    self.assertNotIn("plugins", request["body"])
                else:
                    self.assertEqual(report["parser"]["id"], parser)
                    self.assertEqual(request["body"]["plugins"], [
                        {"id": "file-parser", "pdf": {"engine": parser}},
                    ])


class LiveOCRFixture:
    def test_cli_transcribes_distinctive_synthetic_page(self):
        key = os.environ.get(self.key_variable, "").strip()
        if not key:
            self.skipTest(f"live OCR smoke test requires {self.key_variable}")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pdf = root / "synthetic.pdf"
            with pymupdf.open() as document:
                document.new_page().insert_text((72, 72), "Unselected control page.")
                document.new_page().insert_text((72, 72), "PDFExtractor live smoke check 371092.")
                document.save(pdf)
            run = subprocess.run(
                [CLI, "ocr", "--provider", self.provider, *self.provider_options,
                 "--pages", "2", "--non-interactive", "--yes", "--json", pdf],
                cwd=root,
                env={
                    "PATH": os.defpath,
                    "HOME": str(root / "home"),
                    "XDG_CONFIG_HOME": str(root / "config"),
                    self.key_variable: key,
                },
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=380,
            )
            self.assertEqual(run.returncode, 0, "Live CLI OCR failed")
            report = json.loads(run.stdout)
            self.assertEqual(report["provider"], self.provider)
            result, = report["results"]
            self.assertEqual(result["status"], "completed")
            self.assertEqual((result["page_start"], result["page_end"]), (2, 2))
            self.assertEqual(result["page_count"], 1)
            self.assertEqual(result["failed_ranges"], [])
            usage = result["usage"]
            self.assertEqual(report["batch"]["usage"], usage)
            self.assertEqual(usage["submitted_pages"], 1)
            page_usage, = result["page_usage"]
            self.assertEqual(page_usage["page"], 2)
            self.assertEqual(page_usage["uncertain_spend"], usage["uncertain_spend"])
            fields = ("input_tokens", "output_tokens", "total_tokens")
            self.assertTrue(any(usage[field]["value"] is not None for field in fields),
                            "Live OCR returned no recognized token counts")
            for field in (*fields, "cost"):
                value = page_usage["usage"][field]
                self.assertEqual(usage[field]["value"], value)
                self.assertEqual(usage[field]["reported_pages"], int(value is not None))
            self.assertEqual(usage["cost"]["kind"], "charge" if self.provider == "openrouter" else "estimate")
            if usage["cost"]["value"] is None:
                self.assertTrue(usage["uncertain_spend"])
            self.assertEqual(usage["cost_per_submitted_page"],
                             None if usage["uncertain_spend"] else usage["cost"]["value"])
            artifact = root / "synthetic.pages-2-2.md.range"
            self.assertEqual(Path(result["destination"]), artifact)
            text = artifact.read_text().casefold()
            self.assertIn("<!-- page: 2 -->", text)
            self.assertIn("371092", text)
            self.assertIn("pdfextractor", text)
            self.assertNotIn("unselected control", text)


@unittest.skipUnless(
    os.environ.get("PDFEXTRACTOR_LIVE_OPENROUTER") == "1",
    "live OpenRouter smoke test skipped (uploads synthetic content and may incur charges)",
)
class LiveOpenRouterTests(LiveOCRFixture, unittest.TestCase):
    provider = "openrouter"
    key_variable = "OPENROUTER_API_KEY"
    provider_options = ("--pdf-engine", "native")


@unittest.skipUnless(
    os.environ.get("PDFEXTRACTOR_LIVE_DEEPINFRA") == "1",
    "live DeepInfra smoke test skipped (uploads synthetic content and may incur charges)",
)
class LiveDeepInfraTests(LiveOCRFixture, unittest.TestCase):
    provider = "deepinfra"
    key_variable = "DEEPINFRA_API_KEY"
    provider_options = ()
