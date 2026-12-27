"""Extended benchmarks (LongMemEval-V2, AMA-Bench, NoLiMa), Experiment A/C matrices,
5 recall budgets, and custom endpoint configs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from robothor.memory import eval_bench as eb
from robothor.memory import eval_bench_data as bd
from robothor.memory import eval_benchmarks_ext as ext
from robothor.memory import eval_hosted as eh
from robothor.memory import eval_systems as es
from robothor.memory.tests.test_eval_bench import _bench, _EchoSystem, _fake_ingest, _FakeChat


class TestBenchmarkRegistry:
    def test_cli_accepts_every_registered_benchmark(self):
        from robothor.cli import _build_parser

        parser = _build_parser()
        for name in bd.BENCHMARKS:
            args = parser.parse_args(
                [
                    "memory-eval",
                    "--benchmark",
                    name,
                    "--benchmark-path",
                    "synthetic.json",
                ]
            )
            assert args.benchmark == name

    def test_all_five_benchmarks_are_registered_cleanly(self):
        suites = bd.list_benchmarks()
        assert suites == ("longmemeval", "longmemeval_v2", "ama_bench", "nolima", "locomo")
        assert set(bd.BENCHMARK_REGISTRY) == set(suites)
        assert not hasattr(bd, "is_commercial_safe")
        assert not hasattr(bd, "require_commercial_safe")
        assert not hasattr(ext, "require_commercial_safe")

    def test_registry_entries_record_scoring_mode(self):
        assert bd.BENCHMARK_REGISTRY["longmemeval_v2"].scoring_mode == "judge_accuracy"
        assert bd.BENCHMARK_REGISTRY["ama_bench"].scoring_mode == "trajectory_f1"
        assert bd.BENCHMARK_REGISTRY["nolima"].scoring_mode == "non_lexical_recall"
        assert bd.BENCHMARK_REGISTRY["locomo"].scoring_mode == "token_f1"


class TestLongMemEvalV2Adapter:
    def _fixture_path(self, tmp_path):
        data = [
            {
                "question_id": "v2-q1",
                "question_type": "expertise-accumulation",
                "question": "How should Alice format weekly status reports?",
                "question_date": "2026/04/10 (Fri) 09:00",
                "answer": "Three bullet summary followed by blockers and next milestones.",
                "answer_session_ids": ["s2", "s1"],
                "sessions": [
                    {
                        "session_id": "s2",
                        "date": "2026/04/03 (Fri) 11:00",
                        "turns": [
                            {
                                "role": "user",
                                "content": "Also always include blockers and next milestones at the end.",
                                "has_answer": True,
                            },
                            {"role": "assistant", "content": "Noted."},
                        ],
                    },
                    {
                        "session_id": "s1",
                        "date": "2026/03/20 (Fri) 10:00",
                        "turns": [
                            {
                                "role": "user",
                                "content": "Start every weekly status report with a three bullet summary.",
                                "has_answer": True,
                            },
                            {"role": "assistant", "content": "Got it."},
                        ],
                    },
                ],
            },
            {
                "question_id": "v2-q2_abs",
                "question_type": "procedure-update",
                "question": "What color theme does Alice want for slides?",
                "question_date": "2026/04/10 (Fri) 09:00",
                "answer": "Slide color theme was never discussed.",
                "sessions": [
                    {
                        "session_id": "s1",
                        "date": "2026/03/20 (Fri) 10:00",
                        "turns": [{"role": "user", "content": "Keep slides under ten pages."}],
                    }
                ],
            },
        ]
        path = tmp_path / "longmemeval_v2.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_loads_sessions_in_chronological_order_and_extracts_evidence(self, tmp_path):
        path = self._fixture_path(tmp_path)
        bench = bd.load_benchmark("longmemeval_v2", path)
        assert bench.name == "longmemeval_v2"
        assert len(bench.questions) == 2
        history = bench.histories["v2-q1"]
        assert [s.id for s in history.sessions] == ["s1", "s2"]
        assert history.sessions[0].at == datetime(2026, 3, 20, 10, 0, tzinfo=UTC)
        q1 = bench.questions[0]
        assert q1.question_type == "expertise-accumulation"
        assert len(q1.evidence_turns) == 2
        assert bench.questions[1].abstention is True

    def test_prompts_and_judge_label(self, tmp_path):
        bench = bd.load_benchmark("longmemeval_v2", self._fixture_path(tmp_path))
        q1, q2 = bench.questions
        prompt = ext.longmemeval_v2_answer_prompt(
            q1.question,
            q1.as_of,
            [bd.PromptItem("turn", "User: Start with three bullets.", "2026/03/20 (Fri) 10:00")],
        )
        assert "History Chats:" in prompt and q1.question in prompt
        jp1 = ext.longmemeval_v2_judge_prompt(q1, "Three bullets, blockers, next milestones.")
        assert "expertise" in jp1.lower() or "correct answer" in jp1.lower()
        jp2 = ext.longmemeval_v2_judge_prompt(q2, "Not discussed.")
        assert "unanswerable" in jp2.lower()
        assert ext.longmemeval_v2_label("<think>ok</think> yes") is True
        assert ext.longmemeval_v2_label("no") is False


class TestAMABenchAdapter:
    def _fixture_path(self, tmp_path):
        data = [
            {
                "trajectory_id": "traj-01",
                "steps": [
                    {
                        "step_id": "step-1",
                        "timestamp": "2026-05-01T10:00:00Z",
                        "role": "user",
                        "content": "Deploy service alpha to staging and verify health.",
                    },
                    {
                        "step_id": "step-2",
                        "timestamp": "2026-05-01T10:01:00Z",
                        "role": "assistant",
                        "action": "run_deploy",
                        "observation": "Deploy failed with exit code 2: missing PORT env var.",
                    },
                    {
                        "step_id": "step-3",
                        "timestamp": "2026-05-01T10:05:00Z",
                        "role": "assistant",
                        "action": "set_env_and_redeploy",
                        "observation": "Set PORT=8080; service alpha healthy on /ready.",
                    },
                ],
                "qa": [
                    {
                        "question_id": "ama-1",
                        "question_type": "causal-trace",
                        "question": "Why did the initial deploy of service alpha fail?",
                        "answer": "missing PORT env var",
                        "evidence_steps": ["step-2"],
                    },
                    {
                        "question_id": "ama-2",
                        "question_type": "abstention",
                        "question": "What database password was configured?",
                        "answer": "Not mentioned in trajectory.",
                        "abstention": True,
                    },
                ],
            }
        ]
        path = tmp_path / "ama_bench.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_loads_agent_trajectory_and_scores_deterministically(self, tmp_path):
        bench = bd.load_benchmark("ama_bench", self._fixture_path(tmp_path))
        assert bench.name == "ama_bench"
        assert "traj-01" in bench.histories
        history = bench.histories["traj-01"]
        assert len(history.sessions) == 3
        assert all(len(session.turns) == 1 for session in history.sessions)
        assert "run_deploy" in history.sessions[1].turns[0].text
        assert "missing PORT env var" in history.sessions[1].turns[0].text

        q1, q2 = bench.questions
        assert ext.ama_bench_score(q1, "It failed because of missing PORT env var.") == 1.0
        assert ext.ama_bench_score(q1, "disk full") == 0.0
        assert ext.ama_bench_score(q2, "Not mentioned in the trajectory.") == 1.0
        assert ext.ama_bench_score(q2, "hunter2") == 0.0

        prompt = ext.ama_bench_answer_prompt(
            q1.question,
            [bd.PromptItem("turn", history.sessions[1].turns[0].text, "2026-05-01T10:01:00Z")],
        )
        assert q1.question in prompt and "trajectory" in prompt.lower()


class TestNoLiMaAdapter:
    def _fixture_path(self, tmp_path):
        data = [
            {
                "id": "nl-1",
                "category": "latent-association",
                "depth_pct": 65,
                "haystack": [
                    "General notes about office supplies and meeting schedules.",
                    "Bob keeps his spare bicycle in the red shed behind Elm Street.",
                    "Quarterly calendar reminders for spring maintenance.",
                ],
                "needle": "Bob keeps his spare bicycle in the red shed behind Elm Street.",
                "question": "Where can Bob find a two-wheeled commuter vehicle?",
                "answer": "red shed behind Elm Street",
                "aliases": ["the red shed", "red shed"],
            }
        ]
        path = tmp_path / "nolima.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_loads_non_lexical_haystack_and_measures_overlap(self, tmp_path):
        bench = bd.load_benchmark("nolima", self._fixture_path(tmp_path))
        assert bench.name == "nolima"
        assert len(bench.questions) == 1
        q = bench.questions[0]
        assert q.question_type == "latent-association"
        assert len(q.evidence_turns) == 1
        assert "red shed" in q.evidence_turns[0]

        # Non-lexical check: question about "two-wheeled commuter vehicle" has low overlap with needle.
        overlap = ext.measure_lexical_overlap(
            "Where can someone find a two-wheeled commuter vehicle?",
            "He keeps his spare bicycle in the red shed behind Elm Street.",
        )
        assert overlap == 0.0
        assert (
            ext.measure_lexical_overlap("red shed bicycle", "spare bicycle in the red shed") > 0.5
        )

        assert ext.nolima_score(q, "In the red shed behind Elm Street.") == 1.0
        assert ext.nolima_score(q, "In the garage.") == 0.0


class TestExperimentMatrixAndBudgets:
    def test_ten_variants_and_five_budgets_are_exact(self):
        assert ext.EXPERIMENT_MATRIX_VARIANTS == (
            "no_memory",
            "prod_tool_path",
            "keyword_only",
            "budget_filled_recall",
            "routed_recall",
            "original_passages",
            "facts_plus_passages",
            "targeted_multi_hop",
            "full_history",
            "evidence_only",
        )
        assert ext.RECALL_TOKEN_BUDGETS == (500, 1000, 2000, 4000, 8000)

    def test_experiment_a_extraction_matrix_arms(self):
        assert ext.EXPERIMENT_A_ARMS == ("A0", "A1", "A2", "A3", "A4")
        assert set(ext.EXPERIMENT_A_MATRIX) == {"A0", "A1", "A2", "A3", "A4"}
        assert ext.EXPERIMENT_A_MATRIX["A0"].ingest_mode == "segments"
        assert ext.EXPERIMENT_A_MATRIX["A4"].ingest_mode == "extract"
        cells = ext.build_extraction_matrix(benchmarks=("longmemeval", "longmemeval_v2"))
        assert len(cells) == 10
        assert {c["arm"] for c in cells} == {"A0", "A1", "A2", "A3", "A4"}

    def test_build_matrix_generates_all_variants_and_budgets(self):
        cells = ext.build_experiment_matrix(benchmarks=("longmemeval", "longmemeval_v2"))
        benchmarks = {c["benchmark"] for c in cells}
        variants = {c["variant"] for c in cells}
        budgets = {c["token_budget"] for c in cells}
        assert benchmarks == {"longmemeval", "longmemeval_v2"}
        assert variants == set(ext.EXPERIMENT_MATRIX_VARIANTS)
        assert budgets == set(ext.RECALL_TOKEN_BUDGETS)
        assert len(cells) == 2 * 10 * 5
        assert all(c["prod_char_cap"] == 4000 for c in cells)

    def test_measure_context_budget_records_actual_tokens_and_char_cap(self):
        text = "Alice approved the updated budget for Project Atlas. " * 100
        m = ext.measure_context_budget(text, token_budget=2000, prod_char_cap=4000)
        assert m["char_count"] == len(text)
        assert m["actual_tokens"] > 0
        assert m["estimated_tokens"] > 0
        assert m["prod_char_cap"] == 4000
        assert m["exceeds_prod_char_cap"] is True
        assert m["token_budget"] == 2000


class TestOpenAICompatibleEndpointConfig:
    @pytest.mark.parametrize(
        "api_base",
        [
            "https://user:secret@example.com/v1",
            "https://gateway.example.invalid/v1?api_key=secret",
            "https://gateway.example.invalid/v1#secret",
        ],
    )
    def test_endpoint_fingerprint_rejects_credentials_in_url(self, api_base):
        with pytest.raises(ValueError, match="api_base"):
            eh.EndpointConfig(model="openai/pinned-eval-model", api_base=api_base)

    def test_extra_body_fingerprint_is_distinct_without_serializing_contents(self):
        first = eh.EndpointConfig(
            model="openai/pinned-eval-model",
            extra_body={"custom": {"secret": "token-one"}},
        )
        second = eh.EndpointConfig(
            model="openai/pinned-eval-model",
            extra_body={"custom": {"secret": "token-two"}},
        )
        assert first.to_fingerprint() != second.to_fingerprint()
        assert "token-one" not in json.dumps(first.to_fingerprint())
        assert "token-two" not in json.dumps(second.to_fingerprint())

    @pytest.mark.asyncio
    async def test_custom_endpoint_passes_sampling_and_reasoning_effort(self, monkeypatch):
        calls: list[dict[str, Any]] = []

        async def fake_acompletion(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="answer text"))],
                usage=SimpleNamespace(prompt_tokens=50, completion_tokens=10),
            )

        import litellm

        monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
        monkeypatch.setenv("CUSTOM_EVAL_KEY", "sk-secret-do-not-leak-999")

        cfg = eh.EndpointConfig(
            model="openai/pinned-eval-model",
            api_base="https://gateway.example.invalid/v1",
            api_key_env="CUSTOM_EVAL_KEY",
            temperature=0.2,
            top_p=0.95,
            top_k=20,
            min_p=0.0,
            presence_penalty=0.1,
            repetition_penalty=1.05,
            seed=42,
            reasoning_effort="low",
        )
        chat_fn = eh.make_endpoint_chat(cfg)
        res = await chat_fn(
            [{"role": "user", "content": "Hello"}],
            model=cfg.model,
            max_tokens=128,
        )
        assert res.text == "answer text"
        (call,) = calls
        assert call["model"] == "openai/pinned-eval-model"
        assert call["api_base"] == "https://gateway.example.invalid/v1"
        assert call["api_key"] == "sk-secret-do-not-leak-999"
        assert call["temperature"] == 0.2
        assert call["top_p"] == 0.95
        assert call["presence_penalty"] == 0.1
        assert call["seed"] == 42
        assert call["reasoning_effort"] == "low"
        assert call["extra_body"]["top_k"] == 20
        assert call["extra_body"]["min_p"] == 0.0
        assert call["extra_body"]["repetition_penalty"] == 1.05

        fp = cfg.to_fingerprint()
        assert "sk-secret-do-not-leak-999" not in json.dumps(fp)
        assert fp["reasoning_effort"] == "low"
        assert fp["temperature"] == 0.2

    @pytest.mark.asyncio
    async def test_endpoint_config_separates_answer_cache_keys(self, tmp_path):
        es.register_system("echo_ext_cfg", _EchoSystem)
        try:
            cache = str(tmp_path / "cache")
            chat = _FakeChat()
            cfg_low = eh.EndpointConfig(
                model="openai/pinned-eval-model",
                api_base="https://gateway.example.invalid/v1",
                temperature=0.0,
                reasoning_effort="low",
            )
            cfg_high = eh.EndpointConfig(
                model="openai/pinned-eval-model",
                api_base="https://gateway.example.invalid/v1",
                temperature=0.0,
                reasoning_effort="high",
            )
            rep_low = await eb.run_benchmark(
                _bench(1),
                systems=["echo_ext_cfg"],
                ingest_fn=_fake_ingest([]),
                cleanup_fn=lambda _t: {},
                validate_judge=False,
                cache_dir=cache,
                chat=chat,
                answer_model=cfg_low.model,
                endpoint_config=cfg_low,
            )
            calls_after_low = len(chat.calls)
            rep_high = await eb.run_benchmark(
                _bench(1),
                systems=["echo_ext_cfg"],
                ingest_fn=_fake_ingest([]),
                cleanup_fn=lambda _t: {},
                validate_judge=False,
                cache_dir=cache,
                chat=chat,
                answer_model=cfg_high.model,
                endpoint_config=cfg_high,
            )
            assert len(chat.calls) > calls_after_low
            assert rep_low["params"]["endpoint_config"]["reasoning_effort"] == "low"
            assert rep_high["params"]["endpoint_config"]["reasoning_effort"] == "high"
        finally:
            es.unregister_system("echo_ext_cfg")
