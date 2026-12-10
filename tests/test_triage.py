"""Triage: prompt blinding, parser, money gate, resumable runner, clients, metrics, gold split, benchmark.

No test reaches a model provider: every client is a fake, and a guard fails any test that would
build a real ChatClient by accident.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path

import pytest

from disprot_curation.intake import queue as q
from disprot_curation.triage import benchmark, budget, clients, gold, metrics as m, pricing, prompts, runner
from disprot_curation.triage.parser import PARSE_ERROR, parse_reply

FIXTURES = Path(__file__).parent / "fixtures" / "triage"
MODEL = "deepseek-v4-flash"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Own data/ folder; no real client can be built."""
    monkeypatch.setenv("DISPROT_CURATION_DATA", str(tmp_path / "data"))

    def refuse(*args, **kwargs):
        raise AssertionError("a real ChatClient was built in a test")

    monkeypatch.setattr(runner, "ChatClient", refuse)
    return tmp_path


# ── fakes ────────────────────────────────────────────────────────────────────────────────────


class FakeClient:
    """Answers by title; can fail first and succeed later, or raise a provider error."""

    def __init__(self, replies: dict, model: str = MODEL, completion_tokens: int = 50):
        self.replies = {k: list(v) if isinstance(v, list) else [v] for k, v in replies.items()}
        self.model = model
        self.spec = clients.model_spec(model)
        self.completion_tokens = completion_tokens
        self.calls: list[list[dict]] = []

    def settings(self) -> dict:
        return {"max_tokens": 6000, "temperature": 0.0, "json_mode": True}

    def chat(self, messages):
        self.calls.append(messages)
        title = messages[1]["content"].splitlines()[0].removeprefix("Title: ")
        queue = self.replies[title]
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        return clients.ChatResponse(content=reply, reasoning_content=None, prompt_tokens=1000,
                                    completion_tokens=self.completion_tokens, cache_hit_tokens=600,
                                    finish_reason="stop", served_model="deepseek-v4.1-flash")

    def close(self):
        pass


def answer(label: str, **hints) -> str:
    return json.dumps({"classification": label, "rationale": f"because {label}", **hints})


def record(pmid: str, title: str | None = None, abstract: str = "An abstract.") -> dict:
    return {"pmid": pmid, "title": title or f"Paper {pmid}", "journal": "Invented Journal", "year": 2026,
            "abstract": abstract}


def criteria() -> tuple[str, str]:
    return prompts.load_criteria()


def paid_args(**overrides) -> argparse.Namespace:
    base = dict(model=MODEL, estimate=False, max_usd=1.0, confirm=True, price_in=None, price_out=None, workers=2,
                max_tokens=6000, reasoning_effort="high", no_thinking=False, criteria=None)
    base.update(overrides)
    return argparse.Namespace(**base)


# ── prompt ───────────────────────────────────────────────────────────────────────────────────


def test_prompt_carries_criteria_verbatim_and_only_four_fields():
    text, sha = criteria()
    leaky = {"pmid": "38159591", "title": "Disorder in protein Abc1", "abstract": "NMR shows residues 1-80 are disordered.",
             "journal": "Invented Journal", "year": 2024, "distriage_score": 0.6038533068, "distriage_rank": 17,
             "in_disprot": True, "label": "far_negative", "doi": "10.1234/leak", "pmcid": "PMC7654321",
             "llm_label": "not_relevant"}
    messages = prompts.build_messages(leaky, text)
    assert [x["role"] for x in messages] == ["system", "user"]
    assert text.strip() in messages[0]["content"]
    assert prompts.PREAMBLE in messages[0]["content"] and prompts.OUTPUT_RULES in messages[0]["content"]
    assert messages[1]["content"] == ("Title: Disorder in protein Abc1\nJournal: Invented Journal\nYear: 2024\n\n"
                                      "Abstract:\nNMR shows residues 1-80 are disordered.")
    everything = "\n".join(x["content"] for x in messages)
    for leak in ("38159591", "0.6038", "in_disprot", "10.1234/leak", "PMC7654321", "far_negative", "distriage_score"):
        assert leak not in everything, leak
    assert sha == hashlib.sha256(text.encode()).hexdigest() and len(sha) == 64


def test_prompt_handles_missing_fields():
    msg = prompts.user_message({"pmid": "1", "title": None, "abstract": ""})
    assert msg == "Title: (no title)\nJournal: (unknown journal)\nYear: (unknown year)\n\nAbstract:\n(no abstract available)"


def test_criteria_hash_changes_with_the_text():
    assert prompts.criteria_sha256("a") != prompts.criteria_sha256("a ")


def test_output_rules_name_every_class():
    for label in prompts.CLASSES:
        assert label in prompts.OUTPUT_RULES
        assert label in criteria()[0]


