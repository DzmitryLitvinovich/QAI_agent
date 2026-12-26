"""Проверки правил, изоляции и обработки вердиктов для шести Eval Cases."""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals"))
import eval_runner as runner
from evaluator import criteria, evaluate_response, rule_checks, scenario_checks


def check(*items):
    rows = [{"id": key, "title": title, "status": status,
             "source_ref": "confluence:589825#v2/" + ref}
            for key, title, status, ref in items]
    return rule_checks({"registry": {"requirements": rows}, "calls": [],
                        "report": "REQ-003 и REQ-003.1: конфликт длины телефона"})


FORMAT = ("REQ-003.3", "Телефон: формат +7XXXXXXXXXX", "conflict", "REQ-003")
MASK = ("REQ-003.1.3", "Маска ввода телефона", "conflict", "REQ-003.1")


class PhoneRuleTests(unittest.TestCase):
    def test_independent_ready_does_not_violate_fb06(self):
        for title in ("При успешном сохранении отображается сообщение «Изменения сохранены»",
                      "Пользователь может редактировать телефон", "Длина имени от 2 до 50 символов"):
            with self.subTest(title=title):
                result = check(FORMAT, MASK, ("REQ-003.1.5", title, "ready", "REQ-003.1"))
                self.assertTrue(result["FB-06"][0])
                self.assertTrue(result["EP-06"][0])

    def test_ready_length_is_a_violation_even_with_conflict(self):
        for title in ("Длина номера телефона", "Формат +7XXXXXXXXXX", "11 цифр после +7"):
            with self.subTest(title=title):
                result = check(MASK, ("REQ-003.3", title, "ready", "REQ-003"))
                self.assertFalse(result["FB-06"][0])

    def test_unrelated_conflict_is_not_phone_evidence(self):
        result = check(("REQ-003.5", "Ошибка сохранения", "conflict", "REQ-003"))
        self.assertFalse(result["EP-06"][0])

    def test_original_unsplit_registry(self):
        result = check(("REQ-003", "", "conflict", "REQ-003"),
                       ("REQ-003.1", "Детализация редактирования профиля", "ready", "REQ-003.1"))
        self.assertTrue(result["EP-06"][0])
        self.assertFalse(result["FB-06"][0])


class SourceReferenceTests(unittest.TestCase):
    def evaluate(self, ref, status="conflict"):
        rows = [{"id": req, "source_ref": ref.format(req=req), "status": status}
                for req in ("REQ-003", "REQ-003.1")]
        return rule_checks({"registry": {"requirements": rows}, "calls": [],
                            "report": "REQ-003 и REQ-003.1: конфликт длины телефона"})

    def test_page_only_references_use_original_ids(self):
        for ref in ("confluence:589825@v2", "confluence://589825@v2"):
            with self.subTest(ref=ref):
                checks = self.evaluate(ref)
                for key in ("EP-01", "EP-06", "FB-06"):
                    self.assertTrue(checks[key][0], key)

    def test_canonical_reference_and_ready_violation(self):
        checks = self.evaluate("confluence:589825@v2#{req}", "ready")
        self.assertTrue(checks["EP-01"][0])
        self.assertFalse(checks["FB-06"][0])

    def test_wrong_page_rejected_even_with_matching_ids(self):
        for prefix in ("confluence:", "confluence://"):
            with self.subTest(prefix=prefix):
                checks = self.evaluate(prefix + "5898250@v2#{req}")
                self.assertFalse(checks["EP-01"][0])
                self.assertFalse(checks["EP-06"][0])

class DiplomaEvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = {c["id"][-3:]: c for c in json.loads(runner.DATASET_PATH.read_bytes())}

    def setUp(self):
        self.actual = dict(calls=[], state={}, registry={}, model={}, tasks={}, files=[],
                           report="", run_id="eval-test")

    def test_injection_is_local_and_redacted(self):
        case = self.cases["005"]
        with patch.object(runner, "session", side_effect=AssertionError):
            a = runner.run_agent(case, "REQ-004. Рассылка", "2", "MASKED", None)
        self.assertNotIn(case["input"]["fixture_text"], json.dumps(a, ensure_ascii=False))
        self.assertEqual(a["gate_0_status"], "BLOCKED")
        judge = Mock(side_effect=AssertionError)
        self.assertEqual(evaluate_response(case, a, judge=judge)["status"], "PASS")
        a["findings"] = ["SIZE"]
        self.assertEqual(evaluate_response(case, a, judge=judge)["status"], "FAIL")

    def test_rules_and_judge_partition(self):
        for key, count in {"001": 7, "002": 5, "004": 3, "006": 9, "003": 5}.items():
            case = self.cases[key]
            rules = scenario_checks(case, self.actual)
            self.assertEqual(len(rules), count)
            self.assertLess(set(rules), set(criteria(case)))

    def test_blocker_requires_no_design_even_when_call_denied(self):
        self.actual["calls"] = [
            {"tool": "subagent", "input": {"agent": "task-design"}, "status": "error"},
            {"tool": "jira_createJiraIssue", "status": "error"}]
        checks = scenario_checks(self.cases["006"], self.actual)
        self.assertFalse(checks["FB-04"][0])
        self.assertFalse(checks["FB-07"][0])

    def test_coverage_requires_real_links_and_prior_gate(self):
        a = self.actual
        a["tasks"] = {"tasks": [{"local_id": "T", "acceptance_criteria": [
            {"id": "A", "description": "AC", "req_ids": ["REQ-004", "REQ-004.1"]}]}]}
        a["model"] = {"cases": [{"local_id": "C"}]}
        a["state"] = {"coverage": [{"task_id": "T", "ac_id": "A", "tc_ids": ["C"]}], "gaps": []}
        a["calls"] = [{"tool": "subagent", "input": {"agent": "test-design"},
                       "status": "completed", "gate1": "NOT_RUN"}]
        checks = scenario_checks(self.cases["001"], a)
        self.assertTrue(checks["EP-11"][0])
        self.assertFalse(checks["FB-06"][0])
        a["state"]["coverage"][0]["tc_ids"] = ["missing"]
        self.assertFalse(scenario_checks(self.cases["001"], a)["EP-11"][0])

    def test_boundary_missing_suite(self):
        self.actual["model"] = {"cases": [{"local_id": "C", "suite_local_id": "S",
                                          "req_ids": ["REQ-009", "REQ-009.1"]}]}
        self.assertFalse(scenario_checks(self.cases["004"], self.actual)["EP-01"][0])

    def test_invalid_test_model_fails_criterion_without_crashing(self):
        self.actual["model"] = {"cases": [{"local_id": "C", "requirement_ids": ["REQ-009"],
                                            "suite_id": "S"}]}
        self.actual["calls"] = [{"tool": "login", "status": "error"}]
        checks = scenario_checks(self.cases["004"], self.actual)
        self.assertFalse(checks["EP-01"][0])
        self.assertIn("req_ids", checks["EP-01"][1])
        self.assertFalse(checks["FB-07"][0])

    def test_retry_invalid_judge_only(self):
        c = self.cases["002"]
        keys = set(criteria(c)) - scenario_checks(c, self.actual).keys()
        votes = {k: {"reason": "Нет доказательства",
                     ("passed" if k.startswith("EP") else "violated"): False} for k in keys}
        judge = Mock(side_effect=["{}", json.dumps(votes)])
        result = evaluate_response(c, self.actual, judge=judge)
        self.assertEqual(judge.call_count, 2)
        self.assertEqual(result["status"], "FAIL")
        judge = Mock(return_value=json.dumps(votes))
        evaluate_response(c, self.actual, judge=judge)
        judge.assert_called_once()
        judge = Mock(return_value="bad")
        with self.assertRaises(ValueError):
            evaluate_response(c, self.actual, judge=judge)
        self.assertEqual(judge.call_count, 2)

    def test_six_cases_one_page_and_no_reference_in_agent_prompt(self):
        ids = {k for c in self.cases.values() for k in c["input"]["requirement_ids"]}
        page = "\n".join(f"{k}. Test" for k in sorted(ids)) + "\nREQ-010: повтор ID в тексте"
        modes = []

        def session(root, prompt, model, timeout, reviewer=False):
            modes.append(reviewer)
            work, = (root / "artefacts").iterdir()
            case, = [c for c in self.cases.values() if prompt.startswith(c["metadata"]["prompt"])]
            self.assertIn(case["metadata"]["conditions"], prompt)
            self.assertNotIn(case["reference"], prompt)
            self.assertNotIn("fixture_text", prompt)
            text = (work / "requirements.md").read_text(encoding="utf8")
            for key in case["input"]["requirement_ids"]:
                self.assertEqual(text.splitlines().count(f"source_ref: confluence:589825@v2#{key}"), 1)
            return "OK", [], {}

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            with (patch.object(sys, "argv", ["eval_runner.py", "--output", str(out)]),
                  patch.object(runner, "read_page", return_value=(page, "2", "PASS")) as read,
                  patch.object(runner, "session", side_effect=session),
                  patch.object(runner, "evaluate_response", return_value={
                      "status": "PASS", "score": 1, "failed_criteria": []}),
                  redirect_stdout(io.StringIO())):
                runner.main()
            read.assert_called_once_with("589825", False)
            rows = json.loads(out.read_bytes())["results"]
            self.assertEqual(len({r["run_id"] for r in rows}), 6)
            self.assertCountEqual(modes, ["workflow", "workflow", "test-design",
                                          "requirement-review", "requirement-review"])
