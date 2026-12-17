"""Exercise the installed CLI through a terminal and isolated provider boundaries."""

import errno
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import sysconfig
import tempfile
import time
import tomllib
import unittest

import pymupdf

from test_ocr import OCR_CLOCK_FIXTURE

if os.name == "posix":
    import pty
    import termios


class Terminal:
    def __init__(self, command, *, cwd, env, stdin=None, stdout=None):
        self.master, slave = pty.openpty()
        termios.tcsetwinsize(slave, (40, 140))
        self.process = subprocess.Popen(
            command, cwd=cwd, env=env,
            stdin=slave if stdin is None else stdin,
            stdout=slave if stdout is None else stdout,
            stderr=slave,
        )
        os.close(slave)
        self.output = bytearray()
        self.cursor = 0

    def read(self, timeout):
        if select.select([self.master], [], [], timeout)[0]:
            try:
                chunk = os.read(self.master, 65536)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                return
            self.output.extend(chunk)
            if b"\x1b[6n" in chunk and self.process.poll() is None:
                self.send(b"\x1b[1;1R")

    def expect(self, text, timeout=10):
        deadline = time.monotonic() + timeout
        expected = text.encode()
        while (found := self.output.find(expected, self.cursor)) < 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or self.process.poll() is not None:
                raise AssertionError(f"Expected {text!r} in {self.transcript[-3000:]!r}")
            self.read(remaining)
        self.cursor = found + len(expected)

    def answer(self, prompt, keys=b"\r"):
        self.expect(prompt)
        self.send(keys)

    @property
    def transcript(self):
        return self.output.decode("utf-8", errors="replace")

    def send(self, keys):
        os.write(self.master, keys)

    def finish(self):
        deadline = time.monotonic() + 10
        while self.process.poll() is None:
            if time.monotonic() >= deadline:
                raise AssertionError(f"Command did not exit: {self.transcript[-3000:]!r}")
            self.read(0.05)
        self.read(0)
        return self.process.returncode

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.communicate(timeout=10)
        os.close(self.master)