# ── parser ───────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("content, label, fallback", [
    (answer("curatable_experimental"), "curatable_experimental", False),
    ('```json\n{"classification": "not_relevant", "rationale": "clinical"}\n```', "not_relevant", True),
    ('<think>hmm, NMR?</think>{"classification": "prediction_only"}', "prediction_only", True),
    ('Here it is: {"classification": "Structure only missing residues", "rationale": "x"} done', "structure_only_missing_residues", True),
    ('{"classification": "undeterminable", "rationale": "no abstract"}', "undeterminable", False),
    ('{"classification": "curatable_experim', PARSE_ERROR, True),  # cut off mid-word
    ("I think this is not_relevant overall.", "not_relevant", True),
    ('{"classification": "positive"}', PARSE_ERROR, True),
    ("", PARSE_ERROR, True),
    (None, PARSE_ERROR, True),
])
def test_parser(content, label, fallback):
    reply = parse_reply(content)
    assert reply.classification == label
    assert reply.fallback_used is fallback


def test_parser_keeps_one_line_rationale_and_joins_hints():
    reply = parse_reply(json.dumps({"classification": "curatable_experimental", "rationale": "NMR\nand CD",
                                    "protein_hint": ["Abc1", "Def2"], "organism_hint": None, "method_hint": "NMR, CD"}))
    assert (reply.rationale, reply.protein_hint, reply.organism_hint, reply.method_hint) == (
        "NMR and CD", "Abc1; Def2", "", "NMR, CD")


# ── pricing and budget ───────────────────────────────────────────────────────────────────────


def test_rate_uses_listed_peak_price_or_explicit_override():
    rate = pricing.rate_for(MODEL)
    assert (rate.input_cache_miss, rate.output) == (0.30, 1.20) and "2026-09-15" in rate.source
    assert rate.cost(1_000_000, 0) == pytest.approx(0.30)
    assert rate.cost(1_000_000, 1_000_000, cache_hit_tokens=500_000) == pytest.approx(0.15 + 0.003 + 1.20)
    assert pricing.rate_for("glm-5.3-flash").output == 0.50
    assert pricing.rate_for(MODEL, 1.0, 2.0).output == 2.0
    with pytest.raises(pricing.UnknownPrice):
        pricing.rate_for("some-new-model")
    with pytest.raises(pricing.UnknownPrice):
        pricing.rate_for(MODEL, price_in=1.0)


def test_paid_runs_are_refused_without_cap_and_confirmation():
    with pytest.raises(budget.BudgetError, match="--max-usd"):
        budget.check_paid_run(0.10, None, confirm=True)
    with pytest.raises(budget.BudgetError, match="--confirm"):
        budget.check_paid_run(0.10, 1.0, confirm=False)
    with pytest.raises(budget.BudgetError, match="above the cap"):
        budget.check_paid_run(2.0, 1.0, confirm=True)
    with pytest.raises(budget.BudgetError):
        budget.check_paid_run(0.0, 0.0, confirm=True)
    budget.check_paid_run(0.5, 1.0, confirm=True)


def test_run_budget_reserves_worst_case_and_settles_actual():
    b = budget.RunBudget(1.0)
    assert b.reserve(0.6)
    assert not b.reserve(0.6) and b.refused == 1
    b.settle(0.6, 0.1)
    assert (b.spent, b.reserved) == (pytest.approx(0.1), 0.0)
    assert b.reserve(0.6)


def test_spend_log_is_append_only(isolated):
    budget.log_spend({"run_id": "a", "status": "started", "estimated_usd": 0.5})
    budget.log_spend({"run_id": "a", "status": "finished", "list_price_usd": 0.25})
    budget.log_spend({"run_id": "b", "status": "stopped_at_cap", "list_price_usd": 0.5})
    rows = list(csv.DictReader(budget.spend_log_path().open()))
    assert [r["status"] for r in rows] == ["started", "finished", "stopped_at_cap"]
    assert budget.total_logged_usd() == pytest.approx(0.75)


# ── runner ───────────────────────────────────────────────────────────────────────────────────


def test_runner_resumes_and_retries_only_parse_errors(tmp_path):
    text, sha = criteria()
    events_path = tmp_path / "events.jsonl"
    records = [record("1"), record("2"), record("3")]
    client = FakeClient({"Paper 1": answer("curatable_experimental", protein_hint="Abc1"),
                         "Paper 2": ["sorry, no idea", answer("not_relevant")],
                         "Paper 3": answer("prediction_only")})
    rate = pricing.rate_for(MODEL)
    plan = runner.plan_run(records, MODEL, text, sha, [], rate, 6000)
    assert len(plan.todo) == 3 and plan.estimated_usd > 0
    stats = runner.run_plan(plan, client, text, events_path, budget.RunBudget(1.0), workers=2)
    assert (stats["ok"], stats["parse_error"], stats["called"]) == (2, 1, 3)

    events = runner.load_events(events_path)
    assert len(events) == 3
    first = next(e for e in events if e["pmid"] == "1")
    assert first["classification"] == "curatable_experimental" and first["protein_hint"] == "Abc1"
    assert (first["model"], first["prompt_version"], first["criteria_sha256"]) == (MODEL, prompts.PROMPT_VERSION, sha)
    assert first["served_model"] == "deepseek-v4.1-flash" and first["cost_usd"] > 0

    again = runner.plan_run(records, MODEL, text, sha, events, rate, 6000)
    assert [r["pmid"] for r in again.todo] == ["2"] and set(again.done) == {"1", "3"}
    stats = runner.run_plan(again, client, text, events_path, budget.RunBudget(1.0), workers=2)
    assert stats["ok"] == 1 and len(client.calls) == 4
    done = runner.latest_results(runner.load_events(events_path), MODEL, sha)
    assert {p: e["classification"] for p, e in done.items()} == {
        "1": "curatable_experimental", "2": "not_relevant", "3": "prediction_only"}

    # A new criteria text is a new key: nothing counts as done.
    assert len(runner.plan_run(records, MODEL, text + "\nedit", sha[::-1], runner.load_events(events_path),
                               rate, 6000).todo) == 3


