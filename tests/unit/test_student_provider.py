"""
tests/unit/test_student_provider.py — the AI provider interface (spec §5.4).

The behaviour under test is the Luxor lesson: when a model fails, the work is
retried, then handed to another model, and if everything fails the caller is
told clearly rather than left with a half-finished scan.
"""

from unittest.mock import patch

import pytest

import config
from services.student import provider


@pytest.fixture(autouse=True)
def _fast_and_clean(monkeypatch):
    """No real backoff sleeps, and no breaker state carried between tests."""
    monkeypatch.setattr(config, "STUDENT_AI_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")
    provider._breakers.clear()
    yield
    provider._breakers.clear()


def _ok(page_text="hello", confidence=0.9):
    def _call(prompt, media_bytes=None, media_type=None, model=None, timeout=None):
        return (
            {"page_text": page_text, "confidence": confidence},
            {"model": model, "provider": "gemini", "tokens_in": 1, "tokens_out": 2},
            10,
        )

    return _call


class TestPromptLoading:
    def test_extract_prompt_exists_on_disk(self):
        """Prompts are versioned files so a change is reviewable as a diff."""
        text = provider._load_prompt(provider.EXTRACT_PROMPT_VERSION)
        assert "confidence" in text and "page_text" in text

    def test_pdf_prompt_exists_on_disk(self):
        text = provider._load_prompt(provider.EXTRACT_PDF_PROMPT_VERSION)
        assert "pages" in text


class TestFallbackChain:
    def test_primary_success_does_not_touch_the_fallback(self):
        tried = []

        def call(prompt, media_bytes=None, media_type=None, model=None, timeout=None):
            tried.append(model)
            return (
                {"page_text": "ok", "confidence": 1.0},
                {"model": model, "provider": "gemini"},
                5,
            )

        with patch.object(provider, "_call_gemini", call):
            fields, meta = provider.extract_page(b"img", "image/jpeg")
        assert tried == [config.GEMINI_STUDENT_MODEL]
        assert meta["fell_back"] is False
        assert fields["page_text"] == "ok"

    def test_falls_back_to_the_second_model(self):
        tried = []

        def call(prompt, media_bytes=None, media_type=None, model=None, timeout=None):
            tried.append(model)
            if model == config.GEMINI_STUDENT_MODEL:
                raise provider.ProviderError("primary unavailable")
            return (
                {"page_text": "from fallback", "confidence": 0.8},
                {"model": model, "provider": "gemini"},
                5,
            )

        with patch.object(provider, "_call_gemini", call):
            fields, meta = provider.extract_page(b"img", "image/jpeg")

        assert config.GEMINI_STUDENT_FALLBACK_MODEL in tried
        assert meta["fell_back"] is True
        assert fields["page_text"] == "from fallback"

    def test_retries_each_model_before_moving_on(self):
        tried = []

        def call(prompt, media_bytes=None, media_type=None, model=None, timeout=None):
            tried.append(model)
            raise provider.ProviderError("down")

        with patch.object(provider, "_call_gemini", call):
            with pytest.raises(provider.ProviderUnavailable):
                provider.extract_page(b"img", "image/jpeg")

        # Two models x STUDENT_AI_MAX_ATTEMPTS attempts each.
        assert len(tried) == len(provider._model_chain()) * config.STUDENT_AI_MAX_ATTEMPTS

    def test_total_failure_raises_provider_unavailable(self):
        """The caller must be able to tell 'retry later' from 'bad input'."""

        def call(prompt, media_bytes=None, media_type=None, model=None, timeout=None):
            raise provider.ProviderError("down")

        with patch.object(provider, "_call_gemini", call):
            with pytest.raises(provider.ProviderUnavailable) as exc:
                provider.extract_page(b"img", "image/jpeg")
        assert "tried" in str(exc.value)

    def test_forced_primary_failure_switch_exercises_the_fallback(self, monkeypatch):
        """The switch that lets the fallback be proven against the real API."""
        monkeypatch.setattr(config, "STUDENT_AI_FORCE_PRIMARY_FAILURE", True)
        with pytest.raises(provider.ProviderError):
            provider._call_gemini("p", model=config.GEMINI_STUDENT_MODEL)

    def test_forced_failure_leaves_the_fallback_model_alone(self, monkeypatch):
        monkeypatch.setattr(config, "STUDENT_AI_FORCE_PRIMARY_FAILURE", True)
        with patch.object(provider, "requests") as req:
            req.post.return_value.ok = False
            req.post.return_value.status_code = 500
            req.post.return_value.json.return_value = {}
            with pytest.raises(provider.ProviderError) as exc:
                provider._call_gemini("p", model=config.GEMINI_STUDENT_FALLBACK_MODEL)
        assert "Forced failure" not in str(exc.value)


