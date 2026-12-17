"""Check the optional conversion notebook through its Gradio upload and actions."""

from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sysconfig
import tempfile
import unittest

import pymupdf


NOTEBOOK = Path(__file__).resolve().parents[1] / "notebooks" / "pdf_to_markdown.ipynb"
BODY = "The 2026 estimates include a negative value and a positive comparison."


@unittest.skipUnless(find_spec("gradio") and find_spec("nbclient"), "install the notebooks extra")
class ConversionNotebookTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write_pdf(self, name, *pages):
        with pymupdf.open() as document:
            for text in pages:
                page = document.new_page()
                if isinstance(text, bytes):
                    page.insert_image(page.rect, stream=text)
                else:
                    page.insert_text((72, 150), text)
            document.save(self.root / name)

    def run_notebook(self, checks):
        from jupyter_client import AsyncKernelManager
        from nbclient import NotebookClient
        import nbformat

        notebook = nbformat.read(NOTEBOOK, as_version=4)
        notebook.cells.insert(0, nbformat.v4.new_code_cell('''
import sys

external_connections = []

def deny_external_network(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple):
        host = args[1][0]
    elif event == "socket.getaddrinfo":
        host = args[0]
    else:
        return
    if host not in {"127.0.0.1", "::1", "localhost", None}:
        external_connections.append(host)
        raise AssertionError(f"External network connection attempted: {host}")

sys.addaudithook(deny_external_network)
'''))
        notebook.cells.append(nbformat.v4.new_code_cell('''
from pathlib import Path
import httpx

cache = Path("upload-cache").resolve()
with httpx.Client(base_url=demo.local_url, timeout=20) as client:
    def upload(name):
        response = client.post("/gradio_api/upload", files={"files": (name, Path(name).read_bytes())})
        response.raise_for_status()
        return {"path": response.json()[0], "orig_name": name, "meta": {"_type": "gradio.FileData"}}

    def action(endpoint, file, **overrides):
        options = dict(pages="", output_format="md", output_dir="", page_markers=True,
                       clean=True, keep_raw=False, overwrite=False, tables=True,
                       strategy="", ignore_graphics=False, strip_headers_footers=False)
        options.update(overrides)
        response = client.post(f"/gradio_api/run/{endpoint}", json={"data": [file, *options.values()]})
        response.raise_for_status()
        return response.json()["data"]
''' + checks + '''
    assert all(path.suffix == ".pdf" for path in cache.rglob("*") if path.is_file())
demo.close()
assert not external_connections, external_connections
'''))
        kernel = AsyncKernelManager(kernel_name="python3")
        if os.name != "nt":
            kernel.transport = "ipc"
            kernel.ip = str(self.root / "kernel")
        NotebookClient(notebook, timeout=30, km=kernel).execute(
            cwd=self.root,
            cleanup_kc=True,
            env={
                "PATH": os.defpath,
                "HOME": str(self.root),
                "USERPROFILE": str(self.root),
                "XDG_CONFIG_HOME": str(self.root / "config"),
                "GRADIO_TEMP_DIR": str(self.root / "upload-cache"),
                "GRADIO_ANALYTICS_ENABLED": "False",
            },
        )

    def cli_extract(self, name, *flags, returncode=0):
        command = Path(sysconfig.get_path("scripts")) / (
            "pdfextractor.exe" if os.name == "nt" else "pdfextractor"
        )
        run = subprocess.run(
            [command, "extract", "--non-interactive", "--json", "--output-dir", "cli", *flags, name],
            cwd=self.root, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            env={"PATH": os.defpath, "HOME": str(self.root), "NO_COLOR": "1"},
        )
        self.assertEqual(run.returncode, returncode, run.stderr)
        [result] = json.loads(run.stdout)["results"]
        return result

    def test_upload_preview_conversion_and_repeat_use_original_name_and_default_folder(self):
        self.write_pdf("Study ! 2026.pdf", BODY)
        self.assertEqual(self.cli_extract("Study ! 2026.pdf")["status"], "completed")
        self.run_notebook('''
    pdf = upload("Study ! 2026.pdf")
    assert Path(pdf["path"]).name != pdf["orig_name"], pdf
    destination = Path("pdfextractor_output/Study ! 2026.md").resolve()
    status, text = action("preview_extraction", pdf, output_dir=" ")
    assert "planned" in status and str(destination) in status and not text, status
    for malformed in ({}, {"path": 7}, {**pdf, "orig_name": 7}):
        status, text = convert_upload(
            malformed, "", "md", "", True, True, False, False, True, "", False, False,
            dry_run=True,
        )
        assert "Preflight rejected" in status and "upload" in status.lower() and not text, status
    assert not destination.parent.exists()

    status, text = action("extract", pdf)
    assert "completed" in status and str(destination) in status, status
    assert "<!-- page: 1 -->" in text and "The 2026 estimates" in text
    assert destination.read_bytes() == text.encode("utf-8")
    assert destination.read_bytes() == Path("cli/Study ! 2026.md").read_bytes()
    status, text = action("extract", pdf, output_dir=str(cache))
    assert "outside the upload cache" in status and not text, status

    destination.write_bytes(b"Earlier result\\r\\n")
    status, text = action("extract", upload("Study ! 2026.pdf"))
    assert "skipped" in status and str(destination) in status and not text, status
    assert destination.read_bytes() == b"Earlier result\\r\\n"
''')

    def test_home_and_literal_tilde_notebook_folders_preview_their_own_destinations(self):
        self.write_pdf("Étude.pdf", BODY)
        self.run_notebook('''
    pdf = upload("Étude.pdf")
    folders = [
        (" saved papers", Path.cwd() / " saved papers"),
        ("./~/saved papers", Path.cwd() / "~" / "saved papers"),
    ]
    if sys.platform != "win32":
        folders.append(("~/saved papers ", Path.home() / "saved papers "))
    for option, folder in folders:
        destination = folder / "Étude.md"
        status, text = action("preview_extraction", pdf, output_dir=option)
        assert "planned" in status and str(destination) in status and not text, status
        assert not destination.exists(), destination
        status, text = action("extract", pdf, output_dir=option)
        assert "completed" in status and str(destination) in status, status
        assert destination.read_bytes() == text.encode("utf-8")

    for forbidden in ("../escaped.pdf", r"nested\\escaped.pdf"):
        status, text = convert_upload(
            {**pdf, "orig_name": forbidden}, "", "md", "~/new folder",
            True, True, False, False, True, "", False, False, dry_run=False,
        )
        assert "without a directory" in status and not text, status
        assert not Path("new folder").exists()

    _, text = action("extract", pdf, output_dir="~/upload-cache/results")
    assert not text and not (cache / "results").exists()
''')

    @unittest.skipUnless(os.name == "posix", "requires directory symlinks")
    def test_preflight_rejects_file_and_dangling_directory_ancestors(self):
        self.write_pdf("study.pdf", BODY)
        self.run_notebook('''
    pdf = upload("study.pdf")
    blocked = Path("blocked")
    blocked.write_bytes(b"existing file")
    missing = Path("missing")
    link = Path("dangling")
    link.symlink_to(missing, target_is_directory=True)
    for ancestor in (blocked, link):
        status, text = action("extract", pdf, output_dir=str(ancestor / "results"))
        assert "Preflight rejected" in status and "writable local folder" in status, status
        assert not text, status
    assert blocked.read_bytes() == b"existing file" and not missing.exists()
''')

    def test_layout_range_cleanup_and_failed_replacement_match_cli(self):
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((72, 150), "Words visible only in the scanned page image.")
            scan = page.get_pixmap().tobytes("png")
        self.write_pdf("scan.pdf", scan)
        with pymupdf.open() as document:
            document.new_page().insert_text((72, 150), "Outside the selected range.")
            page = document.new_page()
            page.insert_text((72, 25), "Research Quarterly header")
            page.insert_text((72, 78), "Measures and methods")
            for y in (150, 180, 210):
                page.draw_line((72, y), (272, y))
            for x in (72, 172, 272):
                page.draw_line((x, 150), (x, 210))
            for y, left, right in ((168, "Country", "Estimate"), (198, "Peru", "-12.3")):
                page.insert_text((82, y), left)
                page.insert_text((182, y), right)
            page.insert_text((72, 380), BODY)
            page.insert_text((72, 430), "The cafÃ© estimate was checked twice.")
            page.insert_text((72, 760), "Publication footer copyright 2026")
            page = document.new_page()
            page.insert_image(page.rect, stream=scan)
            document.save(self.root / "mixed.pdf")

        result = self.cli_extract(
            "mixed.pdf", "--pages", "2-3", "--format", "txt", "--table-strategy", "lines",
            "--strip-headers-footers", "--no-page-markers", "--keep-raw",
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["empty_pages"], [3])
        self.assertEqual(self.cli_extract("scan.pdf", returncode=1)["status"], "failed")
        self.run_notebook('''
    mixed = upload("mixed.pdf")
    options = dict(pages="2-3", output_format="txt", output_dir="chosen-folder",
                   strategy="lines", strip_headers_footers=True, page_markers=False, keep_raw=True)
    name = "mixed.pages-2-3.txt.range"
    destination = Path("chosen-folder") / name
    raw = destination.with_name(name + ".raw")
    status, text = action("preview_extraction", mixed, **options)
    assert "Pages 2–3 of 3" in status and str(destination.resolve()) in status, status
    assert str(raw.resolve()) in status and not destination.parent.exists()

    status, text = action("extract", mixed, **options)
    assert "completed" in status and "Page 3 has no embedded text" in status, status
    assert destination.read_bytes() == Path("cli", name).read_bytes() == text.encode("utf-8")
    assert raw.read_bytes() == Path("cli", raw.name).read_bytes()
    assert "Peru\\t-12.3" in text and "café" in text, text
    assert all(term not in text for term in ("Research Quarterly", "Publication footer", "Outside the selected", "<!-- page:")), text
    assert b"caf\\xc3\\x83\\xc2\\xa9" in raw.read_bytes()

    status, text = action("preview_extraction", mixed, **options, overwrite=True)
    assert "planned (replacement)" in status and "Raw output (replacement)" in status, status
    status, text = action("extract", mixed, **options, overwrite=True, clean=False, ignore_graphics=True)
    assert "completed" in status and "cafÃ©" in text and "Peru\\t-12.3" not in text, status
    assert destination.read_bytes() == raw.read_bytes() == text.encode("utf-8")

    scan = upload("scan.pdf")
    destination = Path("pdfextractor_output/scan.md")
    status, text = action("extract", scan)
    assert "failed" in status and "No usable embedded text" in status and "Consider OCR" in status, status
    assert not text and not destination.exists()
    destination.parent.mkdir()
    destination.write_bytes(b"Previous complete result\\r\\n")
    status, text = action("extract", scan, overwrite=True)
    assert "failed" in status and not text, status
    assert destination.read_bytes() == b"Previous complete result\\r\\n"
''')