def test_runner_stops_at_the_hard_cap(tmp_path):
    text, sha = criteria()
    records = [record(str(i)) for i in range(5)]
    client = FakeClient({f"Paper {i}": answer("not_relevant") for i in range(5)}, completion_tokens=6000)
    plan = runner.plan_run(records, MODEL, text, sha, [], pricing.rate_for(MODEL), 6000)
    one_call = max(plan.worst_case_usd.values())
    cap = budget.RunBudget(one_call * 1.5)
    stats = runner.run_plan(plan, client, text, tmp_path / "events.jsonl", cap, workers=1)
    assert stats["called"] == 1 and stats["skipped_budget"] == 1 and stats["skipped_stop"] == 3
    assert cap.spent <= cap.max_usd


def test_runner_stops_on_a_fatal_provider_error(tmp_path):
    text, sha = criteria()
    records = [record(str(i)) for i in range(4)]
    client = FakeClient({f"Paper {i}": clients.ProviderError("deepseek error 401: bad key", 401) for i in range(4)})
    plan = runner.plan_run(records, MODEL, text, sha, [], pricing.rate_for(MODEL), 6000)
    stats = runner.run_plan(plan, client, text, tmp_path / "events.jsonl", budget.RunBudget(1.0), workers=1)
    assert stats["error"] == 1 and stats["skipped_stop"] == 3 and "401" in stats["fatal_error"]
    events = runner.load_events(tmp_path / "events.jsonl")
    assert events[0]["classification"] == runner.ERROR
    assert runner.plan_run(records, MODEL, text, sha, events, pricing.rate_for(MODEL), 6000).todo == records


