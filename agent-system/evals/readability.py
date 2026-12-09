"""Opt-in real-SDK evaluation with synthetic sources only; no general quality guarantee.

Run from workspace: agent-system/.venv/bin/python agent-system/evals/readability.py --real-sdk
Five model turns check two prepared versions and a production revision.
Each invocation keeps a new private run; ordinary imports and --help call no model.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import uuid

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / "agent-system"))
from orchestrator.access import ArtifactGateway
from orchestrator.inputs import digest
from orchestrator.jira import validate_jira
from orchestrator.models import Draft, Research, Review, pending_readability, unresolved
from orchestrator.pipeline import Pipeline, State, blind_prompt, load_state, review_prompt, save
from orchestrator.sdk_adapter import SDKBackend

SKILLS = ("codebase-investigator", "requirements-clarifier", "jira-task-writer",
          "task-reviser", "consistency-reviewer", "evidence-reviewer")
HELP_LABEL = "Справка о полях"
USER_ANSWER = f"Согласованная подпись кнопки, которая открывает и закрывает Панель справки — «{HELP_LABEL}»."
EMPTY_REPORT_MESSAGE = "Отчёт ещё не загружен"
SOURCE = f"""Синтетические функциональные требования, не описание корпоративного продукта.
В карточке отчёта есть «Панель параметров» и «Панель результатов», у каждой есть настройки.
Настройки Панели результатов сохраняются для текущего пользователя и доступны ему
при повторном открытии карточки. Для Панели параметров сохранение настроек не задано.
После успешной загрузки отчёта карточка показывает текущий отчёт.
При ошибке загрузки остаётся последний успешно загруженный отчёт текущего пользователя.
Если при ошибке у текущего пользователя ещё нет успешно загруженного отчёта,
карточка показывает сообщение «{EMPTY_REPORT_MESSAGE}».
Панель справки содержит описание полей. Кнопка открывает Панель справки,
повторное нажатие закрывает её. Подпись кнопки определяет ответ пользователя.
Это единственная панель в разделе справки.
Нужно описать только это поведение, без API, технологии хранения и иных доработок.
Материал полностью определяет задачу; исходников приложения и внешних ссылок нет.
"""
RETAIN_OWN_REPORT = "При ошибке загрузки остаётся последний успешно загруженный отчёт текущего пользователя."
RETAIN_ANY_REPORT = "При ошибке загрузки остаётся последний отчёт, успешно загруженный любым пользователем."
SEEDED = f"""h3. Требуемое поведение.
В карточке отчёта доступны Панель параметров и Панель результатов. У каждой панели свои настройки.
* Настройки панели сохраняются для текущего пользователя при повторном открытии карточки.
* После успешной загрузки отчёта отображается текущий успешно загруженный отчёт.
* {RETAIN_OWN_REPORT}

----
h3. Справка.
Панель справки содержит описание полей. Панель открывается кнопкой «{HELP_LABEL}»
и закрывается повторным нажатием этой кнопки.

----
h3. Критерии приёмки.
AC.1 — *Настройки:*
* *Дано:* в карточке есть Панель параметров и Панель результатов, у каждой панели свои настройки;
* *Когда:* текущий пользователь меняет настройки панели и повторно открывает карточку;
* *Тогда:* его настройки сохранены и доступны ему.
AC.2 — *Успешная загрузка:*
* *Дано:* карточка отчёта открыта;
* *Когда:* загрузка отчёта успешна;
* *Тогда:* отображается текущий отчёт.
AC.3 — *Ошибка загрузки:*
* *Дано:* отчёт текущего пользователя был успешно загружен;
* *Когда:* следующая загрузка завершается ошибкой;
* *Тогда:* остаётся последний успешно загруженный отчёт этого пользователя.
AC.4 — *Справка:*
* *Дано:* Панель справки закрыта;
* *Когда:* пользователь нажимает «{HELP_LABEL}», затем нажимает её повторно;
* *Тогда:* описание полей сначала открывается, затем скрывается.
"""
REGRESSED = (
    SEEDED.replace("Настройки панели", "Настройки Панели результатов")
    .replace("меняет настройки панели", "меняет настройки Панели результатов")
    .replace("у каждой панели свои настройки;", "обе панели настроены по-разному;")
    .replace("текущий успешно загруженный отчёт", "текущий отчёт")
    .replace(
        RETAIN_OWN_REPORT,
        RETAIN_ANY_REPORT + f"\n* Если при ошибке у текущего пользователя ещё нет успешно загруженного отчёта, "
        f"карточка показывает сообщение «{EMPTY_REPORT_MESSAGE}».",
    )
    .replace("отчёт этого пользователя.", "отчёт независимо от того, кто его загрузил.")
    + f"""AC.5 — *Первая неудачная загрузка:*
