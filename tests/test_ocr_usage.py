import json
import unittest
import pymupdf

from test_ocr import KEY, MODEL, OCRCliFixture, completion


def reply(*, content="Transcription", usage=None, finish_reason="stop", refusal=None):
    body = completion(content, finish_reason=finish_reason, refusal=refusal)
    if usage is not None:
        body["usage"] = usage
    return {"status": 200, "body": body}


def decimal_price_reply(field, price):
    body = completion()
    body["usage"] = {
        field: "exact-number", "cost_details": {"upstream_inference_cost": 0.05}, "file_parser_fee": 2,
    }
    return {"status": 200, "raw": json.dumps(body).replace('"exact-number"', price)}


class OCRUsageTests(OCRCliFixture, unittest.TestCase):
    def test_charged_refusal_retains_safe_usage_before_validation(self):
        pdf = self.pdf("Nonblank source")
        responses = [reply(content=None, refusal=f"secret refusal {KEY}", usage={
            "prompt_tokens": 11, "completion_tokens": 2, "total_tokens": 13, "cost": 0.10,
        })]
        run = self.ocr("--yes", pdf, responses=responses)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(len(self.uploads()), 1)
        report = json.loads(run.stdout)
        result, = report["results"]
        self.assertEqual(result["failures"][0]["usage"], {
            "input_tokens": 11, "output_tokens": 2, "total_tokens": 13, "cost": "0.1",
        })
        self.assertEqual(result["page_usage"][0]["usage"], result["failures"][0]["usage"])
        for scope in (result, report["batch"]):
            usage = scope["usage"]
            self.assertEqual(usage["submitted_pages"], 1)
            self.assertEqual(usage["cost"], {
                "kind": "charge", "value": "0.1", "reported_pages": 1, "subtotal": False,
            })
        self.assertNotIn("secret refusal", run.stdout + run.stderr)
        self.assertNotIn(KEY, run.stdout + run.stderr)

        human = self.run_cli("ocr", "--yes", "--model", MODEL, pdf, responses=responses)
        self.assertEqual(human.returncode, 1, human.stderr)
        self.assertEqual(human.stdout.count("Reported charge: $0.10 (1/1 pages)."), 2)
        self.assertEqual(human.stdout.count("Input tokens: 11 (1/1 pages)."), 2)
        self.assertIn(
            "  Page 1 (finish reason stop, input tokens 11, output tokens 2, total tokens 13, charge $0.10).",
            human.stdout,
        )

    def reports(self, *pdfs, responses, status=0, provider="openrouter", uploads=None, **env):
        if provider == "deepinfra":
            env = {
                "DEEPINFRA_API_KEY": KEY,
                "TEST_CATALOGUE_URL": "https://api.deepinfra.com/v1/models?filter=with_meta",
                "TEST_CATALOGUE": json.dumps({"data": [{
                    "id": MODEL, "metadata": {"tags": ["chat", "vision"]},
                }]}),
                **env,
            }
        args = ("ocr", "--yes", "--overwrite", "--provider", provider, "--model", MODEL, *pdfs)
        machine = self.run_cli(*args, "--json", responses=responses, **env)
        self.assertEqual(machine.returncode, status, machine.stdout + machine.stderr)
        expected_uploads = len(responses) if uploads is None else uploads
        self.assertEqual(len(self.uploads()), expected_uploads)
        human = self.run_cli(*args, responses=responses, **env)
        self.assertEqual(human.returncode, status, human.stdout + human.stderr)
        self.assertEqual(len(self.uploads()), expected_uploads)
        return json.loads(machine.stdout), human.stdout

    def assert_cost(self, report, text, *, value, coverage, average, shown, kind="charge", uncertain=False):
        reporting, submitted = coverage
        for scope in (*report["results"], report["batch"]):
            usage = scope["usage"]
            self.assertEqual(usage["submitted_pages"], submitted)
            self.assertEqual(usage["uncertain_spend"], uncertain)
            self.assertEqual(usage["cost_per_submitted_page"], average)
            self.assertEqual(usage["cost"], {
                "kind": kind, "value": value, "reported_pages": reporting,
                "subtotal": value is not None and (uncertain or reporting < submitted),
            })
        self.assertEqual(text.count(f"Submitted pages: {submitted}."), 2)
        self.assertEqual(text.count(f"Reported {kind}{shown} ({reporting}/{submitted} pages)."), 2)
        self.assertEqual(text.count("Spend uncertain:"), 2 if uncertain else 0)
        self.assertEqual(text.count(f"Reported {kind} per submitted page:"), 2 if average is not None else 0)

    def test_usage_from_billable_empty_and_truncated_replies_is_retained(self):
        pdf = self.pdf("Nonblank scan", "A long page")
        responses = [
            reply(content="", usage={"prompt_tokens": 8, "cost": 0.10}),
            reply(finish_reason="length", usage={"completion_tokens": 1, "cost": 0.20}),
        ]
        report, text = self.reports(pdf, responses=responses, status=1)
        result, = report["results"]
        self.assertEqual([row["page"] for row in result["failures"]], [1, 2])
        self.assertEqual([row["usage"]["cost"] for row in result["failures"]], ["0.1", "0.2"])
        self.assertIsNone(result["failures"][0]["usage"]["output_tokens"])
        self.assertIsNone(result["failures"][1]["usage"]["input_tokens"])
        self.assertIn("  Page 1 (finish reason stop, input tokens 8, charge $0.10).", text)
        self.assertIn("  Page 2 (finish reason length, output tokens 1, charge $0.20).", text)
        self.assert_cost(report, text, value="0.3", coverage=(2, 2), average="0.15", shown=": $0.30")
        for scope in (result, report["batch"]):
            self.assertEqual(scope["usage"]["input_tokens"], {"value": 8, "reported_pages": 1, "subtotal": True})
            self.assertEqual(scope["usage"]["output_tokens"], {"value": 1, "reported_pages": 1, "subtotal": True})
        self.assertEqual(text.count("Input tokens subtotal: 8 (1/2 pages)."), 2)
        self.assertEqual(text.count("Output tokens subtotal: 1 (1/2 pages)."), 2)

    def test_exact_cost_and_estimate_use_only_provider_total(self):
        pdf = self.pdf("First", "Second")
        for provider, field, kind in (
            ("openrouter", "cost", "charge"), ("deepinfra", "estimated_cost", "estimate"),
        ):
            with self.subTest(provider=provider):
                responses = [decimal_price_reply(field, price) for price in ("0.10", "0.20")]
                flags = ("--pdf-engine", "mistral-ocr") if provider == "openrouter" else ()
                report, text = self.reports(pdf, *flags, provider=provider, responses=responses)
                self.assert_cost(
                    report, text, kind=kind, value="0.30", coverage=(2, 2), average="0.15", shown=": $0.30",
                )

    def test_batch_average_uses_submitted_pages_and_decimal_source_precision(self):
        first = self.pdf("First page", "Second page")
        later = self.pdf("Another document", name="later")
        responses = [
            decimal_price_reply("cost", price)
            for price in (
                "0.100000000000000000000000000001",
                "0.20",
                "0.599999999999999999999999999999",
            )
        ]
        report, text = self.reports(first, later, responses=responses)
        for scope, submitted, total, average in (
            (report["results"][0], 2, "0.300000000000000000000000000001", "0.1500000000000000000000000000005"),
            (report["results"][1], 1, "0.599999999999999999999999999999", "0.599999999999999999999999999999"),
            (report["batch"], 3, "0.900000000000000000000000000000", "0.300000000000000000000000000000"),
        ):
            usage = scope["usage"]
            self.assertEqual(usage["submitted_pages"], submitted)
            self.assertEqual(usage["cost"]["value"], total)
            self.assertEqual(usage["cost_per_submitted_page"], average)
        self.assertIn("Reported charge: $0.90 (3/3 pages).", text)
        self.assertIn("Reported charge per submitted page: $0.30.", text)

    def test_cost_average_preserves_terminating_digits_and_bounds_repeating_values(self):
        for pages, price, expected in (
            (8, "0.100000000000000000000000000001", "0.012500000000000000000000000000125"),
            (3, "0.10", "0.03333333333333333333333333333"),
        ):
            with self.subTest(pages=pages):
                pdf = self.pdf(*("Synthetic source",) * pages, name=f"rate-{pages}")
                responses = [decimal_price_reply("cost", price)] + [reply(usage={"cost": 0})] * (pages - 1)
                report, text = self.reports(pdf, responses=responses)
                self.assert_cost(
                    report, text, value=price, coverage=(pages, pages), average=expected, shown=": $0.10",
                )

    def test_out_of_range_cost_does_not_interrupt_transcription_or_hide_valid_cost(self):
        pdf = self.pdf("First page", "Second page", "Third page")
        responses = [
            decimal_price_reply("cost", price)
            for price in ("1e1000000", "0.20", "1e-1000000")
        ]
        report, text = self.reports(pdf, responses=responses)
        result, = report["results"]
        self.assertEqual(result["page_counts"]["transcribed"], 3)
        self.assertTrue((self.root / "study.md").is_file())
        self.assert_cost(
            report, text, value="0.20", coverage=(1, 3), average=None,
            shown=" subtotal: $0.20", uncertain=True,
        )

    def test_unusable_token_fields_do_not_hide_charges_or_break_reports(self):
        pdf = self.pdf("First page", "Second page")
        responses = []
        for price in (0.10, 0.20):
            body = completion()
            body["usage"] = {"prompt_tokens": 4, "total_tokens": "oversized-token-count", "cost": price}
            raw = json.dumps(body).replace('"oversized-token-count"', "9" * 4300)
            responses.append({"status": 200, "raw": raw})

        report, text = self.reports(pdf, responses=responses)
        self.assertTrue((self.root / "study.md").is_file())
        self.assert_cost(report, text, value="0.3", coverage=(2, 2), average="0.15", shown=": $0.30")
        for scope in (*report["results"], report["batch"]):
            self.assertEqual(scope["usage"]["input_tokens"], {"value": 8, "reported_pages": 2, "subtotal": False})
            self.assertEqual(scope["usage"]["total_tokens"], {"value": None, "reported_pages": 0, "subtotal": False})
        self.assertEqual(text.count("Total tokens: unavailable (0/2 pages)."), 2)

    def test_distinct_priced_retries_and_replayed_generation(self):
        pdf = self.pdf("One submitted page")
        for first_id, expected, displayed in (
            ("gen-first-attempt", "0.2", "$0.20"), ("gen-final-attempt", "0.1", "$0.10"),
        ):
            with self.subTest(first_id=first_id):
                first = {"status": 502, "body": {
                    "id": first_id, "usage": {"total_tokens": 13, "cost": 0.10},
                    "error": {"message": "Private retry message"},
                }}
                last = reply(usage={"total_tokens": 13, "cost": 0.10})
                last["body"]["id"] = "gen-final-attempt"
                report, text = self.reports(pdf, responses=[first, last])
                self.assert_cost(report, text, value=expected, coverage=(1, 1), average=expected, shown=f": {displayed}")
                for scope in (*report["results"], report["batch"]):
                    self.assertEqual(scope["usage"]["total_tokens"], {
                        "value": 26 if expected == "0.2" else 13, "reported_pages": 1, "subtotal": False,
                    })

    def test_reused_generation_id_distinguishes_different_usage_from_decimal_replay(self):
        pdf = self.pdf("One submitted page")
        for first_cost, total, tokens in (("0", "0.2", 22), ("0.200", "0.200", 11)):
            with self.subTest(first_cost=first_cost):
                raw = '{"id":"gen-reused","usage":{"total_tokens":11,"cost":' + first_cost + '}}'
                first = {"status": 502, "raw": raw}
                last = reply(usage={"total_tokens": 11, "cost": 0.20})
                last["body"]["id"] = "gen-reused"
                report, text = self.reports(pdf, responses=[first, last])
                self.assert_cost(
                    report, text, value=total, coverage=(1, 1), average=total, shown=": $0.20",
                )
                for scope in (*report["results"], report["batch"]):
                    self.assertEqual(scope["usage"]["total_tokens"]["value"], tokens)

    def test_request_id_identifies_replayed_usage_without_a_generation_id(self):
        pdf = self.pdf("One submitted page")
        retry = {
            "status": 502, "headers": {"x-request-id": "req_replayed"},
            "body": {"usage": {"total_tokens": 11, "cost": 0.10}, "error": {"message": "Fixture retry"}},
        }
        last = reply(usage={"total_tokens": 22, "cost": 0.20})
        del last["body"]["id"]
        last["headers"] = {"x-request-id": "req_final"}

        report, text = self.reports(pdf, responses=[retry, retry, last])
        self.assert_cost(report, text, value="0.3", coverage=(1, 1), average="0.3", shown=": $0.30")
        for scope in (*report["results"], report["batch"]):
            self.assertEqual(scope["usage"]["total_tokens"]["value"], 33)

    def test_retry_billing_uncertainty_is_independent_of_page_coverage(self):
        pdf = self.pdf("One submitted page")
        for earlier, uncertain in (
            ({"status": 502, "body": {"error": {"message": "Unknown charge"}}}, True),
            ({"timeout": True}, True),
            ({"status": 502, "body": {"usage": {"cost": 0}}}, False),
            ({"connection_failure": True}, False),
        ):
            with self.subTest(earlier=earlier):
                report, text = self.reports(pdf, responses=[earlier, reply(usage={"cost": 0.20})])
                self.assert_cost(
                    report, text, value="0.2", coverage=(1, 1), average=None if uncertain else "0.2",
                    shown=" subtotal: $0.20" if uncertain else ": $0.20", uncertain=uncertain,
                )

    def test_failed_proxy_negotiation_before_priced_retry_leaves_no_uncertain_spend(self):
        pdf = self.pdf("One submitted page")
        responses = [{"proxy_failure": True}, reply(usage={"cost": 0.20})]
        report, text = self.reports(pdf, responses=responses)
        self.assert_cost(
            report, text, value="0.2", coverage=(1, 1), average="0.2", shown=": $0.20",
        )

    def test_missing_and_zero_fields_report_independent_coverage(self):
        pdf = self.pdf("One submitted page")
        for provider, field, kind in (
            ("openrouter", "cost", "charge"), ("deepinfra", "estimated_cost", "estimate"),
        ):
            with self.subTest(provider=provider, fields="explicit zeros"):
                responses = [reply(usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, field: 0})]
                report, text = self.reports(pdf, provider=provider, responses=responses)
                self.assert_cost(report, text, value="0", coverage=(1, 1), average="0", shown=": $0.00", kind=kind)
                for scope in (*report["results"], report["batch"]):
                    for name in ("input_tokens", "output_tokens", "total_tokens"):
                        self.assertEqual(scope["usage"][name], {"value": 0, "reported_pages": 1, "subtotal": False})
                self.assertEqual(text.count("Input tokens: 0 (1/1 pages)."), 2)
            with self.subTest(provider=provider, fields="total only"):
                responses = [reply(usage={"total_tokens": 17})]
                report, text = self.reports(pdf, provider=provider, responses=responses)
                self.assert_cost(
                    report, text, value=None, coverage=(0, 1), average=None, shown=": unavailable",
                    kind=kind, uncertain=True,
                )
                for scope in (*report["results"], report["batch"]):
                    usage = scope["usage"]
                    self.assertEqual(usage["total_tokens"], {"value": 17, "reported_pages": 1, "subtotal": False})
                    for name in ("input_tokens", "output_tokens"):
                        self.assertEqual(usage[name], {"value": None, "reported_pages": 0, "subtotal": False})
                self.assertEqual(text.count("Input tokens: unavailable (0/1 pages)."), 2)
                self.assertEqual(text.count("Output tokens: unavailable (0/1 pages)."), 2)
                self.assertEqual(text.count("Total tokens: 17 (1/1 pages)."), 2)

    def test_only_local_encoding_failure_submits_no_page(self):
        pdf = self.root / "landscape.pdf"
        with pymupdf.open() as document:
            document.new_page(width=600, height=360)
            document.save(pdf)
        report, text = self.reports(
            pdf, provider="deepinfra", responses=[], status=1, TEST_PNG_ENCODING_FAILURE="1",
        )
        result, = report["results"]
        self.assertEqual(result["page_counts"]["failed"], 1)
        self.assertEqual(result["page_usage"], [])
        self.assertNotIn("usage", result["failures"][0])
        self.assert_cost(
            report, text, value=None, coverage=(0, 0), average=None, shown=": unavailable", kind="estimate",
        )

    def test_four_page_partial_uses_three_submitted_for_coverage_and_average(self):
        pdf = self.pdf("Accepted", None, "Rejected", "Cancelled before processing")
        for blank_cost, value, coverage, average, shown in (
            ({}, "0.25", (2, 3), None, " subtotal: $0.25"),
            ({"cost": 0.05}, "0.30", (3, 3), "0.10", ": $0.30"),
        ):
            with self.subTest(blank_cost=blank_cost):
                responses = [
                    reply(usage={"cost": 0.10}),
                    reply(content="", usage=blank_cost),
                    reply(finish_reason="length", usage={"cost": 0.15}),
                ]
                report, text = self.reports(
                    pdf, responses=responses, status=1, TEST_INTERRUPT_BEFORE_PAGE="4",
                )
                result, = report["results"]
                self.assertEqual(result["page_counts"], {
                    "transcribed": 1, "verified_blank": 1, "failed": 1, "unattempted": 1,
                })
                self.assertEqual(result["failed_ranges"], [[3, 4]])
                self.assertEqual([page["page"] for page in result["page_usage"]], [1, 2, 3])
                self.assertEqual(result["failures"][0]["usage"]["cost"], "0.15")
                self.assert_cost(
                    report, text, value=value, coverage=coverage, average=average,
                    shown=shown, uncertain=not blank_cost,
                )

    def test_submitted_timeout_marks_only_its_document_and_batch_uncertain(self):
        first = self.pdf("Retry after a possibly charged timeout")
        later = self.pdf("Another physical page numbered one", name="later")
        responses = [{"timeout": True}, reply(usage={"cost": 0.10}), reply(usage={"cost": 0.20})]
        report, text = self.reports(first, later, responses=responses)
        first_usage, later_usage = [result["usage"] for result in report["results"]]
        self.assertTrue(first_usage["uncertain_spend"])
        self.assertIsNone(first_usage["cost_per_submitted_page"])
        self.assertFalse(later_usage["uncertain_spend"])
        self.assertEqual(later_usage["cost_per_submitted_page"], "0.2")
        usage = report["batch"]["usage"]
        self.assertEqual(usage["submitted_pages"], 2)
        self.assertEqual(usage["cost"], {
            "kind": "charge", "value": "0.3", "reported_pages": 2, "subtotal": True,
        })
        self.assertTrue(usage["uncertain_spend"])
        self.assertIsNone(usage["cost_per_submitted_page"])
        self.assertIn("Reported charge subtotal: $0.30 (2/2 pages).", text)
        self.assertEqual(text.count("Spend uncertain:"), 2)
