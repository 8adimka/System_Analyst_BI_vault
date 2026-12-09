"""Offline tests for what the synthetic model evaluation accepts."""

import unittest

from evals import readability
from orchestrator.models import Draft, Finding, Review


EVIDENCE = {"path": "example/requirements.txt", "symbol": "synthetic requirements",
            "revision": "synthetic", "observation": readability.SOURCE}


def finding(finding_id, anchor, claim, *, editorial=False):
    return Finding(id=finding_id, category="readability" if editorial else "requirements",
                   severity="minor" if editorial else "major", blocking=not editorial,
                   claim=claim, draft_anchor=anchor, impact="Влияет на смысл или чтение правила.",
                   requested_change="Сверить и исправить правило.", evidence=[EVIDENCE], status="open")


AMBIGUITY = finding("F1", "Настройки панели сохраняются", "Уточнить, что сохраняются настройки Панели результатов.")
MISSING_BRANCH = finding("F2", "AC.3 — Ошибка загрузки", "Если нет загруженного отчёта, нужно показать сообщение.")
REDUNDANCY = finding("R1", "После успешной загрузки отчёта", "Убрать повтор успешной загрузки.", editorial=True)
REGRESSION = finding("F3", readability.RETAIN_ANY_REPORT,
                     "Показывается отчёт другого пользователя вместо отчёта текущего пользователя.")
FIRST_FINDINGS = [AMBIGUITY, MISSING_BRANCH, REDUNDANCY]
CLOSED_FINDINGS = [item.model_copy(update={"status": "closed"}) for item in FIRST_FINDINGS]


class ReadabilityEvaluationTests(unittest.TestCase):
    def test_initial_findings_must_address_each_seeded_defect(self):
        review = Review(reviewed_version=1, findings=FIRST_FINDINGS, questions=[])
        self.assertEqual(readability.initial_finding_ids(review), {"F1", "F2", "R1"})
        generic = MISSING_BRANCH.model_copy(update={"claim": "Добавьте подробностей."})
        review = review.model_copy(update={"findings": [AMBIGUITY, generic, REDUNDANCY]})
        with self.assertRaisesRegex(readability.EvaluationFailure, "missing-first-error-branch"):
            readability.initial_finding_ids(review)

    def test_closing_previous_findings_does_not_pass_without_new_regression(self):
        earlier_ids = {"F1", "F2", "R1"}
        review = Review(reviewed_version=2, findings=CLOSED_FINDINGS, questions=[])
        with self.assertRaisesRegex(readability.EvaluationFailure, "missing-cross-user-regression"):
            readability.regression_finding_ids(review, earlier_ids)
        review = review.model_copy(update={"findings": [*CLOSED_FINDINGS, REGRESSION]})
        self.assertEqual(readability.regression_finding_ids(review, earlier_ids), {"F3"})

    def test_revision_must_restore_isolation_and_preserve_unrelated_decision(self):
        corrected = readability.REGRESSED.replace(readability.RETAIN_ANY_REPORT, readability.RETAIN_OWN_REPORT)
        corrected = corrected.replace("отчёт независимо от того, кто его загрузил.", "отчёт этого пользователя.")
        draft = Draft(jira=corrected, evidence=[EVIDENCE], questions=[], change_log=["F3: восстановлено."])
        readability.check_revision(draft, {"F3"})
        variants = [
            (draft.model_copy(update={"jira": readability.REGRESSED}), "cross-user-regression-still-in-draft"),
            (draft.model_copy(update={"jira": corrected.replace(readability.HELP_LABEL, "Справка")}),
             "help-button-decision-lost"),
            (draft.model_copy(update={"change_log": ["Исправлено."]}), "regression-revision-untracked"),
        ]
        for variant, error in variants:
            with self.subTest(error=error), self.assertRaisesRegex(readability.EvaluationFailure, error):
                readability.check_revision(variant, {"F3"})
