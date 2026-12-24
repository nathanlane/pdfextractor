"""Exercise the OCR notebook from a fresh kernel at its Gradio boundary."""

from importlib.util import find_spec
import json
import os
from pathlib import Path
import unittest

from test_cleanup import RAW_MARKDOWN
from test_ocr import CLI, KEY, MODEL, OCRCliFixture, completion
from test_ocr_diagnostics import (
    REDACTION_ACCEPTED, REDACTION_BODY, REDACTION_FINISH, REDACTION_KEY, REDACTION_PROMPT,
    REDACTION_REJECTED, mixed_private_replies, reflected_attachment_markers,
)
from test_terminal import Terminal


NOTEBOOK = Path(__file__).resolve().parents[1] / "notebooks" / "pdf_ocr.ipynb"


@unittest.skipUnless(find_spec("gradio") and find_spec("nbclient"), "install the notebooks extra")
class OCRNotebookTests(OCRCliFixture, unittest.TestCase):
    def catalogue_environment(self, provider):
        if provider == "deepinfra":
            return {
                "TEST_CATALOGUE_URL": "https://api.deepinfra.com/v1/models?filter=with_meta",
                "TEST_CATALOGUE": json.dumps({"data": [{
                    "id": MODEL, "metadata": {"tags": ["chat", "vision"]},
                }]}),
                "DEEPINFRA_API_KEY": "dummy-deepinfra-key",
            }
        return {
            "TEST_CATALOGUE": json.dumps({"data": [{
                "id": MODEL,
                "name": "PDF Reader",
                "architecture": {"input_modalities": ["file", "text"], "output_modalities": ["text"]},
            }]}),
        }

    def run_notebook(self, checks, *, responses=None, provider="openrouter", provider_models=(),
                     openrouter_key=KEY, clock_delays=None, provider_key=None):
        from jupyter_client import AsyncKernelManager
        from nbclient import NotebookClient
        import nbformat

        self.requests.unlink(missing_ok=True)
        catalogue = self.catalogue_environment(provider)
        if provider_key is not None:
            catalogue[f"{provider.upper()}_API_KEY"] = provider_key
        entries = json.loads(catalogue["TEST_CATALOGUE"])
        entries["data"].extend(provider_models)
        catalogue["TEST_CATALOGUE"] = json.dumps(entries)
        notebook = nbformat.read(NOTEBOOK, as_version=4)
        notebook.cells.append(nbformat.v4.new_code_cell("""
from pathlib import Path
import json
import os

import httpx

client = httpx.Client(base_url=demo.local_url, timeout=20, trust_env=False)

def upload(name):
    response = client.post("/gradio_api/upload", files={"files": (name, Path(name).read_bytes())})
    response.raise_for_status()
    return {"path": response.json()[0], "orig_name": name, "meta": {"_type": "gradio.FileData"}}

def action(endpoint, *data, session="ocr-test"):
    response = client.post(f"/gradio_api/run/{endpoint}", json={"data": data, "session_hash": session})
    response.raise_for_status()
    for variable in ("OPENROUTER_API_KEY", "DEEPINFRA_API_KEY"):
        if key := os.environ.get(variable):
            assert key not in response.text
    return response.json()["data"]

def options(*files, **overrides):
    values = dict(files=list(files), pages="", output_format="md", output_dir="",
                  page_markers=True, clean=True, keep_raw=False, overwrite=False,
                  provider="", model="", pdf_engine="", prompt="", manual_key="", report_path="")
    values.update(overrides)
    return [*values.values(), None]  # Per-session approval state stays server-side.

def requests():
    path = Path(os.environ["TEST_REQUESTS"])
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

""" + checks + """
assert all(path.suffix == ".pdf" for path in Path("upload-cache").rglob("*") if path.is_file())
demo.close()
"""))
        kernel = AsyncKernelManager(kernel_name="python3")
        if os.name != "nt":
            kernel.transport = "ipc"
            kernel.ip = str(self.root / "kernel")
        NotebookClient(notebook, timeout=60, km=kernel).execute(
            cwd=self.root,
            cleanup_kc=True,
            env={
                "PATH": os.defpath,
                "HOME": str(self.root),
                "XDG_CONFIG_HOME": str(self.root / "config"),
                "GRADIO_TEMP_DIR": str(self.root / "upload-cache"),
                "GRADIO_ANALYTICS_ENABLED": "False",
                "PYTHONPATH": str(self.root),
                "TEST_ALLOW_LOOPBACK": "1",
                "TEST_REQUESTS": str(self.requests),
                "TEST_CLOCK_DELAYS": json.dumps(clock_delays),
                "TEST_RESPONSES": json.dumps(responses or [{"status": 200, "body": completion()}]),
                "OPENROUTER_API_KEY": openrouter_key,
                **catalogue,
            },
        )

    def run_ocr_menu(self, env, *, source_names, output_dir, expected_status, prompt_file):
        self.requests.unlink(missing_ok=True)
        terminal = Terminal([CLI], cwd=self.root, env={**self.cli_environment(**env), "TERM": "xterm"})
        try:
            terminal.answer("PDFExtractor actions", b"\x1b[B\x1b[B\r")
            terminal.answer("Select files in this directory", b"\x1b[B\r")
            selected = b" \x1b[B" * (len(source_names) - 1) + b" \r"
            terminal.answer(f"» ○ {source_names[0]}", selected)
            terminal.answer(f"Continue with {len(source_names)} selected files")
            terminal.answer("Pages (blank for all)")
            terminal.answer("Output format")
            terminal.answer("Output directory", str(output_dir).encode() + b"\r")
            if prompt_file:
                terminal.answer("Output options", b"\x1b[B" * 4 + b" \r")
                terminal.answer("Prompt file", prompt_file.name.encode() + b"\r")
            else:
                terminal.answer("Output options")
            terminal.answer("OCR settings")
            terminal.answer("Save OCR report", (output_dir.name + "/result.json").encode() + b"\r")
            if expected_status:
                label = {"openrouter": "OpenRouter", "deepinfra": "DeepInfra"}[env["PDFEXTRACTOR_PROVIDER"]]
                terminal.expect(f"Approve this {label} upload?")
                self.assertFalse(self.uploads())
                self.assertFalse(output_dir.exists())
                terminal.send(b"y\r")
            self.assertEqual(terminal.finish(), expected_status, terminal.transcript)
            return terminal.transcript
        finally:
            terminal.close()

    def compare_finished_reports(self, provider, *, sources, responses, clock_delays=None, skipped=False):
        # DeepInfra exercises a manually selected, unlisted model and its warning.
        model = MODEL if provider == "openrouter" else "author/manual-model"
        label = {"openrouter": "OpenRouter", "deepinfra": "DeepInfra"}[provider]
        expected_status = 0 if skipped else 1
        prompt_file = None
        if not skipped:
            prompt_file = self.root / "prompt.txt"
            prompt_file.write_text(REDACTION_PROMPT)
        key = "" if skipped else REDACTION_KEY
        self.root = self.root.resolve()
        env = {
            **self.catalogue_environment(provider),
            "PDFEXTRACTOR_PROVIDER": provider,
            "PDFEXTRACTOR_MODEL": model,
            "OPENROUTER_API_KEY": key,
            "DEEPINFRA_API_KEY": key,
            "TEST_CLOCK_DELAYS": json.dumps(clock_delays),
            "responses": responses,
        }
        source_names = [source.name for source in sources]
        expected_text = None
        expected_report = None
        for interface in ("cli_json", "cli_text", "terminal", "notebook"):
            with self.subTest(interface=interface):
                output_dir = self.root / f"{provider}-{interface}"
                destination = output_dir / "result.json"
                if skipped:
                    output_dir.mkdir()
                    for source in sources:
                        (output_dir / source.with_suffix(".md").name).write_bytes(b"prior transcription")

                if interface == "notebook":
                    endpoint = "save_local_report" if skipped else "run_ocr"
                    self.run_notebook(f"""
files = [upload(name) for name in {source_names!r}]
output_dir = Path({output_dir.name!r})
inputs = options(*files, provider={provider!r}, model={model!r}, output_dir=str(output_dir),
                 report_path=str(output_dir / "result.json"), prompt={REDACTION_PROMPT if prompt_file else ""!r})
status, *_ = action("preview_ocr", *inputs)
assert "OCR report destination" in status, status
assert not requests() and not (output_dir / "result.json").exists()
status, text, *_ = action({endpoint!r}, *inputs)
Path("notebook-status.txt").write_text(status, encoding="utf-8")
if {skipped!r}:
    assert not text, text
else:
    assert text.startswith("<!-- page: 1 -->") and {REDACTION_ACCEPTED!r} in text, text
""", responses=responses, provider=provider, provider_key=key, clock_delays=clock_delays)
                    summary = (self.root / "notebook-status.txt").read_text()
                    observed = summary
                elif interface == "terminal":
                    observed = self.run_ocr_menu(
                        env, source_names=source_names, output_dir=output_dir, expected_status=expected_status,
                        prompt_file=prompt_file,
                    )
                    start = observed.rindex(f"{label} model {model}")
                    summary = observed[start:].replace("\r\n", "\n")
                else:
                    flags = ["--json"] if interface == "cli_json" else []
                    if prompt_file:
                        flags.extend(("--yes", "--prompt-file", prompt_file))
                    run = self.run_cli(
                        "ocr", "--non-interactive", "--output-dir", output_dir, "--save-report", destination,
                        *flags, *sources, **env,
                    )
                    self.assertEqual(run.returncode, expected_status, run.stdout + run.stderr)
                    summary = run.stdout
                    observed = run.stdout + run.stderr

                saved = destination.read_text()
                self.assertEqual(list(output_dir.glob("*.json")), [destination])
                requests = self.requests.read_text().splitlines() if self.requests.exists() else []
                expected_methods = [] if skipped else ["GET", *(["POST"] * len(responses))]
                self.assertEqual([json.loads(line)["method"] for line in requests], expected_methods)
                if not skipped:
                    self.assertEqual(
                        (output_dir / "alpha.md.partial").read_bytes(),
                        f"<!-- page: 1 -->\n\n{REDACTION_ACCEPTED}\n".encode(),
                    )
                    self.assertEqual(
                        (output_dir / "beta.md").read_bytes(),
                        "<!-- page: 1 -->\n\nStudy sample — 101 participants. [1]\n".encode(),
                    )
                    for marker in (
                        REDACTION_KEY, REDACTION_ACCEPTED, REDACTION_BODY, REDACTION_FINISH, REDACTION_PROMPT,
                        REDACTION_REJECTED, *reflected_attachment_markers(self.uploads()[5]),
                    ):
                        self.assertNotIn(marker, observed)
                        self.assertNotIn(marker, saved)

                def normalize(value):
                    # The notebook reports basenames, the CLI retains the supplied
                    # path, and the menu can resolve it while browsing.
                    for source in sources:
                        value = value.replace(str(source), source.name)
                        value = value.replace(str(source.resolve()), source.name)
                    return value.replace(str(output_dir), "<output>")

                report = json.loads(normalize(saved))
                if interface == "cli_json":
                    self.assertEqual(json.loads(summary), json.loads(saved))
                    expected_report = report
                else:
                    self.assertEqual(report, expected_report)
                    if interface == "cli_text":
                        expected_text = normalize(summary).rstrip()
                        if warning := report.get("warning"):
                            self.assertIn(warning, expected_text)
                    else:
                        self.assertEqual(normalize(summary).rstrip(), expected_text)
                if skipped:
                    for source in sources:
                        self.assertEqual(
                            (output_dir / source.with_suffix(".md").name).read_bytes(), b"prior transcription",
                        )
        return expected_report

    @unittest.skipUnless(os.name == "posix", "report parity includes the POSIX terminal menu")
    def test_partial_report_text_and_saved_json_agree_across_interfaces(self):
        first = self.pdf(*[f"Page {page}" for page in range(1, 7)], name="alpha")
        second = self.pdf("Page 1", name="beta")
        for provider, cost_field in (("openrouter", "cost"), ("deepinfra", "estimated_cost")):
            with self.subTest(provider=provider):
                responses = mixed_private_replies(provider) + [{"status": 200, "body": completion()}]
                responses[0]["body"]["usage"] = {
                    "prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110, cost_field: 0.1,
                }
                responses[1]["body"]["usage"] = {"total_tokens": 15, cost_field: 0.2}
                responses[-1]["body"]["usage"] = {
                    "prompt_tokens": 20, "completion_tokens": 4, "total_tokens": 24, cost_field: 0,
                }
                for response in responses:
                    response["seconds"] = 2
                report = self.compare_finished_reports(
                    provider, sources=(first, second), responses=responses,
                    clock_delays={"preparation": 10, "publication": 1},
                )
                partial, completed = report["results"]
                self.assertEqual(partial["failed_ranges"], [[2, 6]])
                self.assertEqual(partial["failures"][0]["usage"]["cost"], "0.2")
                self.assertEqual(partial["partial_destination"], "<output>/alpha.md.partial")
                self.assertEqual(completed["saved_destination"], "<output>/beta.md")
                self.assertEqual([partial["elapsed_seconds"], completed["elapsed_seconds"]], [13, 3])
                batch = report["batch"]
                self.assertEqual(batch["document_counts"], {"completed": 1, "partial": 1, "failed": 0, "skipped": 0})
                self.assertEqual(batch["page_counts"], {
                    "transcribed": 2, "verified_blank": 0, "failed": 5, "unattempted": 0,
                })
                self.assertEqual(batch["seconds_per_attempted_page"], 16 / 7)
                self.assertEqual(batch["usage"]["submitted_pages"], 7)
                self.assertEqual(batch["usage"]["total_tokens"], {"value": 149, "reported_pages": 3, "subtotal": True})
                self.assertEqual(batch["usage"]["cost"]["value"], "0.3")
                self.assertTrue(batch["usage"]["uncertain_spend"])
                self.assertIsNone(batch["usage"]["cost_per_submitted_page"])

    @unittest.skipUnless(os.name == "posix", "report parity includes the POSIX terminal menu")
    def test_all_skipped_report_text_and_saved_json_agree_across_interfaces(self):
        source = self.pdf("Previously transcribed", name="alpha")
        report = self.compare_finished_reports("openrouter", sources=(source,), responses=[], skipped=True)
        result, = report["results"]
        self.assertEqual(result["status"], "skipped")
        for scope in (result, report["batch"]):
            self.assertEqual(scope["usage"]["submitted_pages"], 0)
            self.assertIsNone(scope["seconds_per_attempted_page"])
            self.assertIsNone(scope["usage"]["cost_per_submitted_page"])

    def test_report_destination_is_bound_to_preview_and_outside_the_upload_cache(self):
        self.pdf("FIRST SYNTHETIC PAGE")
        self.run_notebook("""
source = upload("study.pdf")
original = options(source, model="author/pdf-reader", report_path=" reports/original.json")
changed = options(source, model="author/pdf-reader", report_path=" reports/changed.json")
status, *_ = action("preview_ocr", *options(source, report_path=17))
assert "Preflight rejected" in status and "fresh .json path" in status, status
for report_path in ("upload-cache/report.json", "UPLOAD-CACHE/REPORT.json"):
    status, *_ = action("preview_ocr", *options(source, report_path=report_path))
    assert "Preflight rejected" in status and "upload cache" in status, status
status, *_ = action("preview_ocr", *original)
assert str(Path(" reports/original.json").resolve()) in status, status
assert not requests() and not Path(" reports").exists()
status, *_ = action("run_ocr", *changed)
assert "changed" in status.lower() and not requests() and not Path(" reports").exists(), status
status, *_ = action("run_ocr", *original)
assert "preview" in status.lower() and not requests(), status

status, *_ = action("preview_ocr", *changed)
assert str(Path(" reports/changed.json").resolve()) in status, status
assert not requests() and not Path(" reports").exists()
status, *_ = action("save_local_report", *changed)
assert "Approve and transcribe" in status and not requests(), status
status, *_ = action("run_ocr", *changed)
assert "Saved OCR report" in status and "completed" in status, status
destination, = Path(" reports").glob("*.json")
assert destination.name == "changed.json"
report = json.loads(destination.read_text())
assert report["report_destination"] == str(destination.resolve())
assert report["results"][0]["status"] == "completed"
assert [request["method"] for request in requests()] == ["GET", "POST"]

omitted = options(source, model="author/pdf-reader", output_dir=" omitted", report_path=" ")
action("preview_ocr", *omitted)
status, *_ = action("run_ocr", *omitted)
assert "completed" in status and "Saved OCR report" not in status, status
assert list(Path(" reports").glob("*.json")) == [destination]
assert (Path(" omitted") / "study.md").is_file() and not Path("omitted").exists()
assert not list(Path(" omitted").glob("*.json"))
""", responses=[{"status": 200, "body": completion()}] * 2)

    @unittest.skipUnless(os.name == "posix", "requires directory symlinks")
    def test_redirected_output_folder_requires_a_new_preview(self):
        self.pdf("FIRST SYNTHETIC PAGE")
        self.run_notebook("""
source = upload("study.pdf")
original, redirected, link = Path("original"), Path("redirected"), Path("output-link")
original.mkdir()
redirected.mkdir()
link.symlink_to(original, target_is_directory=True)
inputs = options(source, model="author/pdf-reader", output_dir=str(link))
status, *_ = action("preview_ocr", *inputs)
assert not requests(), status

link.unlink()
link.symlink_to(redirected, target_is_directory=True)
rejected, *_ = action("run_ocr", *inputs)
assert "changed" in rejected.lower() and not requests(), (rejected, [request["method"] for request in requests()])
assert str(original.resolve() / "study.md") in status, status
assert not list(original.iterdir()) and not list(redirected.iterdir())

status, *_ = action("preview_ocr", *inputs)
assert str(redirected.resolve() / "study.md") in status, status
status, *_ = action("run_ocr", *inputs)
assert "completed" in status and (redirected / "study.md").is_file(), status
assert not list(original.iterdir())
assert [request["method"] for request in requests()] == ["GET", "POST"]
""")

    def test_all_skipped_report_has_a_local_action_without_a_key(self):
        self.pdf("FIRST SYNTHETIC PAGE")
        self.run_notebook("""
source = upload("study.pdf")
prior = Path("pdfextractor_output/study.md")
prior.parent.mkdir()
prior.write_bytes(b"Keep this transcription")

def click_local_action(endpoint, *inputs):
    result = action(endpoint, *inputs)
    dependencies = client.get("/config").json()["dependencies"]
    event, = [event for event in dependencies if event["api_name"] == endpoint]
    follow_up, = [entry for entry in dependencies if entry["trigger_after"] == event["id"]]
    response = client.post("/gradio_api/run/browser", json={
        "fn_index": follow_up["id"], "data": [None], "session_hash": "ocr-test",
    })
    response.raise_for_status()
    button, = response.json()["data"]
    assert button["visible"] is False, button
    return result

original = options(source, report_path="reports/original.json")
changed = options(source, report_path="reports/skipped.json")
status, *_, button = action("preview_ocr", *original)
assert "Save skipped report" in status and "skipped" in status, status
assert button["value"] == "Save skipped report" and button["visible"], button
assert str(Path("reports/original.json").resolve()) in status, status
assert not requests() and not Path("reports").exists()
status, *_ = click_local_action("save_local_report", *changed)
assert "changed" in status.lower() and not Path("reports").exists(), status

action("preview_ocr", *changed)
status, _, _ = click_local_action("decline_ocr", None)
assert "declined" in status.lower()
status, *_ = action("save_local_report", *changed)
assert "preview" in status.lower() and not Path("reports").exists(), status

action("preview_ocr", *changed)
status, *_ = action("run_ocr", *changed)
assert "Save skipped report" in status and not requests() and not Path("reports").exists(), status
status, text, _ = click_local_action("save_local_report", *changed)
assert "Saved OCR report" in status and "1 skipped" in status and not text, status
destination, = Path("reports").glob("*.json")
assert destination.name == "skipped.json"
report = json.loads(destination.read_text())
assert report["results"][0]["status"] == "skipped" and report["batch"]["document_counts"]["skipped"] == 1
status, *_ = action("save_local_report", *changed)
assert "preview" in status.lower() and list(Path("reports").glob("*.json")) == [destination], status
assert not requests() and prior.read_bytes() == b"Keep this transcription"
""", openrouter_key="")

    def test_report_can_be_saved_locally_for_unreadable_and_skipped_uploads(self):
        self.pdf("EXISTING SYNTHETIC PAGE")
        (self.root / "broken.pdf").write_text("Unreadable synthetic PDF")
        self.run_notebook("""
broken = upload("broken.pdf")
existing = upload("study.pdf")
prior = Path("pdfextractor_output/study.md")
prior.parent.mkdir()
prior.write_bytes(b"Keep this transcription")
for sources, statuses in (([broken], ["failed"]), ([broken, existing], ["failed", "skipped"])):
    destination = Path(f"local-{len(sources)}.json")
    selected = options(*sources, report_path=str(destination))
    status, *_, button = action("preview_ocr", *selected)
    assert "Save report" in status and str(destination.resolve()) in status, status
    assert button["value"] == "Save report" and button["visible"], button
    assert not requests() and not destination.exists()
    status, text, *_ = action("save_local_report", *selected)
    assert "Saved OCR report" in status and "1 failed" in status and not text, status
    report = json.loads(destination.read_text())
    assert [result["status"] for result in report["results"]] == statuses, report
    assert report["batch"]["usage"]["submitted_pages"] == 0, report
assert not requests() and prior.read_bytes() == b"Keep this transcription"

changed = options(broken, existing, report_path="changed.json")
action("preview_ocr", *changed)
prior.unlink()
status, *_ = action("save_local_report", *changed)
assert "changed" in status.lower() and not requests() and not Path("changed.json").exists(), status
""", openrouter_key="")

    def test_report_write_failure_keeps_gradio_transcription_available(self):
        self.pdf("SYNTHETIC PAGE")
        self.run_notebook("""
source = upload("study.pdf")
destination = Path("competing.json")
selected = options(source, report_path=str(destination), model="author/pdf-reader", overwrite=True)
status, *_ = action("preview_ocr", *selected)
assert str(destination.resolve()) in status and not requests() and not destination.exists(), status
os.environ["TEST_COMPETING_OUTPUT"] = str(destination.resolve())
status, text, *_ = action("run_ocr", *selected)
assert "Could not save OCR report" in status and "1 completed" in status, status
assert destination.read_bytes() == b"Competing publication"
assert text and Path("pdfextractor_output/study.md").read_bytes() == text.encode()
assert [request["method"] for request in requests()] == ["GET", "POST"]
""")

    def test_preview_decline_and_explicit_approval_use_the_original_upload_name(self):
        pdf = self.pdf("PRIVATE FIRST", "AUTHORIZED PAGE", "PRIVATE THIRD", name="Study ! 2026")
        cli = self.run_cli(
            "ocr", "--yes", "--model", MODEL, "--pages", "2", "--output-dir", self.root / "cli", pdf,
            **self.catalogue_environment("openrouter"),
        )
        self.assertEqual(cli.returncode, 0, cli.stderr)
        expected = (
            f"OpenRouter model {MODEL}, PDF engine native.",
            f"{pdf.name}: completed {self.root / 'pdfextractor_output' / 'Study ! 2026.pages-2-2.md.range'}",
            "Physical pages 2 of 3.",
            "1 transcribed, 0 verified blank, 0 failed, 0 unattempted.",
            "Batch documents: 1 completed, 0 partial, 0 failed, 0 skipped.",
            "Selected pages: 1.",
        )
        cli_status = cli.stdout.replace(str(pdf), pdf.name).replace(
            str(self.root / "cli"), str(self.root / "pdfextractor_output"),
        )
        for detail in expected:
            self.assertIn(detail, cli_status)
        self.run_notebook("""
source = upload("Study ! 2026.pdf")
inputs = options(source, pages="2", model="author/pdf-reader")
destination = Path("pdfextractor_output/Study ! 2026.pages-2-2.md.range").resolve()
browser = client.get("/config").json()
password, = [c for c in browser["components"] if c["props"].get("type") == "password"]
assert not password["props"].get("value"), password
assert os.environ["OPENROUTER_API_KEY"] not in json.dumps(browser)

for malformed in ({}, {"path": 7}, {**source, "orig_name": 7}):
    status, text, *_ = preview_uploads(*options(malformed)[:-1], OCRSession())
    assert "Preflight rejected" in status and "upload" in status.lower() and not text, status
assert not requests() and not destination.parent.exists()

status, *_ = action("preview_ocr", *options(source, pages="2"), session="fresh-profile")
assert "OpenRouter model google/gemini-4-hydrogen, PDF engine native" in status, status
assert not requests() and not destination.parent.exists()

status, *_ = action("run_ocr", *inputs)
assert "preview" in status.lower(), status
status, *_ = action("preview_ocr", *inputs)
assert "OpenRouter" in status and "native" in status and "Model input and output token charges apply" in status
assert "Pages 2–2 of 3" in status and str(destination) in status, status
assert "compatibility unverified" in status and "List compatible models" in status, status
assert not requests() and not destination.parent.exists()
status, *_ = action("decline_ocr", None)
assert "declined" in status.lower(), status
status, *_ = action("run_ocr", *inputs)
assert not requests() and not destination.parent.exists()

action("preview_ocr", *inputs)
status, text, *_ = action("run_ocr", *inputs)
assert "completed" in status and str(destination) in status, status
for detail in """ + repr(expected) + """:
    assert detail in status, status
assert text == "<!-- page: 2 -->\\n\\nStudy sample — 101 participants. [1]\\n", text
assert destination.read_bytes() == text.encode()
get, post = requests()
assert get["method"] == "GET" and post["method"] == "POST"

from base64 import b64decode
import pymupdf

attachment = post["body"]["messages"][0]["content"][1]
payload = b64decode(attachment["file"]["file_data"].split(",", 1)[1])
with pymupdf.open(stream=payload, filetype="pdf") as sent:
    assert len(sent) == 1 and sent[0].get_text().strip() == "AUTHORIZED PAGE"
""")

    def test_gradio_timing_excludes_preparation_and_includes_publication(self):
        self.pdf("SYNTHETIC SAMPLE")
        responses = [{"status": 200, "body": completion("Head\n猫 — | 42 |\nEnd"), "seconds": 4}]
        for preparation, publication in ((0, 0), (10, 1)):
            with self.subTest(preparation=preparation, publication=publication):
                elapsed = 4 + publication
                self.run_notebook(f"""
inputs = options(upload("study.pdf"), model="author/pdf-reader", output_dir="out-{publication}")
status, *_ = action("preview_ocr", *inputs)
assert "seconds elapsed" not in status and not requests(), status
status, text, *_ = action("run_ocr", *inputs)
assert status.count("Transcribed words: 4. Transcribed characters: 13.") == 2, status
assert status.count("{elapsed:.2f} seconds elapsed, {elapsed:.2f} seconds per attempted page.") == 2, status
assert "seconds elapsed" not in text and "Transcribed words:" not in text, text
""", responses=responses, clock_delays={"preparation": preparation, "publication": publication})

    def test_manual_key_stays_ephemeral_and_approval_is_bound_to_the_session_and_options(self):
        self.pdf("FIRST TEST PAGE", "SECOND TEST PAGE")
        self.pdf("OTHER TEST PAGE", name="other")
        self.run_notebook("""
source = upload("study.pdf")
other = upload("other.pdf")
secret = "dummy-manual-only"
inputs = options(source, model="author/pdf-reader", manual_key=secret)
action("preview_ocr", *inputs)
snapshot = client.get("/gradio_api/deep_link", params={"session_hash": "ocr-test"})
assert snapshot.status_code == 404, "Session snapshots must not write manual keys to disk."
assert secret not in client.get("/config").text

status, *_ = action("run_ocr", *inputs, session="another-browser")
assert "preview" in status.lower() and not requests(), status
status, *_ = action("run_ocr", *options(source, model="author/pdf-reader", manual_key=secret, pages="2"))
assert "changed" in status.lower() and not requests(), status
action("preview_ocr", *inputs)
status, *_ = action("run_ocr", *options(other, model="author/pdf-reader", manual_key=secret))
assert "changed" in status.lower() and not requests(), status

action("preview_ocr", *inputs)
status, *_ = action("run_ocr", *options(source, model="author/pdf-reader",
                                      manual_key=secret, prompt="A different OCR prompt"))
assert "changed" in status.lower() and not requests(), status
assert not Path("pdfextractor_output").exists()

approved = options(source, model="author/pdf-reader", manual_key=secret, pages="2")
status, visible_prompt, *_ = action("preview_ocr", *approved)
assert secret not in status + visible_prompt
status, text, key_update = action("run_ocr", *approved)
assert "completed" in status and key_update["value"] == "", (status, key_update)
assert secret not in status + text
assert requests()[-1]["authorization"] == f"Bearer {secret}"

with_session_default = options(source, model="author/pdf-reader", pages="2", output_dir="another")
action("preview_ocr", *with_session_default, session="new-visit")
status, *_ = action("run_ocr", *with_session_default, session="new-visit")
assert "completed" in status and requests()[-1]["authorization"] == f"Bearer {os.environ['OPENROUTER_API_KEY']}"
""", responses=[{"status": 200, "body": completion()}] * 2)

    def test_both_providers_match_cli_cleanup_bypass_and_raw_fidelity(self):
        pdf = self.pdf("FIRST PAGE", "SECOND PAGE", name="Perú estimates")
        first, second = RAW_MARKDOWN.removeprefix("<!-- page: 1 -->\r\n\r\n").split(
            "\r\n\r\n<!-- page: 2 -->\r\r",
        )
        responses = [{"status": 200, "body": completion(text)} for text in (first, second)]
        raw = f"<!-- page: 1 -->\n\n{first}\n\n<!-- page: 2 -->\n\n{second}"
        cleaned = raw.replace("\r\n", "\n").replace("cafÃ©", "café") + "\n"

        for provider in ("openrouter", "deepinfra"):
            with self.subTest(provider=provider):
                for folder, flags, expected in (
                    ("default", (), cleaned),
                    ("raw", ("--keep-raw",), cleaned),
                    ("bypass", ("--no-clean", "--keep-raw"), raw),
                ):
                    destination = f"{provider}-{folder}"
                    run = self.ocr(
                        "--yes", "--non-interactive", "--provider", provider,
                        "--output-dir", destination, *flags, pdf,
                        responses=responses, **self.catalogue_environment(provider),
                    )
                    self.assertEqual(run.returncode, 0, run.stderr)
                    [result] = json.loads(run.stdout)["results"]
                    self.assertEqual(result["status"], "completed")
                    final = self.root / destination / "Perú estimates.md"
                    self.assertEqual(final.read_bytes(), expected.encode())
                    if flags:
                        self.assertEqual(final.with_suffix(".md.raw").read_bytes(), raw.encode())

                self.run_notebook(f"""
source = upload("Perú estimates.pdf")
provider = {provider!r}
choices, catalogue_status = action("ocr_models", provider, "author/pdf-reader", "", "")
assert "compatible" in catalogue_status and ["author/pdf-reader (live)", "author/pdf-reader"] in choices["choices"]
for folder, clean, keep_raw in [("default", True, False), ("raw", True, True), ("bypass", False, True)]:
    destination = Path(f"notebook-{{provider}}-{{folder}}") / "Perú estimates.md"
    cli = Path(f"{{provider}}-{{folder}}") / destination.name
    selected = options(source, provider=provider, model="author/pdf-reader", output_dir=str(destination.parent),
                       clean=clean, keep_raw=keep_raw)
    preview, prompt, *_ = action("preview_ocr", *selected)
    assert str(destination.resolve()) in preview and "Preserve the original wording" in prompt, preview
    assert "native" in preview if provider == "openrouter" else "PDF engine" not in preview
    status, text, *_ = action("run_ocr", *selected)
    assert "completed" in status and destination.read_bytes() == cli.read_bytes() == text.encode(), status
    assert list(destination.parent.glob("*.md")) == [destination]
    if keep_raw:
        raw = destination.with_suffix(".md.raw")
        assert raw.read_bytes() == cli.with_suffix(".md.raw").read_bytes() == {raw.encode()!r}
    else:
        assert not list(destination.parent.glob("*.raw"))
posts = [request for request in requests() if request["method"] == "POST"]
assert len(posts) == 6
for request in posts:
    body = request["body"]
    _, attachment = body["messages"][0]["content"]
    assert (body["temperature"], body["max_tokens"]) == (0, 65_536)
    if provider == "openrouter":
        assert attachment["type"] == "file" and body["plugins"][0]["pdf"]["engine"] == "native"
    else:
        assert attachment["image_url"]["url"].startswith("data:image/png;base64,")
        assert not ("plugins" in body or "provider" in body)
""", responses=responses * 3, provider=provider)

    def test_shared_destination_skip_model_rejection_recovery_and_all_failed(self):
        pdf = self.pdf("FIRST PAGE TEXT", "SECOND PAGE TEXT", "THIRD PAGE TEXT")
        extracted = self.run_cli(
            "extract", "--non-interactive", "--output-dir", "pdfextractor_output", pdf,
        )
        self.assertEqual(extracted.returncode, 0, extracted.stderr)
        success = {"status": 200, "body": completion("Transcribed page")}
        failure = {"status": 200, "body": completion("Filtered text", finish_reason="length")}
        self.run_notebook("""
source = upload("study.pdf")
destination = Path("pdfextractor_output/study.md")
previous = destination.read_bytes()
selected = options(source, model="author/pdf-reader")
status, *_ = action("preview_ocr", *selected)
assert "skipped" in status and str(destination.resolve()) in status
action("run_ocr", *selected)
assert not requests() and destination.read_bytes() == previous
wrong = options(source, model="author/text-model", overwrite=True)
choices, catalogue_status = action("ocr_models", "", "author/text-model", "native", "")
assert "does not declare file input" in catalogue_status and "text-model" not in str(choices)
action("preview_ocr", *wrong)
status, *_ = action("run_ocr", *wrong)
assert "does not declare file input" in status and destination.read_bytes() == previous
assert all(request["method"] == "GET" for request in requests())

selected = options(source, model="author/pdf-reader", overwrite=True, keep_raw=True)
action("preview_ocr", *selected)
status, text, *_ = action("run_ocr", *selected)
partial_path = destination.with_suffix(".md.partial")
raw_partial_path = destination.with_suffix(".md.raw.partial")
assert "partial" in status and "Missing pages 2" in status and partial_path.exists(), status
assert text == "<!-- page: 1 -->\\n\\nTranscribed page\\n\\n<!-- page: 3 -->\\n\\nTranscribed page\\n"
assert destination.read_bytes() == previous and "Filtered text" not in text
assert partial_path.read_bytes() == text.encode() and raw_partial_path.read_text() == text.rstrip("\\n")

action("preview_ocr", *selected)
status, text, *_ = action("run_ocr", *selected)
assert "completed" in status and not partial_path.exists() and not raw_partial_path.exists(), status
assert "<!-- page: 2 -->" in text and text.encode() == destination.read_bytes()

selected = options(source, model="author/pdf-reader", output_dir="all-failed")
action("preview_ocr", *selected)
status, text, *_ = action("run_ocr", *selected)
assert "failed" in status and "Missing pages 1-3" in status and not text, status
assert not Path("all-failed").exists()
assert [entry["method"] for entry in requests()].count("POST") == 9
""", responses=[success, failure, success, *[success] * 3, *[failure] * 3],
            provider_models=[{
                "id": "author/text-model",
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            }])

    def test_cancellation_after_a_successful_page_stops_following_pages_and_documents(self):
        self.pdf("FIRST DOCUMENT", name="done")
        self.pdf("FIRST PAGE", "SECOND PAGE", "THIRD PAGE", name="unfinished")
        self.pdf("THIRD DOCUMENT", name="untouched")
        destination = self.root / "pdfextractor_output"
        destination.mkdir()
        (destination / "unfinished.md").write_bytes(b"Previous complete text\r\n")
        responses = [
            {"status": 200, "body": completion("Complete first document")},
            {"status": 200, "body": completion("The retained first page")},
            {"status": 503, "body": {"error": {"message": "Temporarily unavailable"}},
             "wait_for_file": "release-provider"},
            {"status": 200, "body": completion("A retry should not be sent after cancellation")},
        ]
        self.run_notebook("""
from time import monotonic, sleep

selected = options(upload("done.pdf"), upload("unfinished.pdf"), upload("untouched.pdf"),
                   model="author/pdf-reader", overwrite=True)
action("preview_ocr", *selected)
run, = [entry for entry in client.get("/config").json()["dependencies"]
        if entry["api_name"] == "run_ocr"]
queued = client.post("/gradio_api/queue/join", json={
    "data": selected, "session_hash": "ocr-test", "fn_index": run["id"],
})
queued.raise_for_status()
cancellation_acknowledged = False
try:
    with client.stream("GET", "/gradio_api/queue/data", params={"session_hash": "ocr-test"}) as stream:
        stream.raise_for_status()
        for line in stream.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line.removeprefix("data: "))
            if event["msg"] == "progress" and "unfinished.pdf page 2/3" in str(event):
                deadline = monotonic() + 5
                while [entry["method"] for entry in requests()].count("POST") < 3:
                    assert monotonic() < deadline, "The simulated provider did not receive page 2."
                    sleep(0.02)
                message, = action("cancel_ocr", None)
                assert "Cancellation requested" in message, message
                cancellation_acknowledged = True
                Path("release-provider").touch()
            if event["msg"] == "process_completed":
                assert event["success"], event
                status, text, *_ = event["output"]["data"]
                break
finally:
    Path("release-provider").touch()
assert cancellation_acknowledged, "No page progress arrived before the simulated response timed out."
assert "done.pdf: completed" in status
assert "unfinished.pdf: partial" in status and "Missing pages 2-3" in status
assert "untouched.pdf: failed" in status, status
untouched = status.split("untouched.pdf: failed", 1)[1]
assert "Unattempted pages 1: OCR cancelled by user." in untouched, status
assert untouched.count("OCR cancelled by user.") == 1, status
folder = Path("pdfextractor_output")
assert (folder / "done.md").read_text() == "<!-- page: 1 -->\\n\\nComplete first document\\n"
assert (folder / "unfinished.md").read_bytes() == b"Previous complete text\\r\\n"
assert (folder / "unfinished.md.partial").read_text() == "<!-- page: 1 -->\\n\\nThe retained first page\\n"
assert not (folder / "untouched.md").exists() and not (folder / "untouched.md.partial").exists()
assert [entry["method"] for entry in requests()].count("POST") == 3
""", responses=responses)