class TestCircuitBreaker:
    def test_opens_after_repeated_failures(self):
        breaker = provider._breaker_for("some-model")
        for _ in range(5):
            breaker.record_failure()
        assert breaker.is_open() is True

    def test_success_resets_it(self):
        breaker = provider._breaker_for("some-model")
        for _ in range(5):
            breaker.record_failure()
        breaker.record_success()
        assert breaker.is_open() is False

    def test_an_open_breaker_skips_that_model(self):
        provider._breaker_for(config.GEMINI_STUDENT_MODEL)._open = True
        provider._breaker_for(config.GEMINI_STUDENT_MODEL)._opened_at = 9e18  # far future
        tried = []

        def call(prompt, media_bytes=None, media_type=None, model=None, timeout=None):
            tried.append(model)
            return (
                {"page_text": "x", "confidence": 1.0},
                {"model": model, "provider": "gemini"},
                1,
            )

        with patch.object(provider, "_call_gemini", call):
            provider.extract_page(b"img", "image/jpeg")
        assert config.GEMINI_STUDENT_MODEL not in tried


class TestResponseHandling:
    def test_a_fenced_response_is_still_parsed(self):
        assert provider._parse_json_response('```json\n{"page_text":"ok"}\n```') == {
            "page_text": "ok"
        }

    def test_a_response_with_no_json_is_a_bad_response(self):
        with pytest.raises(provider.ProviderBadResponse):
            provider._parse_json_response("I'm afraid I can't do that")

    def test_truncated_json_is_a_bad_response(self):
        with pytest.raises(provider.ProviderBadResponse):
            provider._parse_json_response('{"page_text": "unterminated')

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ({"headings": "One heading"}, ["One heading"]),
            ({"headings": ["A", "B"]}, ["A", "B"]),
            ({"headings": None}, []),
            ({"headings": ["A", "  "]}, ["A"]),
        ],
    )
    def test_list_fields_are_normalised(self, raw, expected):
        """Models are inconsistent about list-vs-string; storage must not be."""
        assert provider.normalise_extraction(raw)["headings"] == expected

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ({"confidence": "0.4"}, 0.4),
            ({"confidence": 1.8}, 1.0),
            ({"confidence": -2}, 0.0),
            ({"confidence": "nonsense"}, 0.0),
            ({}, 0.0),
        ],
    )
    def test_confidence_is_clamped(self, raw, expected):
        assert provider.normalise_extraction(raw)["confidence"] == expected

    def test_missing_keys_become_empty_not_missing(self):
        fields = provider.normalise_extraction({})
        assert set(fields) == {
            "page_text",
            "headings",
            "formulas",
            "tables",
            "diagram_notes",
            "confidence",
        }

    def test_unsupported_media_type_is_refused(self):
        with pytest.raises(provider.ProviderError):
            provider._call_gemini("p", media_bytes=b"x", media_type="application/zip")


class TestPdfExtraction:
    def test_returns_one_entry_per_page(self):
        def call(prompt, media_bytes=None, media_type=None, model=None, timeout=None):
            return (
                {
                    "pages": [
                        {"page_text": "one", "confidence": 0.9},
                        {"page_text": "two", "confidence": 0.8},
                    ]
                },
                {"model": model, "provider": "gemini"},
                5,
            )

        with patch.object(provider, "_call_gemini", call):
            pages, _meta = provider.extract_pdf(b"%PDF-")
        assert [p["page_text"] for p in pages] == ["one", "two"]

    def test_no_pages_is_a_bad_response(self):
        def call(prompt, media_bytes=None, media_type=None, model=None, timeout=None):
            return ({"pages": []}, {"model": model, "provider": "gemini"}, 5)

        with patch.object(provider, "_call_gemini", call):
            with pytest.raises(provider.ProviderUnavailable):
                provider.extract_pdf(b"%PDF-")


class TestSolveProposal:
    """provider.solve_problem shapes a proposal; it never judges one.

    Every assertion here is about *shape*. Whether the maths is right is
    services/student/solve.py's job, and keeping that boundary clean is what
    stops a "well-formed" response being mistaken for a correct one.
    """

    def _call(self, payload):
        def call(prompt, media_bytes=None, media_type=None, model=None, timeout=None):
            return (payload, {"model": model, "provider": "gemini"}, 5)

        with patch.object(provider, "_call_gemini", call):
            return provider.solve_problem(b"jpeg", "image/jpeg")

    def test_a_well_formed_proposal_comes_back_normalised(self):
        fields, meta = self._call(
            {
                "problem": "Solve x^2 = 4",
                "problem_latex": "x^{2} = 4",
                "topic": "algebra",
                "steps": [
                    {"explain": "Set up", "expression": None},
                    {"explain": "Solve", "expression": "  solve(x**2 - 4, x)  "},
                ],
                "final_answer": "x = 2 or x = -2",
            }
        )
        assert fields["problem"] == "Solve x^2 = 4"
        assert fields["steps"][1]["expression"] == "solve(x**2 - 4, x)"
        assert fields["steps"][0]["expression"] is None
        assert meta["prompt_version"] == provider.SOLVE_PROMPT_VERSION

    def test_a_result_the_model_sent_is_dropped_here(self):
        """The model has no field for a number, at the earliest possible point.

        Stripping it in the provider rather than in the verifier means no code
        downstream has to remember that the field is untrustworthy.
        """
        fields, _meta = self._call(
            {
                "problem": "Multiply",
                "steps": [{"explain": "Times", "expression": "127 * 43", "result": "5000",
                           "verified": True}],
                "final_answer": "5000",
            }
        )
        assert "result" not in fields["steps"][0]
        assert "verified" not in fields["steps"][0]

    def test_a_declining_response_is_accepted_not_retried(self):
        """A blurry photo is an answer, not a malformed response."""
        fields, _meta = self._call(
            {"steps": [], "cannot_solve": "The photo is too dark to read the numbers"}
        )
        assert fields["steps"] == []
        assert "too dark" in fields["cannot_solve"]

    def test_no_steps_and_no_reason_is_a_bad_response(self):
        with pytest.raises(provider.ProviderUnavailable):
            self._call({"steps": []})

    def test_a_step_with_no_explanation_is_a_bad_response(self):
        with pytest.raises(provider.ProviderUnavailable):
            self._call({"steps": [{"explain": "", "expression": "1+1"}]})

    def test_steps_as_the_wrong_type_is_a_bad_response(self):
        with pytest.raises(provider.ProviderUnavailable):
            self._call({"steps": "solve it"})

    def test_normalise_survives_junk(self):
        """A model can return anything; this must not raise."""
        assert provider.normalise_solve(None)["steps"] == []
        assert provider.normalise_solve({"steps": ["not a dict", 7]})["steps"] == []
        assert provider.normalise_solve({"problem": "   "})["problem"] is None