@unittest.skipUnless(os.name == "posix", "PTY tests require POSIX")
class TerminalCliTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.command = Path(sysconfig.get_path("scripts")) / "pdfextractor"
        self.environment = {
            "PATH": str(self.root / "bin"),
            "HOME": str(self.root),
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "OPENROUTER_API_KEY": "simulated-openrouter-token",
            "DEEPINFRA_API_KEY": "simulated-deepinfra-token",
            "TERM": "xterm",
            "NO_COLOR": "1",
        }

    def terminal(self, *arguments, **stdio):
        terminal = Terminal(
            [self.command, *arguments], cwd=self.root, env=self.environment, **stdio,
        )
        self.addCleanup(terminal.close)
        return terminal

    def pdf(self, directory, name):
        path = directory / f"{name}.pdf"
        with pymupdf.open() as document:
            for number in (1, 2):
                document.new_page().insert_text(
                    (36, 72), f"{name.title()} result for physical page {number}.",
                )
            document.save(path)
        return path

    def test_keyboard_browsing_extracts_selected_pages_like_direct_command(self):
        papers = self.root / "papers"
        papers.mkdir()
        paths = [self.pdf(papers, name) for name in ("alpha", "beta", "ignored")]
        terminal = self.terminal()

        terminal.answer("PDFExtractor actions", b"\x1b[B\r")  # Extract
        terminal.answer("Browse for PDFs", b"\x1b[B\r")  # Browse into papers
        terminal.answer(str(papers), b"\x1b[B\r")  # Select files in this directory
        terminal.answer("» ○ alpha.pdf", b" \x1b[B \r")  # Two files, leaving ignored.pdf unchecked
        terminal.answer("Continue with 2 selected files")
        terminal.answer("Pages (blank for all)", b"2\r")
        terminal.answer("Output format")  # Markdown
        terminal.answer("Output directory")  # Beside each PDF
        terminal.answer("Output options")
        terminal.expect("Write these extractions?")
        self.assertFalse(list(papers.glob("*.range")))
        terminal.send(b"y\r")

        self.assertEqual(terminal.finish(), 0)
        self.assertIn("completed", terminal.transcript)
        direct_dir = self.root / "direct"
        direct = subprocess.run(
            [self.command, "extract", "--json", "--pages", "2", "--output-dir", direct_dir,
             *paths[:2]],
            cwd=self.root, env=self.environment, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(direct.returncode, 0, direct.stderr)
        for name in ("alpha", "beta"):
            filename = f"{name}.pages-2-2.md.range"
            self.assertEqual((papers / filename).read_bytes(), (direct_dir / filename).read_bytes())
        self.assertFalse((papers / "ignored.pages-2-2.md.range").exists())

    def test_fzf_chooses_current_directory_files_and_cancellation_keeps_outputs(self):
        self.pdf(self.root, "alpha")
        self.pdf(self.root, "beta")
        bin_dir = Path(self.environment["PATH"])
        bin_dir.mkdir()
        fzf = bin_dir / "fzf"
        fzf.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            'assert sys.argv[1:] == ["--multi", "--read0", "--print0"]\n'
            'assert sys.stdin.buffer.read() == b"alpha.pdf\\0beta.pdf\\0"\n'
            'sys.stdout.buffer.write(b"beta.pdf\\0")\n'
        )
        fzf.chmod(0o755)
        terminal = self.terminal()

        terminal.answer("PDFExtractor actions", b"\x1b[B\r")  # Extract
        terminal.answer("Search files with fzf", b"\x1b[B\x1b[B\r")
        terminal.answer("Continue with 1 selected files")
        terminal.answer("Pages (blank for all)")
        terminal.answer("Output format")
        terminal.answer("Output directory")
        terminal.answer("Output options")
        terminal.expect("Write these extractions?")
        self.assertIn("beta.md", terminal.transcript)
        self.assertNotIn("alpha.md", terminal.transcript)
        terminal.send(b"n\r")

        self.assertEqual(terminal.finish(), 0)
        self.assertFalse(list(self.root.glob("*.md")))

    def test_declining_paid_ocr_preview_sends_no_document(self):
        self.pdf(self.root, "alpha")
        self.install_provider_simulation()
        terminal = self.terminal()
        self.select_ocr(terminal)
        terminal.answer("OCR settings")  # Configured defaults
        terminal.answer("Save OCR report", b"declined.json\r")
        terminal.expect("Approve this OpenRouter upload?")
        self.assertIn("alpha.md", terminal.transcript)
        self.assertIn(f"OCR report destination: {self.root / 'declined.json'}", terminal.transcript)
        self.assertFalse((self.root / "declined.json").exists())
        self.assertIn("openrouter model google/gemini-4-hydrogen", terminal.transcript)
        self.assertIn("PDF engine native", terminal.transcript)
        self.assertIn("No separate parser fee", terminal.transcript)
        terminal.send(b"n\r")

        self.assertEqual(terminal.finish(), 2)
        requests = [json.loads(line) for line in (self.root / "requests").read_text().splitlines()]
        self.assertEqual([entry["method"] for entry in requests], ["GET"])
        self.assertFalse((self.root / "alpha.md").exists())
        self.assertFalse((self.root / "declined.json").exists())

    def test_ocr_menu_saves_an_all_skipped_report_without_credentials(self):
        self.pdf(self.root, "alpha")
        transcription = self.root / "alpha.md"
        transcription.write_bytes(b"prior transcription")
        self.install_provider_simulation()
        self.environment.pop("OPENROUTER_API_KEY")
        self.environment.pop("DEEPINFRA_API_KEY")
        terminal = self.terminal()
        self.select_ocr(terminal)
        terminal.answer("OCR settings")
        terminal.answer("Save OCR report", b"skipped.json\r")

        self.assertEqual(terminal.finish(), 0, terminal.transcript)
        destination = self.root / "skipped.json"
        self.assertIn(f"OCR report destination: {destination}", terminal.transcript)
        self.assertIn(f"Saved OCR report: {destination}", terminal.transcript)
        self.assertNotIn("Approve this", terminal.transcript)
        self.assertFalse((self.root / "requests").exists())
        self.assertEqual(list(self.root.glob("*.json")), [destination])
        report = json.loads(destination.read_text())
        self.assertEqual(report["results"][0]["status"], "skipped")
        self.assertEqual(report["batch"]["document_counts"]["skipped"], 1)
        self.assertEqual(transcription.read_bytes(), b"prior transcription")

    def test_ocr_menu_override_rejects_invalid_report_before_model_discovery(self):
        source = self.pdf(self.root, "alpha")
        self.install_provider_simulation()
        report = self.root / "prior.json"
        report.write_bytes(b"prior report")
        terminal = self.terminal()
        self.select_ocr(terminal)
        terminal.answer("OCR settings", b"\x1b[B\r")
        terminal.answer("Save OCR report", b"prior.json\r")

        self.assertEqual(terminal.finish(), 2, terminal.transcript)
        self.assertIn("already exists", terminal.transcript)
        self.assertNotIn("Compatible models", terminal.transcript)
        self.assertFalse((self.root / "requests").exists())
        self.assertEqual(report.read_bytes(), b"prior report")
        self.assertFalse(source.with_suffix(".md").exists())

    def test_ocr_menu_override_saves_all_skipped_without_model_discovery(self):
        source = self.pdf(self.root, "alpha")
        self.install_provider_simulation()
        existing = source.with_suffix(".md")
        existing.write_bytes(b"prior transcription")
        terminal = self.terminal()
        self.select_ocr(terminal)
        terminal.answer("OCR settings", b"\x1b[B\r")
        terminal.answer("Save OCR report", b"skipped.json\r")

        self.assertEqual(terminal.finish(), 0, terminal.transcript)
        self.assertNotIn("Compatible models", terminal.transcript)
        self.assertNotIn("Approve this", terminal.transcript)
        self.assertFalse((self.root / "requests").exists())
        destination, = self.root.glob("*.json")
        self.assertEqual(destination.name, "skipped.json")
        [result] = json.loads(destination.read_text())["results"]
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(existing.read_bytes(), b"prior transcription")

    def test_ctrl_c_at_extract_confirmation_writes_no_output(self):
        source = self.pdf(self.root, "alpha")
        self.install_provider_simulation()
        terminal = self.terminal()
        terminal.answer("PDFExtractor actions", b"\x1b[B\r")  # Extract
        self.select_pdf(terminal)
        terminal.answer("Write these extractions?", b"\x03")

        self.assertEqual(terminal.finish(), 0, terminal.transcript)
        self.assertNotIn("Traceback", terminal.transcript)
        self.assertNotIn("simulated-", terminal.transcript)
        self.assertEqual(list(self.root.glob("alpha.*")), [source])
        self.assertFalse((self.root / "requests").exists())

    def test_ctrl_c_at_ocr_confirmation_sends_no_document(self):
        source = self.pdf(self.root, "alpha")
        self.install_provider_simulation()
        terminal = self.terminal()
        self.select_ocr(terminal)
        terminal.answer("OCR settings")  # Configured defaults
        terminal.answer("Save OCR report")
        terminal.answer("Approve this OpenRouter upload?", b"\x03")

        self.assertEqual(terminal.finish(), 2, terminal.transcript)
        self.assertIn("OCR approval declined. No page was uploaded.", terminal.transcript)
        self.assertNotIn("Traceback", terminal.transcript)
        self.assertNotIn("simulated-", terminal.transcript)
        self.assertEqual(list(self.root.glob("alpha.*")), [source])
        requests = [json.loads(line) for line in (self.root / "requests").read_text().splitlines()]
        self.assertEqual([entry["method"] for entry in requests], ["GET"])

    def select_ocr(self, terminal, pages=""):
        terminal.answer("PDFExtractor actions", b"\x1b[B\x1b[B\r")
        self.select_pdf(terminal, pages)

    def select_pdf(self, terminal, pages=""):
        terminal.answer("Select files in this directory", b"\x1b[B\r")
        terminal.answer("» ○ alpha.pdf", b" \r")
        terminal.answer("Continue with 1 selected files")
        terminal.answer("Pages (blank for all)", pages.encode() + b"\r")
        terminal.answer("Output format")
        terminal.answer("Output directory")
        terminal.answer("Output options")

    def install_provider_simulation(self):
        self.environment["PYTHONPATH"] = str(self.root)
        (self.root / "sitecustomize.py").write_text(
            OCR_CLOCK_FIXTURE + r"""
import io
import json
from pathlib import Path
import socket
import urllib.request

import httpx2

def record(entry):
    with Path("requests").open("a") as stream:
        stream.write(json.dumps(entry) + "\n")

def catalogue(request, **kwargs):
    url = request.full_url
    record({"method": "GET", "url": url})
    if "openrouter.ai" in url:
        return io.BytesIO(json.dumps({"data": [
            {
                "id": "test/local-pdf",
                "name": "Fixture PDF model",
                "architecture": {
                    "input_modalities": ["file", "text"],
                    "output_modalities": ["text"],
                },
            },
            {
                "id": "test/alternate-pdf",
                "name": "Alternate PDF model",
                "architecture": {
                    "input_modalities": ["file", "text"],
                    "output_modalities": ["text"],
                },
            },
        ]}).encode())
    if "api.deepinfra.com" in url:
        return io.BytesIO(json.dumps({"data": [{
            "id": "test/local-image",
            "metadata": {"tags": ["chat", "vision"]},
        }]}).encode())
    raise AssertionError(f"Unexpected catalogue request: {url}")

def transcribe(request):
    body = json.loads(request.content)
    entry = {
        "method": "POST", "url": str(request.url), "model": body["model"],
        "input_type": body["messages"][0]["content"][1]["type"],
    }
    record(entry)
    requests = [json.loads(line) for line in Path("requests").read_text().splitlines()]
    finish = "stop" if sum(item["method"] == "POST" for item in requests) == 1 else "length"
    advance_clock(4)
    return httpx2.Response(200, json={
        "id": "terminal-ocr-fixture", "object": "chat.completion",
        "created": 0, "model": body["model"],
        "choices": [{
            "index": 0, "finish_reason": finish,
            "message": {"role": "assistant", "content": "Simulated page content."},
        }],
    })

client_init = httpx2.Client.__init__

def simulated_client(self, *args, **kwargs):
    kwargs.update(transport=httpx2.MockTransport(transcribe), trust_env=False)
    client_init(self, *args, **kwargs)

httpx2.Client.__init__ = simulated_client

def unexpected_network(*args, **kwargs):
    raise AssertionError("Unexpected network connection")

socket.socket.connect = unexpected_network
socket.socket.connect_ex = unexpected_network
urllib.request.urlopen = catalogue
""",
            encoding="utf-8",
        )

    def test_searchable_model_preference_and_one_run_override(self):
        self.install_provider_simulation()
        source = self.pdf(self.root, "alpha")
        terminal = self.terminal()

        terminal.answer("PDFExtractor actions", b"\x1b[B" * 4 + b"\r")  # Models and preferences
        terminal.answer("OCR provider")  # OpenRouter
        terminal.answer("PDF engine")  # Native
        terminal.answer("Alternate PDF model", b"alternate\r")
        terminal.answer("Remember these OCR preferences?", b"y\r")

        self.assertEqual(terminal.finish(), 0)
        config = self.root / "config" / "pdfextractor" / "config.toml"
        preferences = {"provider": "openrouter", "model": "test/alternate-pdf", "pdf_engine": "native"}
        self.assertEqual(tomllib.loads(config.read_text()), preferences)

        run = subprocess.run(
            [self.command, "ocr", "--json", "--dry-run", "--model", "test/local-pdf", source],
            cwd=self.root, env=self.environment, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["model"], "test/local-pdf")
        self.assertEqual(tomllib.loads(config.read_text()), preferences)
        self.assertFalse((self.root / "alpha.md").exists())
        self.assertNotIn("simulated-", terminal.transcript + run.stdout + run.stderr)

    def test_ocr_menu_reports_the_same_range_as_cli_json(self):
        self.install_provider_simulation()
        source = self.pdf(self.root, "alpha")
        terminal = self.terminal()
        self.select_ocr(terminal, pages="2")
        terminal.answer("OCR settings", b"\x1b[B\r")
        terminal.answer("Save OCR report")
        terminal.answer("OpenRouter (key present)")
        terminal.answer("PDF engine")
        terminal.answer("test/local-pdf", b"local-pdf\r")
        terminal.answer("Approve this OpenRouter upload?", b"y\r")

        self.assertEqual(terminal.finish(), 0, terminal.transcript)
        final = terminal.transcript.rsplit("OpenRouter model test/local-pdf", 1)[1]
        destination = self.root / "alpha.pages-2-2.md.range"
        for detail in (
            "PDF engine native", f"alpha.pdf: completed {destination}", "Physical pages 2 of 2.",
            "1 transcribed, 0 verified blank, 0 failed, 0 unattempted.",
            "Batch documents: 1 completed, 0 partial, 0 failed, 0 skipped.", "Selected pages: 1.",
        ):
            self.assertIn(detail, final)

        (self.root / "requests").unlink()
        direct = subprocess.run(
            [self.command, "ocr", "--yes", "--json", "--provider", "openrouter", "--model", "test/local-pdf",
             "--pages", "2", "--output-dir", self.root / "direct", source],
            cwd=self.root, env=self.environment, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15, check=False,
        )
        self.assertEqual(direct.returncode, 0, direct.stderr)
        report = json.loads(direct.stdout)
        result, = report["results"]
        self.assertEqual((report["provider"], report["model"], report["parser"]["id"]),
                         ("openrouter", "test/local-pdf", "native"))
        self.assertEqual((result["input"], result["page_start"], result["page_end"], result["status"]),
                         (str(source), 2, 2, "completed"))
        self.assertEqual(result["page_counts"], {
            "transcribed": 1, "verified_blank": 0, "failed": 0, "unattempted": 0,
        })
        self.assertEqual(report["batch"]["page_counts"], result["page_counts"])
        self.assertEqual(destination.read_bytes(), Path(result["saved_destination"]).read_bytes())
        self.assertNotIn("Saved OCR report", final)
        self.assertEqual(list(self.root.rglob("*.json")), [])

    def test_ocr_menu_timing_excludes_preparation_and_includes_publication(self):
        self.install_provider_simulation()
        source = self.pdf(self.root, "alpha")
        for preparation, publication in ((0, 0), (10, 1)):
            with self.subTest(preparation=preparation, publication=publication):
                self.environment["TEST_CLOCK_DELAYS"] = json.dumps({
                    "preparation": preparation, "publication": publication,
                })
                terminal = self.terminal()
                self.select_ocr(terminal, pages="2")
                terminal.answer("OCR settings")
                terminal.answer("Save OCR report")
                terminal.answer("Approve this OpenRouter upload?", b"y\r")
                self.assertEqual(terminal.finish(), 0, terminal.transcript)
                elapsed = 4 + publication
                self.assertEqual(terminal.transcript.count(
                    f"{elapsed:.2f} seconds elapsed, {elapsed:.2f} seconds per attempted page.",
                ), 2)
                self.assertEqual(terminal.transcript.count("Transcribed words: 3. Transcribed characters: 21."), 2)
                source.with_name("alpha.pages-2-2.md.range").unlink()
                (self.root / "requests").unlink()

    def test_explicit_deepinfra_override_reports_partial_with_direct_parity(self):
        self.install_provider_simulation()
        source = self.pdf(self.root, "alpha")
        config = self.root / "config" / "pdfextractor" / "config.toml"
        config.parent.mkdir(parents=True)
        saved = 'provider = "openrouter"\nmodel = "test/local-pdf"\npdf_engine = "native"\n'
        config.write_text(saved)
        terminal = self.terminal()
        self.select_ocr(terminal)
        terminal.answer("OCR settings", b"\x1b[B\r")
        terminal.answer("Save OCR report")
        terminal.answer("DeepInfra (key present)", b"\x1b[B\r")
        terminal.answer("test/local-image", b"local-image\r")
        terminal.expect("Approve this DeepInfra upload?")
        self.assertIn("model test/local-image", terminal.transcript)
        self.assertNotIn("PDF engine", terminal.transcript)
        self.assertFalse((self.root / "alpha.md.partial").exists())
        terminal.send(b"y\r")

        self.assertEqual(terminal.finish(), 1)
        self.assertIn("Missing pages 2.", terminal.transcript)
        self.assertIn("page 2/2", terminal.transcript)
        self.assertNotIn("simulated-deepinfra-token", terminal.transcript)
        artifact = self.root / "alpha.md.partial"
        self.assertEqual(artifact.read_text(), "<!-- page: 1 -->\n\nSimulated page content.\n")
        self.assertFalse((self.root / "alpha.md").exists())
        self.assertEqual(config.read_text(), saved)

        requests = self.root / "requests"
        sent = list(map(json.loads, requests.read_text().splitlines()))
        self.assertTrue(all("api.deepinfra.com" in item["url"] for item in sent))
        self.assertEqual(
            [(item["model"], item["input_type"]) for item in sent if item["method"] == "POST"],
            [("test/local-image", "image_url"), ("test/local-image", "image_url")],
        )
        requests.unlink()
        direct_output = self.root / "direct"
        direct = subprocess.run(
            [self.command, "ocr", "--yes", "--non-interactive", "--json",
             "--provider", "deepinfra", "--model", "test/local-image",
             "--output-dir", direct_output, source],
            cwd=self.root, env=self.environment, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(direct.returncode, 1, direct.stderr)
        result, = json.loads(direct.stdout)["results"]
        self.assertEqual(result["failed_ranges"], [[2, 2]])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(artifact.read_bytes(), Path(result["partial_destination"]).read_bytes())

    def test_no_command_launches_the_menu_and_can_cancel(self):
        terminal = self.terminal()

        terminal.answer("PDFExtractor actions", b"\x03")

        self.assertEqual(terminal.finish(), 0)

    def test_no_command_in_unattended_modes_returns_usage(self):
        for label, arguments, stdio in (
            ("piped stdin", (), {"stdin": subprocess.PIPE}),
            ("redirected stdout", (), {"stdout": subprocess.PIPE}),
            ("JSON", ("--json",), {}),
            ("non-interactive", ("--non-interactive",), {}),
        ):
            with self.subTest(label=label):
                terminal = self.terminal(*arguments, **stdio)

                self.assertEqual(terminal.finish(), 2)
                self.assertNotIn("PDFExtractor actions", terminal.transcript)
                if label == "JSON":
                    self.assertEqual(json.loads(terminal.transcript)["results"], [])
                else:
                    self.assertIn("Usage:", terminal.transcript)
