"""The OCR CLI explains physical page failures without exposing private data."""

import json
import unittest

import pymupdf

from test_ocr import KEY, MODEL, OCRCliFixture, completion


REDACTION_KEY = "req_private_credential_marker"
REDACTION_PROMPT = "private_prompt_marker"
REDACTION_ACCEPTED = "private_accepted_marker"
REDACTION_REJECTED = "private_transcription_marker"
REDACTION_BODY = "private_provider_error_marker"
REDACTION_FINISH = "private_finish_reason_marker"


def mixed_private_replies(provider):
    prefix = "gen-" if provider == "openrouter" else "chatcmpl-"
    return [
        {"status": 200, "body": completion(REDACTION_ACCEPTED)},
        {
            "status": 200,
            "body": {
                **completion(REDACTION_REJECTED, finish_reason="length"), "id": f"{prefix}{REDACTION_REJECTED}",
            },
            "headers": {"x-request-id": REDACTION_KEY},
        },
        {
            "status": 403, "body": {"error": {"message": REDACTION_BODY}},
            "reflect_attachment": True,
        },
        {
            "status": 200,
            "body": completion(finish_reason=REDACTION_FINISH),
            "headers": {"x-request-id": f"req_{REDACTION_BODY}\tunexpected"},
        },
        {
            "status": 200,
            "body": {**completion(finish_reason="length"), "id": f"{prefix}{REDACTION_PROMPT}"},
        },
        {
            "status": 403, "body": {"error": {"message": "Forbidden"}},
            "reflect_attachment": "identifier",
        },
    ]


def reflected_attachment_markers(upload):
    attachment = upload["body"]["messages"][0]["content"][1]
    payload = (attachment["file"]["file_data"] if attachment["type"] == "file"
               else attachment["image_url"]["url"])
    media_type, encoded = payload.split(",", 1)
    return media_type, encoded[:16]


def diagnostics(failure):
    """Read diagnostic fields independently of usage fields added to the same record."""
    fields = ("page", "category", "description", "finish_reason", "http_status", "request_id", "generation_id")
    return {name: failure[name] for name in fields if name in failure}