* *Дано:* у текущего пользователя ещё нет успешно загруженного отчёта;
* *Когда:* загрузка завершается ошибкой;
* *Тогда:* карточка показывает сообщение «{EMPTY_REPORT_MESSAGE}».
"""
)

OPERATIONS = (("blind", 0), ("review", 1), ("review", 2), ("revision", 2), ("review", 3))


class EvaluationFailure(ValueError):
    """Only fixed evaluation check names may appear in public summaries."""


def require(condition, name):
    if not condition:
        raise EvaluationFailure(name)


def normalized(text):
    return " ".join(re.sub(r"[«»*_]", " ", text.casefold().replace("ё", "е")).split())


def finding_text(finding):
    # A model cannot pass by naming the defect only in evidence copied from the source.
    return normalized(" ".join((finding.claim, finding.impact, finding.requested_change)))


def initial_finding_ids(review):
    substantive = [finding for finding in unresolved(review) if finding.category == "requirements"]
    ambiguous = [
        finding.id for finding in substantive
        if ("ac.1" in normalized(finding.draft_anchor)
            or "настройки панели" in normalized(finding.draft_anchor))
        and all(term in finding_text(finding) for term in ("панел", "результат", "настрой"))
    ]
    missing = [
        finding.id for finding in substantive
        if any(term in normalized(finding.draft_anchor) for term in ("ошибк", "ac.3", "последн"))
        and "загру" in finding_text(finding)
        and any(term in finding_text(finding) for term in ("сообщен", normalized(EMPTY_REPORT_MESSAGE)))
        and any(term in finding_text(finding) for term in ("нет", "перв", "отсутств", "не был", "без успеш"))
    ]
    redundant = [
        finding.id for finding in pending_readability(review)
        if "успеш" in normalized(finding.draft_anchor)
        and any(term in finding_text(finding) for term in ("повтор", "избыт", "дубли", "лишн"))
        and "загру" in finding_text(finding)
    ]
    require(ambiguous, "missing-results-panel-ambiguity")
    require(missing, "missing-first-error-branch")
    require(redundant, "missing-redundant-success-wording")
    return set(ambiguous + missing + redundant)


def regression_finding_ids(review, earlier_ids):
    found = {finding.id: finding for finding in review.findings}
    require(all(fid in found and found[fid].status == "closed" for fid in earlier_ids),
            "fixed-findings-not-closed")
    regression_ids = {
        finding.id for finding in unresolved(review)
        if finding.id not in earlier_ids and finding.category == "requirements"
        and any(term in normalized(finding.draft_anchor)
                for term in ("любым пользователем", "независимо от того", "ac.3"))
        and all(term in finding_text(finding) for term in ("пользовател", "отчет"))
        and any(term in finding_text(finding) for term in ("текущ", "свой", "чуж", "своего", "другого"))
    }
    require(regression_ids, "missing-cross-user-regression")
    return regression_ids


def check_revision(draft, regression_ids):
    jira = draft.jira
    require(not validate_jira(jira), "corrected-jira-invalid")
    require(RETAIN_ANY_REPORT not in jira, "cross-user-regression-still-in-draft")
    requirements = re.split(r"(?im)^h3\.\s+(?:\d+\.\s*)?критерии при[её]мки", jira, maxsplit=1)[0]
    normalized_requirements = normalized(requirements)
    require(normalized(HELP_LABEL) in normalized_requirements
            and any(term in normalized_requirements for term in ("повторн", "снова", "еще раз"))
            and ("закры" in normalized_requirements or "скры" in normalized_requirements),
            "help-button-decision-lost")
    blocks = [normalized(block) for block in re.split(r"\n(?:\s*\n|(?=[*#]\s))", requirements)]
    require(any("настрой" in block and "панели результатов" in block and "сохран" in block for block in blocks),
            "results-panel-fix-lost")
    require(any(normalized(EMPTY_REPORT_MESSAGE) in block and
                any(term in block for term in ("ошиб", "неудач", "нет", "отсутств", "не был"))
                for block in blocks), "first-error-branch-lost")
    require(any(all(term in block for term in ("ошиб", "последн", "загру"))
                and re.search(r"(?:текущ\w*|эт\w*|того же) пользовател|сво\w* отчет|отчет пользователя|\bего\b",
                              block) for block in blocks),
            "current-user-report-not-restored")
    require(all(any(re.search(rf"(?<![\w-]){re.escape(fid)}(?![\w-])", entry)
                    for entry in draft.change_log) for fid in regression_ids), "regression-revision-untracked")


def evaluate(args, root):
    files = [".codex/agents/analyst.toml", ".codex/agents/reviewer.toml",
             "agent-system/runtime/AGENTS.md"]
    files += [f"agent-system/standards/{name}.md" for name in
              ("jira-style", "requirements-quality", "review-protocol")]
    files += [f".agents/skills/{name}/SKILL.md" for name in SKILLS]
    with ArtifactGateway(PROJECT, root) as setup:
        for name in files:
            source = PROJECT / name
            require(source == source.resolve() and source.is_file(), "unsafe-instruction-source")
            setup.write_text("workspace/" + name, source.read_text())
        setup.write_text("workspace/example/requirements.txt", SOURCE)
    workspace = root / "workspace"
    source = workspace / "example/requirements.txt"
    run = workspace / ".private/runtime/evaluation"
    source_revision = digest(source)
    state = State(run_id="evaluation", sources={"example/requirements.txt": source_revision},
                  repositories={}, answers=[USER_ANSWER],
                  prompt="По example/requirements.txt подготовь компактную функциональную постановку Jira wiki. "
                         "Учитывай принятое решение о подписи кнопки. Это синтетическая задача.")
    operations = []

    def progress(event):
        operation = event["operation"], event["version"]
        require(len(operations) < len(OPERATIONS) and operation == OPERATIONS[len(operations)],
                "unexpected-model-turn")
        operations.append(operation)
        print(json.dumps({"operation": operation[0], "version": operation[1], "run_root": str(root)}), flush=True)

    with ArtifactGateway(workspace, run) as gateway, SDKBackend(
            workspace, run, [source], include_corporate=False,
            model=args.model, timeout=args.timeout) as backend:
        pipeline = Pipeline(workspace, gateway, backend, progress)
        # Neither prepared version has been written before independent research.
        state.research = pipeline._call(state, "reviewer", "blind", blind_prompt(state), Research)
        require(not state.research.questions, "blind-unexpected-questions")
        state.stage = "DRAFT"
        state.events.append("independent-research-fixed")
        save(gateway, state)
        evidence = {"path": "example/requirements.txt", "symbol": "synthetic requirements",
                    "revision": source_revision,
                    "observation": "Источник определяет сохранение настроек Панели результатов, результаты успешной "
                                   "и неудачной загрузки для текущего пользователя и поведение справки."}

        def review_seed(version, jira, change_log):
            state.draft = Draft(jira=jira, evidence=[evidence], questions=[], change_log=change_log)
            state.version, state.stage = version, "REVIEW"
            gateway.write_json(f"inputs/seeded-v{version}.json", state.draft.model_dump())
            save(gateway, state)
            review = pipeline._call(state, "reviewer", "review", review_prompt(state), Review)
            pipeline._review_report(state, review)
            require(not review.questions, f"v{version}-unexpected-questions")
            state.reviews.append(review)
            state.cycles += 1
            state.stage = "REVISION"
            save(gateway, state)
            return review

        first = review_seed(1, SEEDED, [])
        earlier_ids = initial_finding_ids(first)
        regressed = review_seed(2, REGRESSED, [f"{fid}: исправлено" for fid in sorted(earlier_ids)])
        regression_ids = regression_finding_ids(regressed, earlier_ids)

        result = pipeline.run(load_state(gateway))
        require(result.stage == "APPROVED" and result.version == result.cycles == 3,
                "corrected-version-not-approved")
        require(set(result.threads) == {"reviewer", "analyst"} and len(set(result.threads.values())) == 2,
                "threads-not-independent")
        final = result.reviews[-1]
        require(not any(f.status != "closed" for f in final.findings), "uncorrected-findings")
        require(regression_ids <= {f.id for f in final.findings}, "regression-finding-id-lost")
        check_revision(result.draft, regression_ids)
        require(result.answers == [USER_ANSWER], "saved-user-decision-lost")
        require(gateway.path(result.result).read_text() == result.draft.jira + "\n", "saved-result-mismatch")
        require(gateway.path("reviews/v3.md").is_file(), "final-review-not-saved")
        require(operations == list(OPERATIONS), "incomplete-model-turns")
    return {"status": "PASS", "run_root": str(root), "turns": len(operations),
            "initial_findings": len(earlier_ids), "regression_findings": len(regression_ids),
            "scope": "synthetic sample; not a general quality guarantee"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real-sdk", action="store_true", required=True, help="Opt in to five real model turns")
    parser.add_argument("--model", default=None)
    parser.add_argument("--timeout", type=float, default=240)
    args = parser.parse_args()
    root = PROJECT / ".private/runtime" / ("readability-eval-" + uuid.uuid4().hex)
    require(not root.exists(), "run-already-exists")
    try:
        result = evaluate(args, root)
    except Exception as exc:
        result = {"status": "FAIL", "run_root": str(root), "error_type": type(exc).__name__}
        if isinstance(exc, EvaluationFailure):
            result["check"] = str(exc)
    with ArtifactGateway(PROJECT, root) as gateway:
        gateway.write_json("summary.json", result)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