class TestGradeAnswer:
    """provider.grade_answer fetches claims; it never fetches a score."""

    def _call(self, payload, points=("Point one", "Point two")):
        captured = {}

        def call(prompt, media_bytes=None, media_type=None, model=None, timeout=None):
            captured["prompt"] = prompt
            return (payload, {"model": model, "provider": "gemini"}, 5)

        with patch.object(provider, "_call_gemini", call):
            claims, meta = provider.grade_answer("The question", list(points), "The answer")
        return claims, meta, captured

    def test_claims_come_back_normalised(self):
        claims, meta, _ = self._call(
            {
                "claims": [
                    {"point_index": 0, "met": True, "evidence": "  the answer  ", "note": ""},
                    {"point_index": 1, "met": False, "evidence": "", "note": "Not mentioned."},
                ]
            }
        )
        assert claims[0]["evidence"] == "the answer"
        assert claims[0]["note"] is None
        assert claims[1]["note"] == "Not mentioned."
        assert meta["prompt_version"] == provider.GRADE_PROMPT_VERSION

    def test_a_model_supplied_score_is_dropped_at_the_boundary(self):
        """There is no path by which a model's own score could be used.

        It is removed here rather than ignored downstream, so no later code
        has to remember that the field exists and is worthless.
        """
        claims, _meta, _ = self._call(
            {"claims": [{"point_index": 0, "met": True, "evidence": "x", "score": 1.0,
                         "grade": "A", "correct": True}]}
        )
        assert set(claims[0]) == {"point_index", "met", "evidence", "note"}

    def test_the_points_are_numbered_in_the_prompt(self):
        """point_index has to mean something unambiguous on the way back."""
        _claims, _meta, captured = self._call(
            {"claims": [{"point_index": 0, "met": False}]}, points=("Alpha", "Beta")
        )
        assert "0. Alpha" in captured["prompt"]
        assert "1. Beta" in captured["prompt"]

    def test_an_out_of_range_index_is_discarded(self):
        claims, _meta, _ = self._call(
            {"claims": [{"point_index": 7, "met": True, "evidence": "x"},
                        {"point_index": 0, "met": True, "evidence": "y"}]}
        )
        assert [c["point_index"] for c in claims] == [0]

    def test_no_claims_is_a_bad_response(self):
        with pytest.raises(provider.ProviderUnavailable):
            self._call({"claims": []})

    def test_claims_of_the_wrong_type_is_a_bad_response(self):
        with pytest.raises(provider.ProviderUnavailable):
            self._call({"claims": "all good"})

    def test_normalise_survives_junk(self):
        assert provider.normalise_claims(None, 2) == []
        assert provider.normalise_claims({"claims": ["x", 7, None]}, 2) == []


class TestStubs:
    def test_grade_answer_is_implemented(self):
        """It was the last explicit stub in this module until Phase 4c."""
        assert callable(provider.grade_answer)
        with patch.object(provider, "_call_gemini") as call:
            call.return_value = (
                {"claims": [{"point_index": 0, "met": False}]},
                {"model": "m", "provider": "gemini"},
                5,
            )
            claims, _meta = provider.grade_answer("q", ["a point"], "an answer")
        assert claims == [{"point_index": 0, "met": False, "evidence": "", "note": None}]

    def test_generate_items_is_implemented(self):
        """The Phase 3 counterpart: it must no longer be a stub."""
        with patch.object(provider, "_call_gemini") as call:
            call.return_value = (
                {
                    "cards": [{"type": "basic", "front": "f", "back": "b", "source_quote": "q"}],
                    "exercises": [],
                },
                {"model": "m", "provider": "gemini"},
                5,
            )
            raw, meta = provider.generate_items("some passage text")
        assert raw["cards"] and meta["prompt_version"] == provider.GENERATE_PROMPT_VERSION