class OCRDiagnosticsTests(OCRCliFixture, unittest.TestCase):
    def diagnose(self, pdf, *, provider="openrouter", json_output=True, extra_flags=(), **options):
        if provider == "deepinfra":
            options = {
                "DEEPINFRA_API_KEY": KEY,
                "TEST_CATALOGUE_URL": "https://api.deepinfra.com/v1/models?filter=with_meta",
                "TEST_CATALOGUE": json.dumps({"data": [{
                    "id": MODEL, "metadata": {"tags": ["chat", "vision"]},
                }]}),
                **options,
            }
        flags = ["--json"] if json_output else []
        return self.run_cli(
            "ocr", "--provider", provider, "--model", MODEL, "--yes", "--overwrite", *flags, *extra_flags,
            pdf, **options,
        )

    def test_groups_safe_diagnostics_by_physical_page_for_each_provider(self):
        scanned_page = b"P6\n2 2\n255\n" + bytes(12)
        pdf = self.pdf("Readable", scanned_page, scanned_page, "Long page", scanned_page)
        replies = [
            completion(), completion(""), completion(""), completion(finish_reason="length"),
            completion(""),
        ]
        for provider, label, prefix, request_id in (
            ("openrouter", "OpenRouter", "gen-", "req_42af2"),
            ("deepinfra", "DeepInfra", "chatcmpl-", "550e8400-e29b-41d4-a716-446655440000"),
        ):
            with self.subTest(provider=provider):
                responses = [
                    {"status": 200, "body": {**reply, "id": f"{prefix}8421-page-{page}"}}
                    for page, reply in enumerate(replies, 1)
                ]
                responses[1]["headers"] = {"x-request-id": request_id}
                run = self.diagnose(pdf, provider=provider, responses=responses)
                self.assertEqual(run.returncode, 1, run.stderr)
                result, = json.loads(run.stdout)["results"]
                empty = f"{label} returned empty text for a page that is not verified blank."
                incomplete = f"{label} did not finish transcription normally."
                expected = [
                    {
                        "page": page, "category": category, "description": description,
                        "finish_reason": finish, "generation_id": f"{prefix}8421-page-{page}",
                    }
                    for page, category, description, finish in (
                        (2, "empty_response", empty, "stop"),
                        (3, "empty_response", empty, "stop"),
                        (4, "incomplete_response", incomplete, "length"),
                        (5, "empty_response", empty, "stop"),
                    )
                ]
                expected[0]["request_id"] = request_id
                self.assertEqual([diagnostics(failure) for failure in result["failures"]], expected)
                self.assertEqual(result["failed_ranges"], [[2, 5]])
                self.assertEqual(len(self.uploads()), 5)

                human = self.diagnose(pdf, provider=provider, json_output=False, responses=responses)
                self.assertEqual(human.returncode, 1, human.stderr)
                self.assertIn(f"Pages 2-3, 5 (empty response): {empty}", human.stdout)
                self.assertIn(f"Page 4 (incomplete response): {incomplete}", human.stdout)
                self.assertEqual(human.stdout.count(empty), 1)
                self.assertIn(
                    f"  Page 2 (finish reason stop, request ID {request_id}, generation ID {prefix}8421-page-2).",
                    human.stdout,
                )
                self.assertIn(
                    f"  Page 4 (finish reason length, generation ID {prefix}8421-page-4).",
                    human.stdout,
                )
                self.assertEqual(len(self.uploads()), 5)

    def test_adjacent_local_render_failures_share_a_text_group(self):
        pdf = self.root / "wide.pdf"
        with pymupdf.open() as document:
            for _ in range(2):
                document.new_page(width=600, height=360)
            document.save(pdf)
        run = self.diagnose(
            pdf, provider="deepinfra", json_output=False, responses=[], TEST_PNG_ENCODING_FAILURE="1",
        )

        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("Pages 1-2 (local error): Could not render the page as a PNG for DeepInfra.", run.stdout)
        self.assertNotIn("  Page ", run.stdout)
        self.assertEqual(self.uploads(), [])

    def test_classes_and_safe_metadata_for_http_errors(self):
        for status, category, attempts in (
            (401, "authentication", 1), (403, "provider_error", 1),
            (429, "rate_limit", 3), (503, "provider_error", 3),
        ):
            with self.subTest(status=status):
                pdf = self.pdf("First page", "Second page", name=f"status-{status}")
                rejected = {
                    "status": status,
                    "body": {"error": {"message": "private provider body"}},
                    "headers": {"x-request-id": f"req_abcd{status}"},
                }
                expected_ids = {"request_id": f"req_abcd{status}"}
                if status == 401:
                    rejected["body"]["error"]["request_id"] = expected_ids["request_id"]
                if status == 503:
                    rejected["headers"] = {}
                    rejected["body"]["id"] = "gen-503example"
                    expected_ids = {"generation_id": "gen-503example"}
                replies = [rejected] * attempts + [{"status": 200, "body": completion()}]
                run = self.diagnose(pdf, responses=replies)

                self.assertEqual(run.returncode, 1, run.stderr)
                result, = json.loads(run.stdout)["results"]
                failure, = result["failures"]
                self.assertNotIn("private provider body", run.stdout + run.stderr)
                if status == 403:
                    self.assertIn("API key may have reached its limit", failure["description"])
                self.assertEqual(diagnostics(failure), {
                    "page": 1, "category": category, "description": result["error"],
                    "http_status": status, **expected_ids,
                })
                if status == 401:
                    self.assertEqual(result["unattempted_ranges"], [{
                        "start": 2, "end": 2, "reason": "OpenRouter rejected the API credential.",
                    }])
                    self.assertEqual(len(self.uploads()), attempts)
                    human = self.diagnose(pdf, json_output=False, responses=replies)
                    self.assertEqual(human.returncode, 1, human.stderr)
                    self.assertIn("  Page 1 (HTTP 401, request ID req_abcd401).", human.stdout)
                    self.assertNotIn("  Page 2 (", human.stdout)
                else:
                    self.assertEqual(result["unattempted_ranges"], [])
                    self.assertEqual(len(self.uploads()), attempts + 1)

    def test_rejected_sampling_limits_are_dropped_for_one_more_attempt(self):
        pdf = self.pdf("One page")
        accepted = {"status": 200, "body": {**completion(), "usage": {"cost": 0.25, "estimated_cost": 0.25}}}
        for provider, status in (("openrouter", 400), ("openrouter", 404), ("deepinfra", 422)):
            rejected = {"status": status, "body": {"error": {"message": "private provider body"}}}
            with self.subTest(provider=provider, status=status):
                run = self.diagnose(pdf, provider=provider, responses=[rejected, accepted])
                self.assertEqual(run.returncode, 0, run.stderr)
                result, = json.loads(run.stdout)["results"]
                self.assertEqual(result["status"], "completed")
                page, = result["page_usage"]
                self.assertEqual(page["usage"]["cost"], "0.25")
                self.assertTrue(page["uncertain_spend"])
                first, second = (upload["body"] for upload in self.uploads())
                self.assertEqual((first.pop("temperature"), first.pop("max_tokens")), (0, 65_536))
                self.assertEqual(second, first)

                run = self.diagnose(pdf, provider=provider, responses=[rejected] * 2)
                self.assertEqual(run.returncode, 1, run.stderr)
                failure, = json.loads(run.stdout)["results"][0]["failures"]
                self.assertEqual((failure["category"], failure["http_status"]), ("provider_error", status))
                self.assertEqual(len(self.uploads()), 2)
                self.assertNotIn("private provider body", run.stdout + run.stderr)

    def test_truncated_reply_after_a_charged_rejection_fails_with_both_costs(self):
        rejected = {"status": 400, "body": {"error": {"message": "Rejected"}, "usage": {"cost": 0.10}}}
        truncated = {"status": 200, "body": {**completion(finish_reason="length"), "usage": {"cost": 0.25}}}
        run = self.diagnose(self.pdf("One page"), responses=[rejected, truncated])
        self.assertEqual(run.returncode, 1, run.stderr)
        result, = json.loads(run.stdout)["results"]
        failure, = result["failures"]
        self.assertEqual(failure["category"], "incomplete_response")
        page, = result["page_usage"]
        self.assertEqual(page["usage"]["cost"], "0.35")
        self.assertFalse(page["uncertain_spend"])
        self.assertEqual(len(self.uploads()), 2)

    def test_transport_failures_keep_sdk_retry_bound_and_omit_missing_metadata(self):
        pdf = self.pdf("One page")
        for kind in ("timeout", "connection_failure"):
            with self.subTest(kind=kind):
                run = self.diagnose(pdf, responses=[{kind: True}] * 3)
                self.assertEqual(run.returncode, 1, run.stderr)
                result, = json.loads(run.stdout)["results"]
                failure, = result["failures"]
                self.assertEqual(diagnostics(failure), {
                    "page": 1, "category": "provider_error",
                    "description": "OpenRouter could not complete the OCR request.",
                })
                self.assertEqual(len(self.uploads()), 3)
                self.assertNotIn("private", run.stdout + run.stderr)

    def test_refusals_and_malformed_completions_fail_even_on_verified_blank_input(self):
        pdf = self.pdf(None, None, None, None, None, "Readable source")
        replies = [
            {"status": 200, "body": completion("", finish_reason="content_filter")},
            {"status": 200, "body": completion("", refusal="private refusal details")},
            {"status": 200, "body": {**completion(), "choices": []}},
            {"status": 200, "raw": "{ malformed private response"},
            {"status": 200, "body": completion("", refusal=True)},
            {"status": 200, "body": completion("Unexpected transcription", refusal=False)},
        ]
        run = self.diagnose(pdf, responses=replies)
        self.assertEqual(run.returncode, 1, run.stderr)
        result, = json.loads(run.stdout)["results"]
        failures = result["failures"]
        self.assertEqual([failure["page"] for failure in failures], [1, 2, 3, 4, 5, 6])
        self.assertEqual([failure["category"] for failure in failures], [
            "refusal", "refusal", "provider_error", "provider_error", "provider_error", "provider_error",
        ])
        self.assertEqual(result["page_counts"]["verified_blank"], 0)
        self.assertEqual(failures[0]["finish_reason"], "content_filter")
        self.assertEqual(failures[1]["finish_reason"], "stop")
        self.assertNotIn("finish_reason", failures[2])
        self.assertNotIn("finish_reason", failures[3])
        self.assertNotIn("private", run.stdout + run.stderr)
        self.assertEqual(len(self.uploads()), 6)
        self.assertFalse(list(self.root.glob("*.md*")))

    def test_redacts_response_and_request_data_from_cli_and_saved_reports(self):
        pdf = self.pdf(*[f"Page {page}" for page in range(1, 7)])
        prompt = self.root / "private-prompt.txt"
        prompt.write_text(REDACTION_PROMPT)
        for provider in ("openrouter", "deepinfra"):
            responses = mixed_private_replies(provider)
            for json_output in (True, False):
                with self.subTest(provider=provider, json_output=json_output):
                    mode = "json" if json_output else "text"
                    destination = self.root / f"{provider}-{mode}-report.json"
                    run = self.diagnose(
                        pdf, provider=provider, json_output=json_output,
                        extra_flags=("--prompt-file", prompt, "--save-report", destination),
                        responses=responses,
                        OPENROUTER_API_KEY=REDACTION_KEY, DEEPINFRA_API_KEY=REDACTION_KEY, OPENAI_LOG="debug",
                    )
                    self.assertEqual(run.returncode, 1, run.stderr)
                    saved = destination.read_text(encoding="utf-8")
                    uploads = self.uploads()
                    self.assertEqual(len(uploads), 6)
                    media_type, encoded_marker = reflected_attachment_markers(uploads[-1])
                    self.assertRegex(encoded_marker, r"^[A-Za-z0-9]{16}$")
                    for output in (run.stdout, run.stderr, saved):
                        for marker in (
                            REDACTION_KEY, REDACTION_ACCEPTED, REDACTION_REJECTED, REDACTION_BODY,
                            REDACTION_FINISH, REDACTION_PROMPT, encoded_marker, media_type,
                        ):
                            self.assertNotIn(marker, output)
                    partial = self.root / "study.md.partial"
                    self.assertIn(REDACTION_ACCEPTED, partial.read_text())
                    partial.unlink()
                    report = json.loads(saved)
                    if json_output:
                        self.assertEqual(report, json.loads(run.stdout))
                    else:
                        self.assertIn(f"Saved OCR report: {destination.resolve()}", run.stdout)
                    result, = report["results"]
                    self.assertEqual([f["category"] for f in result["failures"]], [
                        "incomplete_response", "provider_error", "provider_error",
                        "incomplete_response", "provider_error",
                    ])
                    self.assertTrue(all("request_id" not in f and "generation_id" not in f
                                        for f in result["failures"]))

    def test_error_only_completion_keeps_a_safe_generation_id(self):
        pdf = self.pdf("Page one", "Page two")
        marker = "private_in_band_error_marker"
        run = self.diagnose(pdf, responses=[
            {"status": 200, "body": {"id": "gen-8421", "error": {"code": 502, "message": "Unavailable"}}},
            {"status": 200, "body": {"id": f"gen-{marker}", "error": {"code": 502, "message": marker}}},
        ])

        self.assertEqual(run.returncode, 1, run.stderr)
        result, = json.loads(run.stdout)["results"]
        first, reflected = result["failures"]
        self.assertEqual([first["category"], reflected["category"]], ["provider_error", "provider_error"])
        self.assertEqual(first["generation_id"], "gen-8421")
        self.assertNotIn(marker, run.stdout + run.stderr)
        self.assertEqual(len(self.uploads()), 2)

    def test_choices_do_not_hide_private_text_elsewhere_in_the_completion(self):
        pdf = self.pdf("First page", "Second page", "Third page")
        destination = self.root / "report.json"
        failure = "private_completion_error_marker"
        debug = "private_completion_debug_marker"
        run = self.diagnose(pdf, extra_flags=("--save-report", destination), responses=[
            {"status": 200, "body": {
                **completion("", finish_reason="error"), "id": f"gen-{failure}",
                "error": {"message": failure},
            }},
            {"status": 200, "body": {
                **completion("", finish_reason="error"), "id": "gen-8421", "error": {"message": "Unavailable"},
            }},
            {"status": 200, "body": {**completion(""), "debug": debug}, "headers": {"x-request-id": f"req_{debug}"}},
        ])

        self.assertEqual(run.returncode, 1, run.stderr)
        saved = destination.read_text(encoding="utf-8")
        self.assertNotIn(failure, run.stdout + run.stderr + saved)
        self.assertNotIn(debug, run.stdout + run.stderr + saved)
        self.assertEqual(json.loads(saved), json.loads(run.stdout))
        result, = json.loads(saved)["results"]
        self.assertEqual([item["category"] for item in result["failures"]], [
            "provider_error", "provider_error", "empty_response",
        ])
        self.assertEqual(result["failures"][1]["generation_id"], "gen-8421")

    def test_omits_ids_that_echo_malformed_completion_or_http_error_content(self):
        pdf = self.pdf("Page one", "Page two", "Page three", "Page four")
        multi = "private_extra_choice_marker"
        malformed = "private_malformed_content_marker"
        raw_error = "private_non_json_error_marker"
        envelope_error = "private_error_envelope_marker"
        many_choices = completion(multi)
        many_choices["id"] = f"gen-{multi}"
        many_choices["choices"].append(completion()["choices"][0])
        bad_content = completion({"text": malformed})
        bad_content["id"] = f"gen-{malformed}"
        replies = [
            {"status": 200, "body": many_choices},
            {"status": 200, "body": bad_content},
            {"status": 403, "raw": raw_error, "headers": {"x-request-id": f"req-{raw_error}"}},
            {
                "status": 403,
                "body": {"error": {"message": "Forbidden"}, "debug": envelope_error},
                "headers": {"x-request-id": f"req-{envelope_error}"},
            },
        ]
        for json_output in (True, False):
            with self.subTest(json_output=json_output):
                run = self.diagnose(pdf, OPENAI_LOG="debug", json_output=json_output, responses=replies)
                self.assertEqual(run.returncode, 1, run.stderr)
                self.assertEqual(len(self.uploads()), 4)
                if json_output:
                    result, = json.loads(run.stdout)["results"]
                    self.assertEqual([failure["category"] for failure in result["failures"]],
                                     ["provider_error"] * 4)
                for marker in (multi, malformed, raw_error, envelope_error):
                    self.assertNotIn(marker, run.stdout + run.stderr)

    def test_progress_failure_stops_before_page_and_reports_its_own_reason(self):
        pdf = self.pdf("Accepted", "Refused", "Unattempted")
        responses = [
            {"status": 200, "body": completion()},
            {"status": 200, "body": completion(refusal="private rejected text")},
        ]
        run = self.diagnose(
            pdf, responses=responses, TEST_PROGRESS_ERROR_BEFORE_PAGE="3",
        )
        self.assertEqual(run.returncode, 1, run.stderr)
        result, = json.loads(run.stdout)["results"]
        self.assertEqual(result["unattempted_ranges"], [{
            "start": 3, "end": 3, "reason": "Could not report OCR progress.",
        }])
        self.assertEqual(result["error"], "OpenRouter refused to transcribe the page.")
        self.assertEqual([failure["page"] for failure in result["failures"]], [2])
        self.assertNotIn("private", run.stdout + run.stderr)
        self.assertEqual(len(self.uploads()), 2)
