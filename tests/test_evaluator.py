"""Регрессия LK-EVAL-008. Общий source_ref не делает все подпункты правилом длины."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals"))
from evaluator import rule_checks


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