def test_load_events_skips_a_torn_last_line(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text(json.dumps({"pmid": "1"}) + "\n" + '{"pmid": "2", "classif')
    assert runner.load_events(path) == [{"pmid": "1"}]


def test_estimate_and_refusals_never_build_a_client(tmp_path, capsys):
    records = [record("1")]
    events = tmp_path / "events.jsonl"
    assert runner.execute_paid_run(paid_args(estimate=True, max_usd=None, confirm=False), records, events, "t") == 0
    assert "1 to call" in capsys.readouterr().out
    assert runner.execute_paid_run(paid_args(max_usd=None), records, events, "t") == 2
    assert runner.execute_paid_run(paid_args(confirm=False), records, events, "t") == 2
    assert runner.execute_paid_run(paid_args(max_usd=1e-9), records, events, "t") == 2
    assert runner.execute_paid_run(paid_args(model="glm-5.3", price_in=1.0), records, events, "t") == 2
    assert not events.exists() and not budget.spend_log_path().exists()


def test_queue_triage_cli_writes_results_back(tmp_path, monkeypatch, capsys):
    queue_path = tmp_path / "queue.sqlite"
    with q.opened(queue_path) as conn:
        q.upsert_metadata(conn, {"pmid": "1", "title": "Paper 1", "abstract": "NMR of Abc1."}, "pmid_list")
        q.upsert_metadata(conn, {"pmid": "2", "title": "Paper 2", "abstract": "A trial."}, "pmid_list")
        q.upsert_metadata(conn, {"pmid": "3", "title": "Paper 3", "abstract": ""}, "pmid_list")
        conn.commit()
    fake = FakeClient({"Paper 1": answer("curatable_experimental", method_hint="NMR"),
                       "Paper 2": answer("not_relevant")})
    monkeypatch.setattr(runner, "ChatClient", lambda *a, **k: fake)
    events = tmp_path / "events.jsonl"
    code = runner.main(["--model", MODEL, "--max-usd", "0.5", "--confirm", "--queue", str(queue_path),
                        "--events", str(events)])
    assert code == 0
    assert "1 papers at stage 'new' have no abstract" in capsys.readouterr().out
    with q.opened(queue_path) as conn:
        one, two, three = (q.get_paper(conn, p) for p in ("1", "2", "3"))
        assert (one["stage"], one["llm_label"], one["llm_method_hint"], one["llm_model"]) == (
            "triaged", "curatable_experimental", "NMR", MODEL)
        assert one["llm_criteria_sha256"] == criteria()[1] and one["llm_prompt_version"] == prompts.PROMPT_VERSION
        assert two["llm_label"] == "not_relevant" and three["stage"] == "new" and three["llm_label"] is None
    rows = list(csv.DictReader(budget.spend_log_path().open()))
    assert [r["status"] for r in rows] == ["started", "finished"] and float(rows[1]["list_price_usd"]) > 0
    # Re-running calls nothing new.
    assert runner.main(["--model", MODEL, "--stage", "triaged", "--max-usd", "0.5", "--confirm",
                        "--queue", str(queue_path), "--events", str(events)]) == 0
    assert len(fake.calls) == 2


def test_a_second_run_on_the_same_events_file_is_locked_out(tmp_path):
    path = tmp_path / "events.jsonl"
    with runner.events_lock(path):
        with pytest.raises(RuntimeError, match="Another triage run"):
            with runner.events_lock(path):
                pass


# ── clients ──────────────────────────────────────────────────────────────────────────────────


class FakePost:
    def __init__(self, status=200, payload=None):
        self.status, self.payload, self.bodies = status, payload, []

    def post(self, url, headers=None, json=None, timeout=None):
        self.bodies.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        payload, status = self.payload, self.status

        class R:
            ok = 200 <= status < 300
            status_code = status
            text = "error text"

            @staticmethod
            def json():
                return payload

        return R()

    def close(self):
        pass


DEEPSEEK_REPLY = {"model": "deepseek-v4.1-flash", "choices": [{"message": {"content": answer("not_relevant")},
                                                               "finish_reason": "stop"}],
                  "usage": {"prompt_tokens": 900, "completion_tokens": 40, "prompt_cache_hit_tokens": 800,
                            "completion_tokens_details": {"reasoning_tokens": 12}}}
ZAI_REPLY = {"model": "glm-5.3-flash", "choices": [{"message": {"content": answer("prediction_only"),
                                                                "reasoning_content": "thinking"},
                                                    "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 900, "completion_tokens": 300, "prompt_tokens_details": {"cached_tokens": 700}}}


def test_deepseek_client_body_and_usage():
    session = FakePost(payload=DEEPSEEK_REPLY)
    client = clients.ChatClient(MODEL, api_key="sk-test-secret", session=session)
    resp = client.chat([{"role": "user", "content": "json please"}])
    sent = session.bodies[0]
    assert sent["url"] == "https://api.deepseek.com/chat/completions"
    assert sent["json"]["model"] == MODEL and sent["json"]["response_format"] == {"type": "json_object"}
    assert sent["json"]["temperature"] == 0.0 and sent["json"]["max_tokens"] == 6000
    assert "thinking" not in sent["json"] and "tools" not in sent["json"]
    assert (resp.prompt_tokens, resp.completion_tokens, resp.cache_hit_tokens, resp.reasoning_tokens) == (900, 40, 800, 12)
    assert resp.served_model == "deepseek-v4.1-flash" and "sk-test-secret" not in repr(client)
    off = clients.ChatClient(MODEL, api_key="k", disable_thinking=True, session=FakePost(payload=DEEPSEEK_REPLY))
    assert off.build_body([])["thinking"] == {"type": "disabled"}


def test_zai_client_body_and_usage():
    session = FakePost(payload=ZAI_REPLY)
    client = clients.ChatClient("glm-5.3-flash", api_key="k", reasoning_effort="medium", session=session)
    resp = client.chat([{"role": "user", "content": "json please"}])
    body = session.bodies[0]["json"]
    assert session.bodies[0]["url"] == "https://api.z.ai/api/paas/v4/chat/completions"
    assert body["thinking"] == {"type": "enabled"} and body["reasoning_effort"] == "medium"
    assert resp.cache_hit_tokens == 700 and resp.reasoning_content == "thinking"
    assert client.settings()["reasoning_effort"] == "medium"


def test_client_errors(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        clients.ChatClient(MODEL, api_key="")
    with pytest.raises(ValueError):
        clients.ChatClient("gpt-something", api_key="k")
    client = clients.ChatClient(MODEL, api_key="k", session=FakePost(status=401))
    with pytest.raises(clients.ProviderError) as err:
        client.chat([])
    assert err.value.fatal and err.value.status == 401
    assert not clients.ProviderError("x", 503).fatal


# ── metrics, against hand-computed values ────────────────────────────────────────────────────


def test_binary_metrics_by_hand():
    truth = [1, 1, 1, 0, 0, 0, 1, 0]
    pred = [1, 1, 0, 0, 1, 0, 1, 0]
    r = m.binary_metrics([bool(x) for x in truth], [bool(x) for x in pred])
    assert (r["tp"], r["fp"], r["fn"], r["tn"]) == (3, 1, 1, 3)
    assert r["precision"] == r["recall"] == r["f1"] == r["specificity"] == r["accuracy"] == 0.75
    assert r["mcc"] == pytest.approx(0.5)  # (9 - 1) / sqrt(4^4)
    assert r["kappa"] == pytest.approx(0.5)  # po 0.75, pe 0.5
    assert m.cohen_kappa(truth, pred) == pytest.approx(0.5)


def test_kappa_multiclass_and_undefined_cases():
    assert m.cohen_kappa(list("xxyyzz"), list("xyyyzx")) == pytest.approx(0.5)  # po 2/3, pe 1/3
    assert math.isnan(m.cohen_kappa(["a", "a"], ["a", "a"]))
    assert math.isnan(m.precision(m.Counts(0, 0, 3, 3)))
    assert math.isnan(m.mcc(m.Counts(3, 0, 0, 0)))


def test_confusion_matrix():
    table = m.confusion_matrix(["pos", "pos", "neg"], ["a", "b", "a"], ["pos", "neg"], ["a", "b", "c"])
    assert table == {"pos": {"a": 1, "b": 1, "c": 0}, "neg": {"a": 1, "b": 0, "c": 0}}


def test_precision_at_k_and_average_precision():
    assert m.precision_at_k([True, False, True, True], 2) == 0.5
    assert math.isnan(m.precision_at_k([True], 5))
    assert m.average_precision([0.9, 0.8, 0.7, 0.6], [1, 0, 1, 0]) == pytest.approx(1 * 0.5 + (2 / 3) * 0.5)
    # Tied scores form one threshold, as in scikit-learn: 0.5 * 0.5 + 0.5 * 2/3.
    assert m.average_precision([0.9, 0.9, 0.5], [1, 0, 1]) == pytest.approx(0.25 + 1 / 3)
    assert math.isnan(m.average_precision([0.1], [0]))


def test_mcnemar_exact_and_chi_square():
    a = [True] * 1 + [False] * 5 + [True] * 10
    b = [False] * 1 + [True] * 5 + [True] * 10
    r = m.mcnemar(a, b)
    assert (r["only_a_correct"], r["only_b_correct"], r["n_discordant"]) == (1, 5, 6)
    assert r["p_exact"] == pytest.approx(2 * (1 + 6) / 64)
    assert r["chi2_cc"] == pytest.approx(1.5)
    assert r["p_chi2"] == pytest.approx(math.erfc(math.sqrt(0.75)))
    assert m.mcnemar([True], [True])["p_exact"] == 1.0


def test_bootstrap_is_seeded_and_brackets_the_estimate():
    truth = [i % 3 != 0 for i in range(60)]
    pred = [(i % 3 != 0) if i % 7 else (i % 3 == 0) for i in range(60)]
    one = m.binary_metrics_with_ci(truth, pred, resamples=300, seed=7)
    two = m.binary_metrics_with_ci(truth, pred, resamples=300, seed=7)
    assert one == two
    for name in m.CI_METRICS:
        lo, hi = one[f"{name}_ci"]
        assert lo <= one[name] <= hi
    lo, hi = m.bootstrap_ci(10, lambda idx: sum(idx) / len(idx), resamples=200, seed=1)
    assert 0 <= lo <= 4.5 <= hi <= 9


# ── gold split ───────────────────────────────────────────────────────────────────────────────


def _xlsx_bytes(tmp_path: Path) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Positive pmid"
    for row in (["Positive pmid"], ["90000101"], ["90000102"], ["90000999"]):
        ws.append(row)
    ws = wb.create_sheet("Negative pmid")
    for row in (["Negative pmid", "Lit suggest score", "Comment"], ["90000201", "0.60", None],
                ["90000202", "0.59", "borderline"]):
        ws.append(row)
    ws = wb.create_sheet("Far-negative pmid")
    for row in (["Far-negative pmid"], ["123"]):
        ws.append(row)
    path = tmp_path / "training.xlsx"
    wb.save(path)
    return path.read_bytes()


def _sources(tmp_path: Path, assignments: bytes | None = None) -> dict:
    data = {
        "training_xlsx": _xlsx_bytes(tmp_path),
        "split_assignments": assignments or (FIXTURES / "split_assignments.csv").read_bytes(),
        "test_predictions": (FIXTURES / "test_predictions.csv").read_bytes(),
        "summary": (FIXTURES / "summary.json").read_bytes(),
    }
    return {"commit": {"sha": "a" * 40, "date": "2026-11-10T14:08:56Z", "message": "invented"},
            "files": {k: {"path": gold.FILES[k], "bytes": len(v), "sha256": hashlib.sha256(v).hexdigest(), "data": v}
                      for k, v in data.items()}}


def test_build_split_rows_maps_labels_and_cross_checks(tmp_path):
    rows, checks = gold.build_split_rows(_sources(tmp_path), {"90000101": 2025, "90000201": 2024})
    by_pmid = {r["pmid"]: r for r in rows}
    assert {p: r["label"] for p, r in by_pmid.items()} == {
        "90000101": "positive", "90000102": "positive", "90000201": "negative", "90000202": "negative",
        "90000301": "far_negative"}
    assert by_pmid["90000202"]["negative_comment"] == "borderline"
    assert by_pmid["90000102"]["distriage_text_source"] == "PMC" and by_pmid["90000102"]["distriage_score"] == "0.40"
    assert by_pmid["90000101"]["pub_year"] == 2025 and by_pmid["90000102"]["pub_year"] == ""
    assert checks["split_assignments_test_rows"] == 5 and checks["far_negatives_in_far_negative_sheet"] == 0
    assert "text" not in rows[0]  # no paper text in the frozen split


def test_build_split_rows_refuses_disagreeing_sources(tmp_path):
    bad = (FIXTURES / "split_assignments.csv").read_text().replace("test,90000101", "train,90000101").encode()
    with pytest.raises(ValueError, match="disagree"):
        gold.build_split_rows(_sources(tmp_path, bad), {})


def test_write_split_and_manifest(tmp_path):
    sources = _sources(tmp_path)
    rows, checks = gold.build_split_rows(sources, {"90000101": 2025})
    manifest = gold.write_split(rows, sources, checks, {"fetched_on": "2026-12-09"}, out_dir=tmp_path / "splits")
    csv_bytes = (tmp_path / "splits" / f"{gold.SPLIT_NAME}.csv").read_bytes()
    assert manifest["csv_sha256"] == hashlib.sha256(csv_bytes).hexdigest()
    assert manifest["counts"]["positive"] == 2 and manifest["counts"]["negative_borderline"] == 1
    assert manifest["counts"]["pub_year_ge_2025"] == 1 and manifest["source"]["commit"] == "a" * 40
    assert manifest["source_files"]["test_predictions"]["sha256"] == sources["files"]["test_predictions"]["sha256"]
    header = csv_bytes.decode().splitlines()[0]
    assert header == ",".join(gold.SPLIT_COLUMNS)
    loaded = gold.load_split(tmp_path / "splits" / f"{gold.SPLIT_NAME}.csv")
    assert loaded[0]["distriage_score"] == 0.01 and loaded[0]["pub_year"] is None


def test_fetch_sources_pins_and_caches(tmp_path):
    calls = []

    class Session:
        def get(self, url, params=None, headers=None, ok_statuses=(200,)):
            calls.append((url, headers))

            class R:
                content = b"file bytes"

                @staticmethod
                def json():
                    return {"sha": "b" * 40, "commit": {"committer": {"date": "2026-11-10T00:00:00Z"},
                                                         "message": "first line\nbody"}}
            return R()

    out = gold.fetch_sources(Session(), ref="main")
    assert out["commit"] == {"sha": "b" * 40, "date": "2026-11-10T00:00:00Z", "message": "first line"}
    assert calls[0][1] == {"Accept": "application/vnd.github+json"}
    assert any("raw.githubusercontent.com" in c[0] and "DisProt%20Training%20Datasets.xlsx" in c[0] for c in calls)
    n = len(calls)
    gold.fetch_sources(Session(), ref="main")
    assert len(calls) == n + 1  # only the commit lookup again; files come from the cache
    with pytest.raises(ValueError):
        gold.fetch_file(Session(), "main", "x")


# ── benchmark ────────────────────────────────────────────────────────────────────────────────

ROWS = [
    {"pmid": "1", "label": "positive", "distriage_score": 0.95, "pub_year": 2025},
    {"pmid": "2", "label": "negative", "distriage_score": 0.90, "pub_year": 2025},
    {"pmid": "3", "label": "positive", "distriage_score": 0.80, "pub_year": 2010},
    {"pmid": "4", "label": "far_negative", "distriage_score": 0.60, "pub_year": 1999},
    {"pmid": "5", "label": "positive", "distriage_score": 0.40, "pub_year": 2012},
    {"pmid": "6", "label": "negative", "distriage_score": 0.20, "pub_year": 2024},
]
LABELS = {"1": "curatable_experimental", "2": "not_relevant", "3": "structure_only_missing_residues",
          "4": "prediction_only", "5": "curatable_experimental", "6": "undeterminable"}


def test_evaluate_by_hand(monkeypatch):
    monkeypatch.setattr(benchmark, "KS", (1, 2, 3))
    result = benchmark.evaluate(ROWS, LABELS)
    assert result["hard"]["n"] == 5 and result["far"]["n"] == 4 and result["post2025"]["n"] == 2
    dis = result["all"]["distriage"]["at_threshold"]
    assert (dis["tp"], dis["fp"], dis["fn"], dis["tn"]) == (2, 2, 1, 1)
    llm = result["all"]["llm"]
    assert (llm["lenient"]["tp"], llm["lenient"]["fp"], llm["lenient"]["fn"], llm["lenient"]["tn"]) == (3, 0, 0, 3)
    assert (llm["strict"]["tp"], llm["strict"]["fn"]) == (2, 1)
    mc = llm["mcnemar_lenient_vs_distriage"]
    assert (mc["only_a_correct"], mc["only_b_correct"], mc["p_exact"]) == (3, 0, pytest.approx(0.25))
    assert llm["confusion"]["positive"]["curatable_experimental"] == 2
    assert llm["confusion"]["negative"]["undeterminable"] == 1

    sl = llm["second_layer"]
    assert sl["distriage_alone"]["precision_at_k"] == {"1": 1.0, "2": 0.5, "3": pytest.approx(2 / 3)}
    assert sl["distriage_alone"]["at_threshold"] == {"n": 4, "positives": 2, "negatives": 2, "precision": 0.5,
                                                    "recall": pytest.approx(2 / 3)}
    assert sl["lenient"]["precision_at_k"] == {"1": 1.0, "2": 1.0, "3": 1.0}
    assert sl["lenient"]["recall_given_up"] == pytest.approx(0.0)
    assert sl["lenient"]["removed_above_threshold"] == {"positives": 0, "negatives": 2}
    assert sl["strict"]["precision_at_k"] == {"1": 1.0, "2": 1.0, "3": pytest.approx(2 / 3)}
    assert sl["strict"]["recall_given_up"] == pytest.approx(1 / 3)
    assert sl["strict"]["positives_removed_anywhere"] == 1


def test_unanswered_items_are_counted_not_guessed():
    labels = {"1": "curatable_experimental", "2": "parse_error"}
    llm = benchmark.evaluate(ROWS, labels)["all"]["llm"]
    assert llm["n_answered"] == 1 and llm["n_unanswered"] == 5
    assert llm["label_counts"]["missing"] == 4 and llm["label_counts"]["parse_error"] == 1
    # The second layer keeps what the LLM did not judge.
    assert llm["second_layer"]["lenient"]["at_threshold"]["n"] == 4


def _split_info():
    return {"name": "t", "csv_sha256": "x", "source_commit": "a" * 40,
            "counts": {"total": 6, "positive": 3, "negative": 2, "far_negative": 1,
                       "by_text_source": {"MEDLINE": 6}, "pub_year_ge_2025": 2},
            "distriage_reported_test_metrics": {"overall": {"AP": 0.9, "F1": 0.8}}}


def test_report_renders_pending_and_filled(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark, "split_info", _split_info)
    monkeypatch.setattr(benchmark, "weekly_block", lambda *a, **k: None)
    baseline = {**benchmark.baseline_result(ROWS), "_file": "triage_distriage_x.json"}
    pending = benchmark.render_report(baseline, [])
    assert "**pending**" in pending and "| precision |" in pending and "nan" not in pending.lower()
    text, sha = criteria()
    events = [{"pmid": p, "model": MODEL, "prompt_version": prompts.PROMPT_VERSION, "criteria_sha256": sha,
               "classification": c, "timestamp": "2026-12-09T00:00:00+00:00", "cost_usd": 0.001,
               "prompt_tokens": 10, "completion_tokens": 5, "served_model": "s", "settings": {}}
              for p, c in LABELS.items()]
    llm = {**benchmark.llm_result(ROWS, MODEL, events, sha, tmp_path / "events.jsonl"), "_file": "triage_m_x.json"}
    assert llm["complete"] and llm["n_events_used"] == 6 and llm["list_price_usd"] == pytest.approx(0.006)
    assert llm["events_file"] == "events.jsonl"  # never an absolute local path
    assert {i["pmid"]: i["llm_label"] for i in llm["items"]} == LABELS
    filled = benchmark.render_report(baseline, [llm])
    assert f"{MODEL} lenient" in filled and "Second layer" in filled and "McNemar" in filled


def test_benchmark_run_end_to_end_with_a_fake_model(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(benchmark, "load_split", lambda *a, **k: [dict(r) for r in ROWS])
    monkeypatch.setattr(benchmark, "split_records",
                        lambda rows, offline=False: [record(r["pmid"], title=f"Item {r['pmid']}") for r in rows])
    monkeypatch.setattr(benchmark, "split_info", _split_info)
    monkeypatch.setattr(benchmark, "weekly_block", lambda *a, **k: None)
    monkeypatch.setattr(benchmark, "results_dir", lambda: tmp_path / "results")
    monkeypatch.setattr(benchmark, "report_path", lambda: tmp_path / "report.md")
    fake = FakeClient({f"Item {p}": answer(c) for p, c in LABELS.items()})
    monkeypatch.setattr(runner, "ChatClient", lambda *a, **k: fake)
    events = tmp_path / "bench.jsonl"

    assert benchmark.main(["baseline"]) == 0
    assert benchmark.main(["run", "--model", MODEL, "--estimate", "--events", str(events)]) == 0
    assert not events.exists() and len(fake.calls) == 0
    assert benchmark.main(["run", "--model", MODEL, "--events", str(events)]) == 2  # no cap, no run
    assert benchmark.main(["run", "--model", MODEL, "--max-usd", "1", "--confirm", "--events", str(events)]) == 0
    assert len(fake.calls) == 6
    outputs = sorted(p.name for p in (tmp_path / "results").iterdir())
    assert any(n.startswith(f"triage_{MODEL}_") for n in outputs) and any(n.startswith("triage_distriage_") for n in outputs)
    report = (tmp_path / "report.md").read_text()
    assert f"{MODEL} strict" in report and "pending" not in report.split("## Real-world")[0]
    # Paid calls never see the PMID, the score or the label.
    for messages in fake.calls:
        text = messages[1]["content"]
        assert "0.95" not in text and "positive" not in text and "PMID" not in text


def test_benchmark_items_without_any_text_are_not_sent(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(benchmark, "load_split", lambda *a, **k: [dict(r) for r in ROWS])
    monkeypatch.setattr(benchmark, "split_records", lambda rows, offline=False: [
        {**record(r["pmid"], title=f"Item {r['pmid']}"), **({"title": "", "abstract": ""} if r["pmid"] == "6" else {})}
        for r in rows])
    monkeypatch.setattr(benchmark, "split_info", _split_info)
    monkeypatch.setattr(benchmark, "weekly_block", lambda *a, **k: None)
    monkeypatch.setattr(benchmark, "results_dir", lambda: tmp_path / "results")
    monkeypatch.setattr(benchmark, "report_path", lambda: tmp_path / "report.md")
    fake = FakeClient({f"Item {p}": answer(c) for p, c in LABELS.items()})
    monkeypatch.setattr(runner, "ChatClient", lambda *a, **k: fake)

    assert benchmark.main(["baseline"]) == 0
    assert benchmark.main(["run", "--model", MODEL, "--max-usd", "1", "--confirm",
                           "--events", str(tmp_path / "bench.jsonl")]) == 0
    assert len(fake.calls) == 5
    assert "1 not sent, no title or abstract in Europe PMC (reported as unanswered): 6" in capsys.readouterr().out
    result = json.loads(next((tmp_path / "results").glob(f"triage_{MODEL}_*.json")).read_text())
    assert result["contexts"]["all"]["llm"]["n_unanswered"] == 1


def test_trial_results_never_replace_a_full_run(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark, "results_dir", lambda: tmp_path)
    full = {"system": MODEL, "created": "2026-12-09T10:00:00+00:00"}
    trial = {"system": MODEL, "created": "2026-12-09T11:00:00+00:00", "trial_subset": {"n": 30}}
    assert benchmark.write_results(full, MODEL).name == f"triage_{MODEL}_{benchmark.date.today().isoformat()}.json"
    assert "_trial_" in benchmark.write_results(trial, MODEL).name
    assert "trial_subset" not in benchmark.latest_results_files()[MODEL]


def test_sample_rows_is_fixed():
    rows = [{"pmid": str(i)} for i in range(50)]
    assert benchmark.sample_rows(rows, 10) == benchmark.sample_rows(rows, 10)
    assert benchmark.sample_rows(rows, None) == rows and len(benchmark.sample_rows(rows, 10)) == 10


def test_frozen_split_matches_its_manifest():
    """The committed split is the one its manifest describes."""
    path = gold.split_path()
    if not path.exists():
        pytest.skip("no frozen split yet")
    manifest = json.loads(gold.manifest_path().read_text())
    assert hashlib.sha256(path.read_bytes()).hexdigest() == manifest["csv_sha256"]
    rows = list(csv.DictReader(io.StringIO(path.read_text())))
    assert len(rows) == manifest["counts"]["total"]
    assert {r["label"] for r in rows} <= {"positive", "negative", "far_negative"}
    assert list(rows[0]) == list(gold.SPLIT_COLUMNS)


# ── structure signal (triage/structure.py) ───────────────────────────────────────────────────


def test_structure_signal_combines_with_llm_labels():
    from disprot_curation.triage import structure

    assert structure.combine("not_relevant", True) == "structure_only_missing_residues"
    assert structure.combine("undeterminable", True) == "structure_only_missing_residues"
    assert structure.combine("not_relevant", False) == "not_relevant"
    assert structure.combine("curatable_experimental", True) == "curatable_experimental"
    assert structure.combine(None, True) is None  # unanswered stays unanswered


def test_structure_signal_counts_long_unobserved_stretches_only(tmp_path, monkeypatch):
    from disprot_curation.coords import net, sifts
    from disprot_curation.triage import structure

    monkeypatch.setattr(net, "cache_dir", lambda name: (tmp_path / name).mkdir(exist_ok=True) or tmp_path / name)
    monkeypatch.setattr(structure, "pdb_ids_for_pmid", lambda pmid: {"10": ["1abc"], "11": ["2xyz"], "12": []}[pmid])

    class R:
        def __init__(self, acc):
            self.acc = acc

    monkeypatch.setattr(sifts, "residue_map", lambda pdb: {"A": [R("P11111"), R(None)]})
    segs = {"1abc": [{"start": 5, "end": 20, "length": 16, "where": "N-terminal", "short": False}],
            "2xyz": [{"start": 5, "end": 9, "length": 5, "where": "internal", "short": True}]}
    monkeypatch.setattr(sifts, "missing_residues",
                        lambda pdb, acc, min_length=10: {"chains": [{"chain": "A", "unobserved": segs[pdb]}]})
    long_gap, short_gap, no_pdb = structure.signal("10"), structure.signal("11"), structure.signal("12")
    assert long_gap["positive"] and long_gap["segments"][0]["acc"] == "P11111"
    assert not short_gap["positive"] and short_gap["entries_checked"] == ["2xyz"]
    assert not no_pdb["positive"] and no_pdb["pdb_ids"] == []
    assert json.loads((tmp_path / "structure_signal" / "10.json").read_text())["positive"]  # cached


def test_report_gives_structure_systems_one_column(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark, "split_info", _split_info)
    monkeypatch.setattr(benchmark, "weekly_block", lambda *a, **k: None)
    monkeypatch.setattr(benchmark, "disprot_evidence_kinds", lambda pmids: {p: "missing residues only" for p in pmids})
    baseline = {**benchmark.baseline_result(ROWS), "_file": "triage_distriage_x.json"}
    labels = {p: ("structure_only_missing_residues" if p in ("1", "3") else "not_relevant") for p in LABELS}
    derived = {"system": "structure-signal", "_file": "triage_structure-signal_x.json", "n_events_used": 0,
               "list_price_usd": 0.0, "structure_signal": {"min_length": 10, "n_with_pdb": 3, "n_positive": 2,
                                                           "n_errors": 0},
               "contexts": benchmark.evaluate(ROWS, labels),
               "items": [{"pmid": r["pmid"], "label": r["label"], "distriage_score": r["distriage_score"],
                          "llm_label": labels[r["pmid"]]} for r in ROWS]}
    text = benchmark.render_report(baseline, [derived])
    assert "| structure-signal |" in text and "structure-signal strict" not in text
    assert "**Structure signal**" in text and "| + structure-signal |" in text
    assert "## Which DisProt papers are missed" in text and "| missing residues only | 3 | 2 (0.67) |" in text
