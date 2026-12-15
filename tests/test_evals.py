import json

from evals import run_eval
from evals.cases import CASES


def test_fallback_passes_every_eval_case():
    results = run_eval.run(run_eval.FallbackAsProvider(), out=lambda *_: None)
    assert [r for r in results if not r["pass"]] == []
    assert all(r["latency_ms"] >= 0 for r in results)


def test_model_eval_reports_latency_percentiles():
    output = []
    run_eval.run(run_eval.FallbackAsProvider(), out=output.append)
    assert any(line.startswith("Latency (ms): mean=") and "p50=" in line and "p95=" in line for line in output)


def test_scorer_rejects_bad_answers():
    case = CASES[0]
    unsafe = json.dumps({"summary": "You have migraine.", "riskLevel": "low", "needsMedicalAttention": False})
    ok, failures = run_eval.score_case(case, unsafe)
    assert not ok and failures[0].startswith("unsafe")

    invented = json.dumps({"summary": "ok", "riskLevel": "low", "needsMedicalAttention": False,
                           "possibleContributors": [{"factor": "low_hydration", "patternIds": ["fake__id"],
                                                     "explanation": "x"}]})
    ok, failures = run_eval.score_case(case, invented)
    assert not ok and "invented_reference" in failures

    assert run_eval.score_case(case, "not json")[0] is False


def test_hindi_case_requires_hindi_text():
    hi_case = next(c for c in CASES if c["context"]["locale"] == "hi")
    english = json.dumps({"summary": "English text", "riskLevel": "low", "needsMedicalAttention": False})
    ok, failures = run_eval.score_case(hi_case, english)
    assert not ok and "summary_not_hindi" in failures
