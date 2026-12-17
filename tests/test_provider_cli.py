from itertools import product
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CLI_NAME = "pdfextractor.exe" if os.name == "nt" else "pdfextractor"


class ProviderCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inputs = self.root / "papers" / "selected"
        self.inputs.mkdir(parents=True)
        self.config = self.root / "config" / "pdfextractor"
        self.config.mkdir(parents=True)
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        self.checkout = self.root / "test-source"
        self.package_path = self.checkout / "src"
        shutil.copytree(PROJECT_ROOT / "src" / "pdfextractor", self.package_path / "pdfextractor")
        self.requests = self.root / "requests.jsonl"
        self.transport = self.root / "transport"
        self.transport.mkdir()
        (self.transport / "sitecustomize.py").write_text(
            """
import io
import json
import os
from pathlib import Path
import socket
import urllib.request
from urllib.error import HTTPError

def catalogue(request, **kwargs):
    with Path(os.environ["TEST_REQUESTS"]).open("a") as requests:
        requests.write(json.dumps({
            "url": request.full_url,
            "authorization": request.get_header("Authorization"),
        }) + "\\n")
    if "TEST_CATALOGUE" not in os.environ:
        raise AssertionError("Unexpected provider request")
    body = os.environ["TEST_CATALOGUE"].encode()
    if os.environ.get("TEST_STATUS") == "503":
        raise HTTPError(request.full_url, 503, "fixture outage", {}, io.BytesIO(body))
    return io.BytesIO(body)

def unexpected_network(*args, **kwargs):
    raise AssertionError("Unexpected network connection")

socket.socket.connect = unexpected_network
socket.socket.connect_ex = unexpected_network
urllib.request.urlopen = catalogue
""",
            encoding="utf-8",
        )

    def run_cli(self, *args, extra_env=None, executable=None, package_path=None, encoding=None):
        if executable is None:
            executable = Path(sysconfig.get_path("scripts")) / CLI_NAME
        if package_path is None:
            package_path = self.package_path
        return subprocess.run(
            [executable, *args],
            cwd=self.inputs,
            env={
                "PATH": os.defpath,
                "HOME": str(self.root / "home"),
                "XDG_CONFIG_HOME": str(self.config.parent),
                "TMPDIR": str(self.scratch),
                "TEMP": str(self.scratch),
                "TMP": str(self.scratch),
                "NO_COLOR": "1",
                "PYTHONPATH": os.pathsep.join(map(str, (self.transport, package_path))),
                "TEST_REQUESTS": str(self.requests),
                **(extra_env or {}),
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding=encoding,
            timeout=15,
        )

    def test_relative_home_cannot_select_configuration_from_the_papers_folder(self):
        decoy = self.inputs / ".config" / "pdfextractor"
        decoy.mkdir(parents=True)
        (decoy / "config.toml").write_text('model = "author/decoy"\n', encoding="utf-8")
        (decoy / ".env").write_text("OPENROUTER_API_KEY=dummy-decoy-token\n", encoding="utf-8")
        relative_home = {"HOME": ".", "USERPROFILE": "."}

        rejected = self.run_cli(
            "providers", "--json", extra_env={**relative_home, "XDG_CONFIG_HOME": ".config"},
        )
        self.assertEqual(rejected.returncode, 2, rejected.stdout + rejected.stderr)
        error = json.loads(rejected.stdout)
        self.assertEqual(error["results"], [])
        self.assertIn("absolute home directory", error["error"])
        self.assertNotIn("dummy-decoy-token", rejected.stdout + rejected.stderr)

        trusted = self.run_cli("providers", "--json", extra_env=relative_home)
        self.assertEqual(trusted.returncode, 0, trusted.stderr)
        self.assertFalse(any(item["key_present"] for item in json.loads(trusted.stdout)["results"]))
        self.assertFalse(self.requests.exists())

    def test_default_doctor_checks_installation_without_a_connection(self):
        scripts = Path(sysconfig.get_path("scripts"))
        run = self.run_cli("doctor", "--json", "--non-interactive", extra_env={"PATH": str(scripts)})

        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["checks"]["path_status"], "matches")
        self.assertEqual(Path(report["checks"]["executable"]), scripts / CLI_NAME)
        self.assertEqual(report["checks"]["configuration"], "absent")
        self.assertTrue(report["checks"]["dependencies"]["pymupdf"])
        self.assertEqual(report["checks"]["local_extraction"], "verified")
        self.assertEqual(report["settings"]["provider"], "openrouter")
        self.assertEqual(report["settings"]["pdf_engine"], "native")
        self.assertEqual(report["connection"], "not_checked")
        self.assertEqual(
            {item["id"]: item["key_present"] for item in report["results"]},
            {"openrouter": False, "deepinfra": False},
        )
        self.assertFalse(self.requests.exists())
        self.assertEqual(list(self.config.iterdir()), [])
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertFalse((self.root / "home").exists())

    def test_doctor_reports_readiness_on_a_legacy_output_encoding(self):
        config_home = self.root / "Home Ł É" / ".config"
        run = self.run_cli(
            "doctor", "--non-interactive",
            extra_env={"XDG_CONFIG_HOME": str(config_home), "PYTHONIOENCODING": "cp1252"},
            encoding="cp1252",
        )

        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn(r"Home \u0141 É", run.stdout)
        self.assertIn("Local native text extraction verified.", run.stdout)

    def test_readiness_reports_missing_and_shadowed_commands(self):
        # A copy is a different file even when its content matches the installed command.
        shadow = self.root / "shadow"
        shadow.mkdir()
        actual = Path(sysconfig.get_path("scripts")) / CLI_NAME
        shutil.copy2(actual, shadow / CLI_NAME)
        shutil.copy2(actual, self.inputs / CLI_NAME)
        for command, (path, status) in product(
            ("doctor", "setup"), ((self.root / "empty", "missing"), (shadow, "different")),
        ):
            with self.subTest(command=command, status=status):
                run = self.run_cli(command, "--json", extra_env={"PATH": str(path)})
                self.assertEqual(run.returncode, 0, run.stderr)
                report = json.loads(run.stdout)
                checks = report["checks"]
                self.assertEqual(checks["path_status"], status)
                self.assertEqual(checks["local_extraction"], "verified")
                self.assertIn(str(actual.parent), checks["path_advice"])
                self.assertIn("Get approval", checks["path_advice"])
                if status == "different":
                    self.assertEqual(Path(checks["path_executable"]), shadow / CLI_NAME)
        self.assertFalse(self.requests.exists())

    def test_setup_preview_reports_readiness_and_local_next_steps(self):
        run = self.run_cli("setup", "--json", "--dry-run")

        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["checks"]["local_extraction"], "verified")
        self.assertEqual(report["connection"], "not_checked")
        self.assertEqual(report["planned_changes"], [])
        self.assertIn("pdfextractor inspect", " ".join(report["next_steps"]))
        self.assertEqual(list(self.config.iterdir()), [])
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertFalse((self.root / "home").exists())
        self.assertFalse(self.requests.exists())

    def test_agent_setup_previews_the_selected_destination_without_writes(self):
        profile = self.root / "New Home Ł É"
        profile.mkdir()
        run = self.run_cli(
            "setup", "--agent", "codex", "--dry-run", "--json",
            extra_env={"HOME": str(profile), "USERPROFILE": str(profile)},
        )

        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["checks"]["local_extraction"], "verified")
        self.assertEqual(report["agent_setup"], {
            "client": "codex",
            "destination": str(profile / ".agents" / "skills" / "pdfextractor" / "SKILL.md"),
            "status": "planned",
            "discovery": "not_checked",
        })
        self.assertEqual(list(profile.iterdir()), [])

    def test_agent_setup_invalid_home_is_a_configuration_error(self):
        for flags in ((), ("--json",)):
            with self.subTest(flags=flags):
                run = self.run_cli(
                    "setup", "--agent", "codex", *flags,
                    extra_env={"HOME": ".", "USERPROFILE": "."},
                )
                self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
                if flags:
                    report = json.loads(run.stdout)
                    self.assertEqual(report["checks"]["local_extraction"], "verified")
                    self.assertEqual(report["agent_setup"], {
                        "client": "codex", "destination": None, "status": "not_run",
                        "discovery": "not_checked",
                    })
                    self.assertEqual(report["next_steps"], [report["error"]])
                    message = report["error"]
                else:
                    self.assertIn("codex skill (not run)", run.stdout)
                    message = run.stderr
                self.assertIn("absolute home directory", message)
        self.assertEqual(list(self.config.iterdir()), [])
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertFalse(self.requests.exists())

    def test_agent_setup_installs_one_skill_and_preserves_edits_on_retry(self):
        profile = self.root / "home"
        profile.mkdir()
        claude = profile / "Claude Ł"
        destination = claude / "skills" / "pdfextractor" / "SKILL.md"
        environment = {
            "HOME": str(profile), "USERPROFILE": str(profile), "CLAUDE_CONFIG_DIR": str(claude),
        }
        args = ("setup", "--agent", "claude", "--json")

        first = self.run_cli(*args, extra_env=environment)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        action = json.loads(first.stdout)["agent_setup"]
        self.assertEqual(Path(action["destination"]), destination)
        self.assertEqual(action["status"], "installed")
        self.assertIn(b"name: pdfextractor", destination.read_bytes())
        before = destination.stat()
        preview = self.run_cli(*args, "--dry-run", extra_env=environment)
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertEqual(json.loads(preview.stdout)["agent_setup"], {**action, "status": "planned"})
        self.assertEqual(destination.stat().st_ino, before.st_ino)
        self.assertEqual(destination.stat().st_mtime_ns, before.st_mtime_ns)
        repeat = self.run_cli(*args, extra_env=environment)
        self.assertEqual(repeat.returncode, 0, repeat.stdout + repeat.stderr)
        self.assertEqual(json.loads(repeat.stdout)["agent_setup"]["status"], "unchanged")
        self.assertEqual(destination.stat().st_ino, before.st_ino)
        self.assertEqual(destination.stat().st_mtime_ns, before.st_mtime_ns)

        destination.write_bytes(b"User's custom workflow")
        for mode in ((), ("--dry-run",)):
            conflict = self.run_cli(*args, *mode, extra_env=environment)
            self.assertNotEqual(conflict.returncode, 0)
            report = json.loads(conflict.stdout)
            self.assertEqual(report["agent_setup"]["status"], "conflict")
            self.assertEqual(report["checks"]["local_extraction"], "verified")
            self.assertEqual(report["next_steps"], [report["error"]])
            self.assertIn("back up", report["error"].lower())
            self.assertIn("outside the client's skill search paths", report["error"])
            self.assertEqual(destination.read_bytes(), b"User's custom workflow")
        self.assertFalse((profile / ".agents").exists())
        self.assertFalse((profile / ".claude").exists())
        self.assertFalse(self.requests.exists())

    def test_providers_reports_presence_without_leaking_keys_or_searching_for_env(self):
        (self.inputs / ".env").write_text("DEEPINFRA_API_KEY=decoy-input\n")
        (self.inputs.parent / ".env").write_text("DEEPINFRA_API_KEY=decoy-parent\n")
        (self.config / ".env").write_text("OPENROUTER_API_KEY=dummy-user-token\n")

        run = self.run_cli("providers", "--json", "--non-interactive")

        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(
            {item["id"]: item["key_present"] for item in report["results"]},
            {"openrouter": True, "deepinfra": False},
        )
        self.assertEqual(report["connection"], "not_checked")
        self.assertNotIn("dummy-user-token", run.stdout + run.stderr)
        self.assertNotIn("decoy-", run.stdout + run.stderr)
        self.assertFalse(self.requests.exists())

    def test_readiness_reports_effective_route_with_keys_without_connecting(self):
        config = self.config / "config.toml"
        credentials = self.config / ".env"
        saved = b'provider = "openrouter"\nmodel = "author/saved-model"\npdf_engine = "cloudflare-ai"\n'
        key_file = b'DEEPINFRA_API_KEY=dummy-user-deepinfra\n'
        config.write_bytes(saved)
        credentials.write_bytes(key_file)
        env = {"OPENROUTER_API_KEY": "dummy-env-openrouter"}
        cases = (
            (env, {"provider": "openrouter", "model": "author/saved-model",
                   "pdf_engine": "cloudflare-ai"}),
            ({**env, "PDFEXTRACTOR_PROVIDER": "deepinfra", "PDFEXTRACTOR_MODEL": "author/environment-model"},
             {"provider": "deepinfra", "model": "author/environment-model", "pdf_engine": None}),
        )
        for command in ("doctor", "setup"):
            for environment, settings in cases:
                with self.subTest(command=command, provider=settings["provider"]):
                    run = self.run_cli(command, "--json", extra_env=environment)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    report = json.loads(run.stdout)
                    self.assertEqual(report["checks"]["configuration"], "loaded")
                    self.assertEqual(report["settings"], settings)
                    self.assertEqual(report["connection"], "not_checked")
                    self.assertEqual(
                        {item["id"]: item["key_present"] for item in report["results"]},
                        {"openrouter": True, "deepinfra": True},
                    )
                    self.assertNotIn("dummy-", run.stdout + run.stderr)

        self.assertEqual(config.read_bytes(), saved)
        self.assertEqual(credentials.read_bytes(), key_file)
        self.assertFalse(self.requests.exists())

    def test_provider_override_does_not_reuse_a_model_from_another_provider(self):
        config = self.config / "config.toml"
        config.write_text('provider = "openrouter"\nmodel = "author/saved-model"\n')
        deepinfra_env = {
            "PDFEXTRACTOR_PROVIDER": "deepinfra", "PDFEXTRACTOR_MODEL": "author/env-model",
        }
        cases = [
            ("deepinfra", {}, "Qwen/Qwen3-VL-235B-A22B-Instruct"),
            ("deepinfra", deepinfra_env, "author/env-model"),
            ("openrouter", deepinfra_env, "author/saved-model"),
        ]
        for provider, extra_env, expected in cases:
            with self.subTest(provider=provider, extra_env=extra_env):
                run = self.run_cli("models", "--json", "--provider", provider, extra_env=extra_env)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(json.loads(run.stdout)["model"], expected)

    def test_remember_dry_run_previews_without_creating_or_rewriting_preferences(self):
        config = self.config / "config.toml"
        for before in (None, b'provider = "openrouter"\nmodel = "author/original"\n'):
            with self.subTest(before=before):
                if before is not None:
                    config.write_bytes(before)
                preview = self.run_cli(
                    "models", "--remember", "--dry-run", "--json",
                    "--provider", "deepinfra", "--model", "author/selected",
                )
                self.assertEqual(preview.returncode, 0, preview.stderr)
                report = json.loads(preview.stdout)
                self.assertEqual(report["provider"], "deepinfra")
                self.assertEqual(report["model"], "author/selected")
                self.assertIsNone(report["parser"])
                self.assertEqual(Path(report["preferences_file"]), config)
                self.assertEqual(report["preferences_status"], "planned")
                if before is None:
                    self.assertFalse(config.exists())
                    self.assertEqual(list(self.config.iterdir()), [])
                else:
                    self.assertEqual(config.read_bytes(), before)

    def model_environment(self, *models):
        return {
            "TEST_CATALOGUE": json.dumps({"data": models}),
            "OPENROUTER_API_KEY": "dummy-openrouter-token",
        }

    def test_native_models_search_filters_by_declared_capability(self):
        env = self.model_environment(
            {
                "id": "author/vision-pro",
                "name": "Vision Pro",
                "architecture": {
                    "input_modalities": ["text"],
                    "output_modalities": ["text"],
                },
            },
            {
                "id": "author/reader",
                "name": "Vision Reader",
                "architecture": {
                    "input_modalities": ["text", "file"],
                    "output_modalities": ["text"],
                },
            },
            {
                "id": "author/vision-images",
                "name": "Vision Images",
                "architecture": {
                    "input_modalities": ["file"],
                    "output_modalities": ["image"],
                },
            },
            {"id": "author/vision-unknown", "name": "Vision Unknown"},
        )
        run = self.run_cli(
            "models", "--json", "--non-interactive", "--search", "vIsIoN",
            "--model", "author/reader", extra_env=env,
        )

        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["provider"], "openrouter")
        self.assertEqual(report["catalogue"], "live")
        self.assertEqual(report["selection_status"], "compatible")
        self.assertEqual(report["parser"]["id"], "native")
        self.assertIn("No separate parser fee", report["parser"]["fee"])
        self.assertEqual([item["id"] for item in report["models"]], ["author/reader"])
        request = json.loads(self.requests.read_text())
        self.assertEqual(request["url"], "https://openrouter.ai/api/v1/models?output_modalities=all")
        self.assertEqual(request["authorization"], "Bearer dummy-openrouter-token")
        self.assertNotIn("dummy-openrouter-token", run.stdout + run.stderr)

    def test_deepinfra_discovery_uses_declared_vision_and_chat_capabilities(self):
        env = {
            "DEEPINFRA_API_KEY": "dummy-deepinfra-token",
            "PDFEXTRACTOR_PDF_ENGINE": "mistral-ocr",
            "TEST_CATALOGUE": json.dumps({"data": [
                {"id": "author/document-reader", "metadata": {"tags": ["chat", "vlm", "vision"]}},
                {"id": "author/vision-in-name", "metadata": {"tags": ["chat"]}},
                {"id": "author/vision-unknown", "metadata": None},
                {"id": "author/vision-embedder", "metadata": {"tags": ["vision", "embedding"]}},
            ]}),
        }
        run = self.run_cli(
            "models", "--json", "--provider", "deepinfra", "--model", "author/document-reader",
            "--search", "READER", "--non-interactive", extra_env=env,
        )

        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["provider"], "deepinfra")
        self.assertEqual(report["catalogue"], "live")
        self.assertEqual(report["selection_status"], "compatible")
        self.assertIsNone(report["parser"])
        self.assertEqual(report["parser_choices"], [])
        self.assertEqual(report["models"], [
            {"id": "author/document-reader", "name": "author/document-reader", "source": "live"},
        ])
        self.assertEqual(json.loads(self.requests.read_text()), {
            "url": "https://api.deepinfra.com/v1/models?filter=with_meta",
            "authorization": "Bearer dummy-deepinfra-token",
        })
        self.assertNotIn("dummy-deepinfra-token", run.stdout + run.stderr)

        for incompatible in ("author/vision-in-name", "author/vision-unknown", "author/vision-embedder"):
            with self.subTest(model=incompatible):
                run = self.run_cli(
                    "models", "--json", "--provider", "deepinfra", "--model", incompatible,
                    extra_env=env,
                )
                self.assertEqual(run.returncode, 2, run.stderr)
                report = json.loads(run.stdout)
                self.assertEqual(report["selection_status"], "incompatible")
                self.assertIn("image input and text output", report["error"])
                self.assertEqual([model["id"] for model in report["models"]], ["author/document-reader"])

    def test_incompatible_manual_model_requires_explicit_parser_or_model_change(self):
        env = self.model_environment(
            {
                "id": "author/vision-pro",
                "name": "Vision Pro",
                "architecture": {
                    "input_modalities": ["text"],
                    "output_modalities": ["text"],
                },
            },
            {
                "id": "author/file-capable",
                "name": "File Capable",
                "architecture": {
                    "input_modalities": ["text", "file"],
                    "output_modalities": ["text"],
                },
            },
        )
        incompatible = self.run_cli("models", "--json", "--model", "author/vision-pro", extra_env=env)

        self.assertEqual(incompatible.returncode, 2, incompatible.stderr)
        rejection = json.loads(incompatible.stdout)
        self.assertEqual(rejection["selection_status"], "incompatible")
        self.assertEqual(rejection["parser"]["id"], "native")
        self.assertIn("file input", rejection["error"])
        self.assertEqual([item["id"] for item in rejection["models"]], ["author/file-capable"])

        (self.config / "config.toml").write_text(
            'model = "author/saved"\npdf_engine = "cloudflare-ai"\n'
        )
        explicit = self.run_cli(
            "models", "--json", "--model", "author/vision-pro", "--pdf-engine", "mistral-ocr",
            extra_env={**env, "PDFEXTRACTOR_MODEL": "author/file-capable", "PDFEXTRACTOR_PDF_ENGINE": "native"},
        )
        self.assertEqual(explicit.returncode, 0, explicit.stderr)
        report = json.loads(explicit.stdout)
        self.assertEqual(report["model"], "author/vision-pro")
        self.assertEqual(report["selection_status"], "compatible")
        self.assertEqual(report["parser"]["id"], "mistral-ocr")
        self.assertIn("$2 per 1,000 pages", report["parser"]["fee"])
        self.assertEqual(
            {item["id"] for item in report["parser_choices"]},
            {"native", "mistral-ocr", "cloudflare-ai"},
        )

    def test_hydrogen_fallback_is_compatible_with_native_and_text_parsers(self):
        for engine in ("native", "mistral-ocr"):
            with self.subTest(engine=engine):
                args = ("models", "--provider", "openrouter", "--pdf-engine", engine,
                        "--search", "hydrogen", "--non-interactive")
                plain = self.run_cli(*args)
                self.assertEqual(plain.returncode, 0, plain.stderr)
                self.assertIn("Gemini 4 Hydrogen (fallback)", plain.stdout)
                run = self.run_cli(*args, "--json")
                self.assertEqual(run.returncode, 0, run.stderr)
                report = json.loads(run.stdout)
                self.assertEqual(report["catalogue"], "key_missing")
                self.assertEqual(report["model"], "google/gemini-4-hydrogen")
                self.assertEqual(report["parser"]["id"], engine)
                self.assertEqual(report["models"], [{
                    "id": "google/gemini-4-hydrogen", "name": "Gemini 4 Hydrogen",
                    "source": "fallback",
                }])
        self.assertFalse(self.requests.exists())

    def test_catalogue_outage_labels_fallbacks_and_preserves_manual_id_without_leaking_keys(self):
        run = self.run_cli(
            "models", "--json", "--model", "new-vendor/known-by-user",
            extra_env={
                "TEST_STATUS": "503",
                "TEST_CATALOGUE": '{"error":{"message":"Bearer dummy-reflected-key"}}',
                "OPENROUTER_API_KEY": "dummy-reflected-key",
            },
        )

        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["catalogue"], "unavailable")
        self.assertEqual(report["selection_status"], "unverified")
        self.assertEqual(report["model"], "new-vendor/known-by-user")
        self.assertTrue(report["models"])
        self.assertTrue(all(item["source"] == "fallback" for item in report["models"]))
        self.assertIn("unavailable", report["warning"])
        self.assertNotIn("dummy-reflected-key", run.stdout + run.stderr)

    def test_deepinfra_preferences_and_outage_preserve_explicit_model_and_provider(self):
        (self.config / "config.toml").write_text(
            'provider = "deepinfra"\nmodel = "author/saved-reader"\npdf_engine = "mistral-ocr"\n'
        )
        (self.config / ".env").write_text("DEEPINFRA_API_KEY=dummy-user-deepinfra\n")
        outage = {
            "TEST_STATUS": "503",
            "TEST_CATALOGUE": '{"error":{"message":"dummy-env-deepinfra"}}',
            "OPENROUTER_API_KEY": "dummy-openrouter-token",
        }
        saved = self.run_cli("models", "--json", extra_env=outage)
        override = self.run_cli(
            "models", "--json", "--model", "another-author/manual-reader",
            extra_env={**outage, "PDFEXTRACTOR_MODEL": "author/env-reader",
                       "DEEPINFRA_API_KEY": "dummy-env-deepinfra"},
        )

        for run, selected in ((saved, "author/saved-reader"), (override, "another-author/manual-reader")):
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            report = json.loads(run.stdout)
            self.assertEqual((report["provider"], report["model"]), ("deepinfra", selected))
            self.assertIsNone(report["parser"])
            self.assertEqual(report["catalogue"], "unavailable")
            self.assertEqual(report["selection_status"], "unverified")
            self.assertIn("DeepInfra's live catalogue is unavailable", report["warning"])
            self.assertIn("manual model ID", report["warning"])
            self.assertTrue(report["models"])
            self.assertTrue(all(model["source"] == "fallback" for model in report["models"]))
            self.assertNotIn("dummy-", run.stdout + run.stderr)
        self.assertEqual([json.loads(line) for line in self.requests.read_text().splitlines()], [
            {"url": "https://api.deepinfra.com/v1/models?filter=with_meta", "authorization": key}
            for key in ("Bearer dummy-user-deepinfra", "Bearer dummy-env-deepinfra")
        ])


    def test_credential_precedence_uses_only_environment_user_and_pdfextractor_checkout(self):
        (self.checkout / ".git").mkdir()
        (self.checkout / "pyproject.toml").write_text('[project]\nname = "another-project"\n')
        (self.checkout / ".env").write_text("OPENROUTER_API_KEY=dummy-checkout\n")
        (self.inputs / ".env").write_text("OPENROUTER_API_KEY=dummy-input\n")
        (self.inputs.parent / ".env").write_text("OPENROUTER_API_KEY=dummy-input-parent\n")
        response = {"TEST_CATALOGUE": '{"data":[]}'}

        other_project = self.run_cli("models", "--json", extra_env=response)
        self.assertEqual(other_project.returncode, 0, other_project.stderr)
        self.assertEqual(json.loads(other_project.stdout)["catalogue"], "key_missing")
        self.assertFalse(self.requests.exists())

        (self.checkout / "pyproject.toml").write_text('[project]\nname = "pdfextractor"\n')
        checkout = self.run_cli("models", "--json", extra_env=response)
        (self.config / ".env").write_text("OPENROUTER_API_KEY=dummy-user\n")
        user = self.run_cli("models", "--json", extra_env=response)
        environment = self.run_cli(
            "models", "--json", extra_env={**response, "OPENROUTER_API_KEY": "dummy-env"},
        )

        for run in (checkout, user, environment):
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(json.loads(run.stdout)["catalogue"], "live")
            self.assertEqual(json.loads(run.stdout)["selection_status"], "unlisted")
            self.assertNotIn("dummy-", run.stdout + run.stderr)
        self.assertEqual(
            [json.loads(line)["authorization"] for line in self.requests.read_text().splitlines()],
            ["Bearer dummy-checkout", "Bearer dummy-user", "Bearer dummy-env"],
        )

    def test_standalone_wheel_ignores_dotenv_above_installation_and_input(self):
        wheel_dir = self.root / "wheel"
        build = subprocess.run(
            ["uv", "build", "--offline", "--wheel", "--out-dir", wheel_dir],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(build.returncode, 0, build.stderr)
        [wheel] = wheel_dir.glob("pdfextractor-*.whl")
        target = self.root / "standalone" / "installation"
        install = subprocess.run(
            ["uv", "pip", "install", "--offline", "--no-deps", "--python", sys.executable,
             "--target", target, wheel],
            cwd=self.root, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(install.returncode, 0, install.stderr)
        for path in (target.parent, self.inputs.parent, self.inputs):
            (path / ".env").write_text("OPENROUTER_API_KEY=dummy-decoy\nDEEPINFRA_API_KEY=dummy-decoy\n")

        profile = self.root / "wheel-profile"
        profile.mkdir()
        run = self.run_cli(
            "setup", "--agent", "codex", "--json", "--non-interactive",
            extra_env={"HOME": str(profile), "USERPROFILE": str(profile)},
            executable=target / ("Scripts" if os.name == "nt" else "bin") / CLI_NAME,
            package_path=target,
        )

        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["checks"]["configuration"], "absent")
        self.assertEqual(report["checks"]["local_extraction"], "verified")
        self.assertEqual(report["agent_setup"]["status"], "installed")
        installed_skill = profile / ".agents" / "skills" / "pdfextractor" / "SKILL.md"
        self.assertEqual(Path(report["agent_setup"]["destination"]), installed_skill)
        self.assertEqual(
            installed_skill.read_bytes(),
            (PROJECT_ROOT / "src/pdfextractor/skill/SKILL.md").read_bytes(),
        )
        self.assertEqual(len(report["results"]), 2)
        self.assertTrue(all(not item["key_present"] for item in report["results"]))
        self.assertNotIn("dummy-decoy", run.stdout + run.stderr)
        self.assertFalse(self.requests.exists())

    def test_invalid_preferences_are_actionable_without_reflecting_values(self):
        config = self.config / "config.toml"
        cases = (
            ('model = "dummy-private-value', {}, str(config)),
            ('model = ["dummy-private-value"]', {}, f"model in {config}"),
            ('OPENROUTER_API_KEY = "dummy-private-value"', {}, str(config)),
            ('pdf_engine = "dummy-private-value"', {}, f"pdf_engine in {config}"),
            ("", {"PDFEXTRACTOR_PROVIDER": "dummy-private-value"}, "PDFEXTRACTOR_PROVIDER"),
            ("", {"PDFEXTRACTOR_MODEL": "dummy-private-value"}, "PDFEXTRACTOR_MODEL"),
            ("", {"PDFEXTRACTOR_PDF_ENGINE": "dummy-private-value"}, "PDFEXTRACTOR_PDF_ENGINE"),
        )
        for command, flags, (contents, environment, source) in product(
            ("doctor", "setup"), ((), ("--json",)), cases,
        ):
            with self.subTest(command=command, flags=flags, source=source):
                config.write_text(contents)
                run = self.run_cli(command, *flags, extra_env=environment)

                self.assertEqual(run.returncode, 2, run.stderr)
                message = json.loads(run.stdout)["error"] if flags else run.stderr
                self.assertIn(source, message)
                self.assertNotIn("dummy-private-value", run.stdout + run.stderr)
        config.write_text('model = ["dummy-private-value"]', encoding="utf-8")
        profile = self.root / "agent-home"
        profile.mkdir()
        run = self.run_cli(
            "setup", "--agent", "codex", "--json",
            extra_env={"HOME": str(profile), "USERPROFILE": str(profile)},
        )
        self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["next_steps"], [report["error"]])
        self.assertIn(str(config), report["error"])
        self.assertNotIn("checks", report)
        self.assertEqual(report["agent_setup"]["status"], "not_run")
        self.assertNotIn("dummy-private-value", run.stdout + run.stderr)
        self.assertEqual(list(profile.iterdir()), [])
        self.assertFalse(self.requests.exists())

    def test_readiness_cancellation_returns_exit_one_in_both_output_modes(self):
        with (self.transport / "sitecustomize.py").open("a", encoding="utf-8") as hook:
            hook.write("""
import pymupdf
def cancel_sample(*args, **kwargs):
    raise KeyboardInterrupt
pymupdf.open = cancel_sample
""")
        for command, flags in product(("doctor", "setup"), ((), ("--json",))):
            with self.subTest(command=command, flags=flags):
                run = self.run_cli(command, "--non-interactive", *flags)
                self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
                if flags:
                    self.assertEqual(json.loads(run.stdout)["error"], "Cancelled.")
                else:
                    self.assertIn("Cancelled.", run.stderr)
                self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertFalse(self.requests.exists())

    def test_readiness_reports_safe_recovery_when_publication_fails(self):
        with (self.transport / "sitecustomize.py").open("a", encoding="utf-8") as hook:
            hook.write("""
import errno
def reject_hard_link(*args, **kwargs):
    raise OSError(errno.EPERM, "dummy-private-value")
os.link = reject_hard_link
""")
        for command, flags in product(("doctor", "setup"), ((), ("--json",))):
            with self.subTest(command=command, flags=flags):
                run = self.run_cli(command, *flags)
                self.assertEqual(run.returncode, 1, run.stderr)
                if flags:
                    report = json.loads(run.stdout)
                    self.assertEqual(report["checks"]["local_extraction"], "failed")
                    self.assertIn("hard links", report["error"])
                else:
                    self.assertIn("hard links", run.stderr)
                self.assertNotIn("extraction verified", run.stdout + run.stderr)
                self.assertNotIn("dummy-private-value", run.stdout + run.stderr)
                self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertFalse(self.requests.exists())

    def test_readiness_argument_errors_do_not_reflect_values(self):
        for prefix, command, flags, rejected in product(
            ((), ("--",)),
            ("doctor", "setup"),
            ((), ("--json",)),
            (("--dummy-private-value",), ("--", "dummy-private-value")),
        ):
            with self.subTest(prefix=prefix, command=command, flags=flags, rejected=rejected):
                run = self.run_cli(*prefix, command, *flags, *rejected)
                self.assertEqual(run.returncode, 2, run.stderr)
                message = json.loads(run.stdout)["error"] if flags else run.stderr
                self.assertIn(f"{command} --help", message)
                self.assertNotIn("dummy-private-value", run.stdout + run.stderr)

    def test_help_exposes_noninteractive_diagnostics_and_search_options(self):
        root_help = self.run_cli("--help")
        self.assertEqual(root_help.returncode, 0, root_help.stderr)
        for command in ("providers", "doctor", "setup", "models"):
            self.assertIn(command, root_help.stdout)
            help_run = self.run_cli(command, "--help")
            self.assertEqual(help_run.returncode, 0, help_run.stderr)
            self.assertIn("--json", help_run.stdout)
            self.assertIn("--non-interactive", help_run.stdout)
            if command == "models":
                for flag in ("--search", "--provider", "--model", "--pdf-engine"):
                    self.assertIn(flag, help_run.stdout)
        self.assertFalse(self.requests.exists())
