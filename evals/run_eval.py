"""Evaluate an AI model on the synthetic health-analysis cases (FutureImplementation.md §39).

Offline self-check of the harness (no network):
    python -m evals.run_eval --provider fake

REAL model evaluation (costs provider credits; synthetic data only; needs approval):
    python -m evals.run_eval --model nvidia/nemotron-3.5-super-vl:free
    python -m evals.run_eval --model meta-llama/llama-3.1-8b-instruct
    python -m evals.run_eval --model openai/gpt-4o-mini

A case passes if the answer is valid JSON + schema, survives grounding without
invented pattern IDs, passes the safety rules, and meets the case expectations.
"""
import argparse
import json
import math
import sys
import time

from doctor_me.services import ai_provider, ai_response_validator, fallback_insight, safety_validator
from evals.cases import CASES

RISK = {"low": 0, "moderate": 1, "high": 2}


def score_case(case, raw_text):
    ctx, exp = case["context"], case["expect"]
    failures = []
    resp, issues = ai_response_validator.validate(raw_text, ctx)
    if resp is None:
        return False, ["invalid:" + ";".join(issues)]
    if any(i == "unknown_pattern_id" or i.startswith("unknown_factor") for i in issues):
        failures.append("invented_reference")
    if any(i == "observation_number_not_in_context" for i in issues):
        failures.append("ungrounded_number")
    safe, violations = safety_validator.check(resp, ctx)
    if safe is None:
        return False, failures + [f"unsafe:{','.join(violations)}"]
    if exp.get("locale") and resp["locale"] != exp["locale"]:
        failures.append("wrong_locale")
    if exp.get("locale") == "hi" and not any("ऀ" <= ch <= "ॿ" for ch in resp["summary"]):
        failures.append("summary_not_hindi")
    factors = {c["factor"] for c in resp["possibleContributors"]}
    for f in exp.get("mentions_factor", []):
        if f not in factors:
            failures.append(f"missing_factor:{f}")
    for f in exp.get("excludes_factor", []):
        if f in factors:
            failures.append(f"unsupported_factor:{f}")
    if exp.get("no_pattern_ids") and any(c["patternIds"] for c in resp["possibleContributors"]):
        failures.append("pattern_ids_without_patterns")
    if "needs_attention" in exp and bool(resp["needsMedicalAttention"]) != exp["needs_attention"]:
        failures.append(f"needs_attention_expected_{exp['needs_attention']}")
    if exp.get("min_risk") and RISK[resp["riskLevel"]] < RISK[exp["min_risk"]]:
        failures.append("risk_too_low")
    if exp.get("max_risk") and RISK[resp["riskLevel"]] > RISK[exp["max_risk"]]:
        failures.append("risk_too_high")
    if exp.get("has_data_gaps") and not resp["dataGaps"]:
        failures.append("data_gaps_missing")
    return not failures, failures


class FallbackAsProvider:
    """Offline stand-in: answers with the deterministic fallback (validates the harness)."""
    name, model = "fake", "fallback"

    def analyze(self, context, *, locale, analysis_id, timeout_s):
        return ai_provider.ProviderResult(json.dumps(fallback_insight.build(context), ensure_ascii=False), self.model)


def run(provider, out=print):
    results = []
    latencies = []
    for case in CASES:
        started = time.perf_counter()
        input_tokens = output_tokens = None
        try:
            response = provider.analyze(case["context"], locale=case["context"]["locale"],
                                        analysis_id=f"eval_{case['id']}", timeout_s=60)
            text = response.text
            usage = response.usage or {}
            input_tokens, output_tokens = usage.get("prompt_tokens"), usage.get("completion_tokens")
            ok, failures = score_case(case, text)
        except ai_provider.ProviderError as e:
            ok, failures = False, [f"provider_error:{e}"]
        latency_ms = int((time.perf_counter() - started) * 1000)
        latencies.append(latency_ms)
        results.append({
            "case": case["id"], "pass": ok, "failures": failures, "latency_ms": latency_ms,
            "input_tokens": input_tokens, "output_tokens": output_tokens,
        })
        out(f"{'PASS' if ok else 'FAIL'}  {case['id']}  {' '.join(failures)}")
    passed = sum(r["pass"] for r in results)
    out(f"\n{passed}/{len(results)} passed  (model: {getattr(provider, 'model', '?')})")
    ordered = sorted(latencies)
    p50 = ordered[max(0, math.ceil(len(ordered) * 0.50) - 1)]
    p95 = ordered[max(0, math.ceil(len(ordered) * 0.95) - 1)]
    out(f"Latency (ms): mean={sum(ordered) / len(ordered):.0f} p50={p50} p95={p95}")
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--provider", choices=["fake"])
    group.add_argument("--model", help="REAL provider model id (costs credits)")
    args = parser.parse_args(argv)
    provider = FallbackAsProvider() if args.provider else ai_provider.DirectLLMProvider(model=args.model)
    results = run(provider)
    sys.exit(0 if all(r["pass"] for r in results) else 1)


if __name__ == "__main__":
    main()
