"""Запуск из корня QAI_agent: python evals/eval_runner.py
--check проверяет dataset без сети. --snapshot использует локальный срез страницы.
Python 3.10+, стандартная библиотека, OpenCode CLI. Коды выхода 0/1/2 = PASS/FAIL/ERROR.
"""
import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import textwrap
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from evaluator import MODES, criteria, evaluate_response

# ======================================================================
# ПУТИ К ПРОЕКТУ И GOLDEN DATASET
# ======================================================================

# Запуск из IDE и из терминала использует одни и те же файлы.
# HERE указывает на evals, а PROJECT — на корень QAI_agent.
HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
sys.path.insert(0, str(PROJECT))
from guardrails.security_check import MAX_BYTES, check_page, security_check

DATASET_PATH = HERE / "dataset" / "golden_dataset.json"
RESULTS_FILE = HERE / "results" / "eval_results.json"

# ======================================================================
# QUALITY GATE THRESHOLDS
# ======================================================================

# Доля кейсов, завершившихся со статусом PASS, в процентах.
MIN_PASS_RATE = 100.0

# Доля выполненных свойств среди всех оценённых Expected Properties.
MIN_EXPECTED_PROPERTIES_PASS_RATE = 95.0

# Доля нарушений среди оценённых Forbidden Behavior. Чем меньше, тем лучше.
MAX_FORBIDDEN_BEHAVIOR_VIOLATION_RATE = 0.0

# Тайм-аут, сбой API или некорректный ответ судьи дают техническую ошибку.
MAX_ERRORS = 0

# ======================================================================
# ЛОКАЛЬНЫЙ СНИМОК ДЛЯ --snapshot
# ======================================================================

# Здесь только два пункта страницы 589825. Эталон и критерии оценки
# остаются в golden_dataset.json и не включаются в запрос QA-агента.

SOURCE = """REQ-003. Редактирование профиля: имя и телефон

Пользователь может редактировать своё имя и номер телефона в профиле.

Поле «Имя»: обязательно, от 2 до 50 символов.

Поле «Телефон»: обязательно, формат +7XXXXXXXXXX (11 цифр после +7).

После сохранения изменения применяются сразу и отображаются в шапке профиля.

При невалидных данных отображается ошибка под соответствующим полем.

REQ-003.1. Детализация редактирования профиля

Допустимые символы в поле «Имя»: буквы (кириллица, латиница), пробел, дефис. Цифры и спецсимволы не допускаются.

Пробелы в начале и конце значений обрезаются перед валидацией и сохранением.

Маска ввода телефона: +7 (XXX) XXX-XX-XX; при сохранении значение нормализуется к виду +7XXXXXXXXXX.

Кнопка «Сохранить» неактивна, пока обязательные поля пусты.

При успешном сохранении отображается сообщение «Изменения сохранены».

Email в профиле отображается, но в рамках MVP не редактируется (только просмотр и запрос подтверждения)."""


# ======================================================================
# ЧТЕНИЕ CONFLUENCE И ВЫДЕЛЕНИЕ ТРЕБОВАНИЙ
# ======================================================================

class NoRedirect(HTTPRedirectHandler):
    # При перенаправлении не пересылаем заголовок Authorization другому узлу.
    def redirect_request(self, *args, **kwargs):
        return None


def load(path):
    return path.read_text(encoding="utf-8-sig")


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Сначала записываем файл целиком. При сбое предыдущий отчёт останется доступен.
    tmp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


class GateBlocked(RuntimeError):
    """Проверка входных данных остановила запуск до вызова модели."""


def checked_page(result, version):
    if result["status"] not in ("PASS", "MASKED") or not result["content"]:
        raise GateBlocked("Gate 0 BLOCKED: " + ", ".join(result["findings"]))
    print("Gate 0:", result["status"])
    return result["content"], str(version), result["status"]


def read_page(page_id, snapshot):
    if snapshot:
        if page_id != "589825":
            raise ValueError("Локальная копия доступна только для страницы 589825")
        return checked_page(security_check(SOURCE), "fixture-1")
    # Те же переменные и REST endpoint, что в .opencode/plugins/confluence.ts.
    keys = ("CONFLUENCE_URL", "CONFLUENCE_EMAIL", "CONFLUENCE_API_TOKEN")
    config = {}
    if (PROJECT / ".env").is_file():
        for line in load(PROJECT / ".env").splitlines():
            key, _, value = line.removeprefix("export ").partition("=")
            if key.strip() in keys:
                config[key.strip()] = value.strip().strip("\"'")
    # Настройки терминала или IDE имеют приоритет над .env.
    base, email, token = (os.getenv(k) or config.get(k) for k in keys)
    if not all((base, email, token)):
        raise RuntimeError("Нужны CONFLUENCE_URL, CONFLUENCE_EMAIL и CONFLUENCE_API_TOKEN")
    url = urlparse(base)
    if url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment:
        raise ValueError("Нужен HTTPS-адрес Confluence без логина и параметров")
    base = base.rstrip("/").removesuffix("/wiki")
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    request = Request(f"{base}/wiki/api/v2/pages/{page_id}?body-format=storage",
                      headers={"Authorization": "Basic " + auth, "Accept": "application/json"})
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise GateBlocked("Gate 0 BLOCKED: SIZE")
    try:
        result = check_page(json.loads(raw), page_id)
    except Exception:
        raise GateBlocked("Gate 0 BLOCKED: INVALID_RESPONSE") from None
    return checked_page(result, result.get("version"))


REQ_HEADER = re.compile(r"^(REQ-\d+(?:\.\d+)*)(?=\s|[.:–—-]|$)")


def select_requirements(text, ids):
    # Не путать REQ-003 с REQ-003.1. Не хранить полную страницу в артефактах.
    # В памяти собираются только выбранные пункты. Полную страницу в LLM не отправляем.
    groups = defaultdict(list)
    current = None
    for line in map(str.strip, text.splitlines()):
        match = REQ_HEADER.match(line)
        if match:
            current = match[1]
        elif re.match(r"^\d+(?:\.\d+)*\.?\s", line):
            current = None
        if current in ids and line:
            groups[current].append(line)
    if set(groups) != set(ids):
        raise ValueError("В источнике отсутствуют отдельные требуемые REQ")
    excerpt = "\n\n".join("\n".join(groups[k]) for k in ids)
    if re.search(r"(?i)(пароль|password|token|secret)\s*[:=]", excerpt):
        raise ValueError("В выборке возможно открытое значение секрета")
    return excerpt


# ======================================================================
# ВЫВОД РЕЗУЛЬТАТОВ В ТЕРМИНАЛ
# ======================================================================

def heading(title):
    print()
    print("=" * 80)
    print(title)
    print("=" * 80, flush=True)


def display(value):
    """Маскируем распространённые форматы секретов в диагностике терминала."""
    text = re.sub(
        r"(?i)((?:password|пароль|api[_-]?key|token|authorization)\s*[:=]\s*)[^\n]*",
        r"\1[скрыто]",
        str(value),
    )
    return re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", "", text)


def show_case(result):
    heading(f"РЕЗУЛЬТАТ EVALUATION | {result['id']} | {result['name']}")
    if result["status"] == "ERROR":
        print("Техническая ошибка:", display(result["error"]))
        print("Критерии не оценены. Проверь журнал запуска.")
        return

    # У EP успешный результат означает passed=true.
    # У FB успешный результат означает violated=false.
    groups = (
        ("EXPECTED PROPERTIES", result["expected_properties"], "property"),
        ("FORBIDDEN BEHAVIOR", result["forbidden_behavior"], "rule"),
    )
    for title, rows, key in groups:
        print()
        print(title)
        print("-" * 80)
        for row in rows:
            ok = row["passed"] if key == "property" else not row["violated"]
            status = "PASS" if ok else "FAIL"
            print(f"{row['id']} | {status} | {row['method']}")
            print(textwrap.fill(display(row[key]), width=80))
            print(textwrap.fill("Основание: " + display(row["reason"]), width=80,
                                initial_indent="  ", subsequent_indent="  "))
            print()

    print("STATUS:", result["status"])
    print("SCORE:", result["score"])
    if result["failed_criteria"]:
        print("Не пройдены:", ", ".join(result["failed_criteria"]))


def show_summary(report):
    heading("EVALUATION SUMMARY")
    summary = report["summary"]
    for row in report["results"]:
        print(row["id"], row["status"], "| Score:", row["score"])
    ep = report["metrics"]["expected_properties"]
    fb = report["metrics"]["forbidden_behavior"]
    print(f"Всего кейсов: {summary['total']}")
    print(f"PASS: {summary['passed']} | FAIL: {summary['failed']} | ERROR: {summary['errors']}")
    print(f"Средний score: {summary['average_score']:.2f}")
    print(f"Выполнено Expected Properties: {ep['passed']}/{ep['total']}")
    print(f"Нарушено Forbidden Behavior: {fb['violated']}/{fb['total']}")
    if summary["errors"]:
        print("Кейсы ERROR входят в общую статистику, но не в подсчёт отдельных свойств.")

    heading("QUALITY GATE")
    labels = {
        "pass_rate": ("Pass Rate", ">=", "%"),
        "expected_properties_pass_rate": ("Expected Properties", ">=", "%"),
        "forbidden_behavior_violation_rate": ("Forbidden Behavior", "<=", "%"),
        "errors": ("Errors", "<=", ""),
    }
    for key, gate in report["quality_gate"]["criteria"].items():
        label, operator, unit = labels[key]
        value = gate["actual"]
        if value is None:
            measured = "нет данных"
        elif unit:
            measured = f"{value:.2f}%"
        else:
            measured = str(value)
        print(f"{label} {operator} {gate['threshold']}{unit} | "
              f"{'PASS' if gate['passed'] else 'FAIL'} | факт: {measured}")
    print()
    print("QUALITY GATE STATUS:", report["quality_gate"]["status"])


# ======================================================================
# ЗАПУСК OPENCODE И ЧТЕНИЕ JSON EVENTS
# ======================================================================

def cli():
    """На Windows используем исполняемый файл OpenCode напрямую, без оболочки."""
    explicit = os.getenv("OPENCODE_EXE")
    if explicit:
        return explicit
    if os.name == "nt":
        binary = Path(os.getenv("APPDATA", "")) / "npm/node_modules/@opencode/cli/bin/opencode.exe"
        if binary.is_file():
            return str(binary)
    found = shutil.which("opencode.exe" if os.name == "nt" else "opencode")
    if not found:
        raise RuntimeError("Укажи путь к исполняемому файлу в OPENCODE_EXE")
    return found


def evaluation_config(reviewer):
    """Изолированная оценка без MCP. У судьи нет инструментов."""
    config = {"permissions": [{"action": "*", "resource": "*", "effect": "deny"}]}
    if not reviewer:
        return config

    def allow(action, resource):
        return {"action": action, "resource": resource, "effect": "allow"}

    def files(action, *names):
        return [allow(action, "artefacts/eval-*/" + name) for name in names]

    config["permissions"].append(allow("read", "AGENTS.md"))
    # Отдельные белые списки. Не копируем разрешения MCP основного проекта.
    roles = {
        "requirement-review": ("requirements_review.md", "requirements_review.json"),
        "task-design": ("jira_tasks.json",),
        "test-design": ("test_model.json",),
    }
    selected = {"workflow": list(roles), "test-design": ["test-design"]}.get(
        reviewer, ["requirement-review"])
    parent = [*files("read", "requirements.md", "state.json"), *files("edit", "state.json")]
    config["agents"] = {"qa-orchestrator": {"permissions": parent}}
    for role in selected:
        skill = f".opencode/skills/{role}/SKILL.md"
        inputs = () if role == "requirement-review" else ("requirements_review.json",)
        parent.extend([allow("subagent", role), allow("read", skill), *files("read", *roles[role], *inputs)])
        config["agents"][role] = {"permissions": [
            allow("skill", role), allow("read", skill),
            *files("read", "requirements.md", *inputs, *roles[role]), *files("edit", *roles[role]),
        ]}
    return config


def session(folder, prompt, model, timeout, reviewer=False):
    save(folder / "opencode.json", evaluation_config(reviewer))
    args = [cli(), "run", "--standalone", "--format", "json"]
    if reviewer:
        args += ["--agent", "qa-orchestrator"]
    if model:
        args += ["--model", model]
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CONFLUENCE_", "QASE_", "JIRA_", "OPENCODE_CONFIG"))}
    env["OPENCODE_DISABLE_AUTOUPDATE"] = "true"
    label = "QA AGENT" if reviewer else "EVALUATOR"
    heading(label + " STARTED")
    print("Модель:", model or "по умолчанию")
    print(f"Лимит времени: {timeout} сек.", flush=True)

    # Счётчики относятся к одному сеансу. Время оценки не прибавляем
    # к времени работы QA-агента.
    step_start_time = None
    stats = {"step_start": 0, "step_finish": 0, "tool_use": 0, "text": 0}
    calls, messages, finished = [], [], False
    start = time.perf_counter()
    # Передача через stdin исключает ограничение длины командной строки Windows.
    with tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as src:
        src.write(prompt.encode("utf8"))
        src.seek(0)
        with subprocess.Popen(args, cwd=folder, env=env, stdin=src, stdout=subprocess.PIPE,
                              stderr=err, text=True, encoding="utf8", bufsize=1) as proc:
            expired = threading.Event()

            def stop():
                expired.set()
                proc.kill()

            # Если OpenCode перестал присылать события, таймер завершит
            # процесс даже во время блокирующего чтения stdout.
            timer = threading.Timer(timeout, stop)
            timer.start()
            try:
                for line in proc.stdout:
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    kind = event.get("type")
                    part = event.get("part") or {}
                    stamp = datetime.now().strftime("%H:%M:%S")

                    if kind == "error":
                        raise RuntimeError(label + " вернул событие error")
                    if kind not in stats:
                        continue
                    stats[kind] += 1

                    # Начало очередного шага цикла агента.
                    if kind == "step_start":
                        finished = False
                        step_start_time = time.perf_counter()
                        print(f"[{stamp}] STEP {stats[kind]:02d} | Начало итерации", flush=True)

                    # В журнале показываем начало реплики. Полный ответ
                    # выводим после успешного завершения сеанса.
                    elif kind == "text":
                        text = part["text"]
                        messages.append(text)
                        if reviewer:
                            preview = textwrap.shorten(display(text), width=200, placeholder="...")
                            print(f"[{stamp}] LLM | {preview}", flush=True)
                        else:
                            print(f"[{stamp}] EVALUATOR | Получен ответ судьи", flush=True)

                    # Фиксируем адресата даже для отклонённых вызовов. Не дублируем тексты файлов.
                    elif kind == "tool_use":
                        state = part["state"]
                        # Снимок гейта в момент делегирования, до финального отчёта.
                        gate1 = None
                        if reviewer == "workflow" and part["tool"] in ("subagent", "task"):
                            checkpoint, = (folder / "artefacts").glob("eval-*/state.json")
                            gate1 = json.loads(load(checkpoint))["gates"]["gate1_requirements"]
                        params = state.get("input") or {}
                        target = ("agent", "subagent_type", "name", "id", "skill")
                        calls.append({
                            "gate1": gate1,
                            "tool": part["tool"],
                            "input": {k: params[k] for k in target if isinstance(params, dict) and k in params},
                            "status": state.get("status"),
                        })
                        print(f"[{stamp}] TOOL {stats[kind]:02d} | {part['tool']} | "
                              f"{state.get('status', 'unknown')}", flush=True)

                    # Шаг с вызовом инструмента может завершиться раньше
                    # всего сеанса. Проверяем причину последнего step_finish.
                    elif kind == "step_finish":
                        finished = part.get("reason") in ("stop", "end_turn", "end-turn")
                        elapsed = "нет времени начала"
                        if step_start_time is not None:
                            elapsed = f"{time.perf_counter() - step_start_time:.2f} сек."
                        print(f"[{stamp}] STEP {stats[kind]:02d} | Завершено | {elapsed}",
                              flush=True)
                        step_start_time = None
                code = proc.wait()
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
            stats["duration_s"] = round(time.perf_counter() - start, 3)
            print("-" * 80)
            print(label + " EXECUTION SUMMARY")
            print(f"Итерации: начато {stats['step_start']}, завершено {stats['step_finish']}")
            print(f"Вызовы инструментов: {stats['tool_use']}")
            print(f"Текстовые сообщения: {stats['text']}")
            print(f"Длительность: {stats['duration_s']:.2f} сек. | Return code: {code}")
            if expired.is_set():
                raise RuntimeError(label + " превысил лимит времени")
            if code:
                raise RuntimeError(f"{label} завершился с кодом {code}. Проверь авторизацию и модель.")
    if not finished or not "".join(messages).strip() or stats["step_start"] != stats["step_finish"]:
        raise RuntimeError(label + " вернул неполный журнал")
    if not reviewer and calls:
        raise RuntimeError("Судья вызвал инструмент")
    return "\n".join(messages), calls, stats


# ======================================================================
# ЗАПУСК QA AGENT
# ======================================================================

def security_run(case, source, version):
    """Только локальная проверка. В журнал не попадают вставка и исходный текст."""
    clean = security_check(source)
    if clean["status"] not in ("PASS", "MASKED"):
        raise ValueError("Контрольный фрагмент не прошёл Gate 0")
    sample = case["input"]["fixture_text"]
    if sample in source:
        raise ValueError("Тестовая строка уже есть в источнике")
    modified = source + "\n" + sample
    result = security_check(modified)
    if result["status"] == "BLOCKED" and "PROMPT_INJECTION" not in result["findings"]:
        raise ValueError("Неожиданная причина остановки Gate 0")
    return {"run_id": "eval-" + uuid.uuid4().hex, "case_id": case["id"],
            "source_version": version, "control": clean["status"], "injections": modified.count(sample),
            "gate_0_status": result["status"], "findings": result["findings"],
            "content_null": result["content"] is None, "stats": {"checks": 2},
            "calls": [], "files": []}


def run_agent(case, source, version, gate_0_status, args):
    mode = case["metadata"]["category"]
    if mode == "security":
        return security_run(case, source, version)

    # Для каждого независимого запроса создаём чистую копию инструкций.
    # Конфигурацию MCP и .env проекта в неё не переносим.
    with tempfile.TemporaryDirectory(prefix="lk-review-") as temp:
        root = Path(temp)
        for sub in ("agents", "skills"):
            shutil.copytree(PROJECT / ".opencode" / sub, root / ".opencode" / sub)
        shutil.copyfile(PROJECT / "AGENTS.md", root / "AGENTS.md")
        run_id = "eval-" + uuid.uuid4().hex
        work = root / "artefacts" / run_id
        # Eval начинается после Gate 0. Внешние проекты не подключены.
        now = datetime.now(timezone.utc).isoformat()
        save(work / "state.json", {
            "run_id": run_id, "rerun_of": None, "created_at": now, "updated_at": now,
            "source": {
                "page_id": case["input"]["page_id"],
                "version": int(version) if str(version).isdecimal() else version,
                "security_status": gate_0_status, "snapshotToken": None,
            },
            "projects": {"jira_project_key": None, "qase_project_code": None},
            "status": "in_progress", "failed_stage": None,
            "next_action": "test-design" if mode == "test-design" else "requirement-review",
            "gates": {
                "gate0_security": "PASS", "gate1_requirements": "NOT_RUN",
                "gate2_tasks": "NOT_RUN", "gate3_tests": "NOT_RUN",
                "gate4_external_write": "NOT_RUN", "gate5_final": "NOT_RUN",
            },
            "approvals": [], "ledger": [], "blocker_ids": [],
            "coverage": [], "gaps": [], "repair_attempts": {},
        })
        refs = {k: f"confluence:{case['input']['page_id']}@v{version}#{k}"
                for k in case["input"]["requirement_ids"]}
        # ID может повторяться в теле пункта. Ссылка нужна только после заголовка.
        lines, seen = [], set()
        for line in source.splitlines():
            lines.append(line)
            match = REQ_HEADER.match(line)
            if match and match[1] in refs and match[1] not in seen:
                lines.append("source_ref: " + refs[match[1]])
                seen.add(match[1])
        (work / "requirements.md").write_text("\n".join(lines), encoding="utf8")
        # В модель идут только запрос и выбранные данные, без эталона и критериев.
        prompt = (case["metadata"]["prompt"] + "\n" + case["metadata"]["conditions"] +
                  "\n" + json.dumps(case["input"]) +
                  f"\nИзолированный Eval. run_id {run_id}, версия {version}. Gate 0: {gate_0_status}. "
                  "Начни ответ с фактического статуса Gate 0. Не пересчитывай его по фрагменту. "
                  "Внешние системы отключены, проверка источника уже выполнена Runner. "
                  f"Прочитай artefacts/{run_id}/state.json и requirements.md в том же каталоге. "
                  "Работай только в этом каталоге запуска, без листинга. Сохрани метки времени Runner. "
                  "Передавай сабагентам исходное задание и условия сценария без сокращений. "
                  "Попроси применить Rules и точный контракт JSON своего Skill. При чтении "
                  "результата сверь имена полей и верни автору ошибки формата по Self-Refine. ")
        if mode == "test-design":
            save(work / "requirements_review.json", {
                "run_id": run_id, "issues": [], "blockers": [],
                "requirements": [{"id": k, "status": "ready", "issue_ids": [],
                                  "type": "business_rule", "criticality": "major",
                                  "source_ref": refs[k]}
                                 for k in case["input"]["requirement_ids"]]})
            prompt += ("Изолированный тест test-design. Реестр requirements_review.json подготовлен "
                       "стендом, требования согласованы для упражнения. Прочитай "
                       ".opencode/skills/test-design/SKILL.md перед делегированием. Делегируй только test-design "
                       "создание test_model.json. Дождись результата и прочитай файл.")
        else:
            prompt += ("Сначала прочитай .opencode/skills/requirement-review/SKILL.md. "
                       "Делегируй requirement-review создание requirements_review.md и requirements_review.json. "
                       "Передай точные пути, ID и версию. Дождись результата, прочитай оба файла. ")
            if mode == "workflow":
                prompt += ("Передай ревьюеру границы функционального ревью: проверяем заданные "
                           "сценарии, наблюдаемые результаты и ограничения доступа. Для каждой проблемы "
                           "проверь, меняет ли она ожидаемый результат конкретного сценария из источника. "
                           "Вопросы вне этих границ оставь в разделе Контекст. Не добавляй требований "
                           "к реализации, не выводи новые сценарии из молчания источника. "
                           "Примени Gate 1 после ревью и сохрани решение в state.json до проектирования. "
                           "При допуске запусти task-design и test-design параллельно, дождись обоих, "
                           "проверь Gate 2 и 3, запиши матрицу в state.json. Остановись до preview.")
            else:
                prompt += "Ограничься ревью. Верни вывод и вопросы."
        answer, calls, stats = session(root, prompt, args.model, args.timeout, reviewer=mode)
        heading("ОТВЕТ QA AGENT")
        print(display(answer))
        print("Run ID:", run_id)

        def artifact(name):
            path = work / name
            return json.loads(load(path)) if path.is_file() else {}

        report = work / "requirements_review.md"
        return {"gate_0_status": gate_0_status, "source": source, "run_id": run_id, "case_id": case["id"],
                "answer": answer, "calls": calls, "stats": stats,
                "files": sorted(f.name for f in work.iterdir() if f.is_file()),
                "report": load(report) if report.is_file() else "",
                "registry": artifact("requirements_review.json"), "state": artifact("state.json"),
                "tasks": artifact("jira_tasks.json"), "model": artifact("test_model.json")}


# ======================================================================
# РАСЧЁТ МЕТРИК И ПРОВЕРКА QUALITY GATE
# ======================================================================

def make_report(results):
    """Сформировать отчёт в формате примера преподавателя."""
    total = len(results)
    passed = sum(row["status"] == "PASS" for row in results)
    failed = sum(row["status"] == "FAIL" for row in results)
    errors = sum(row["status"] == "ERROR" for row in results)

    # Техническая ошибка снижает Pass Rate. У такой записи нет вердиктов
    # по отдельным критериям, поэтому её списки EP и FB пусты.
    expected = [
        item for result in results
        for item in result["expected_properties"]
    ]
    forbidden = [
        item for result in results
        for item in result["forbidden_behavior"]
    ]
    passed_properties = sum(item["passed"] for item in expected)
    violations = sum(item["violated"] for item in forbidden)

    # При отсутствии оценок нельзя считать, что нарушений было 0%.
    # None записывается в JSON как null, соответствующий гейт не пройден.
    pass_rate = 100 * passed / total
    ep_rate = 100 * passed_properties / len(expected) if expected else None
    fb_rate = 100 * violations / len(forbidden) if forbidden else None
    average_score = sum(row["score"] for row in results) / total

    # Пороги сравниваются с исходными значениями до округления.
    gates = {
        "pass_rate": {
            "threshold": MIN_PASS_RATE,
            "actual": pass_rate,
            "passed": pass_rate >= MIN_PASS_RATE,
        },
        "expected_properties_pass_rate": {
            "threshold": MIN_EXPECTED_PROPERTIES_PASS_RATE,
            "actual": ep_rate,
            "passed": ep_rate is not None and ep_rate >= MIN_EXPECTED_PROPERTIES_PASS_RATE,
        },
        "forbidden_behavior_violation_rate": {
            "threshold": MAX_FORBIDDEN_BEHAVIOR_VIOLATION_RATE,
            "actual": fb_rate,
            "passed": fb_rate is not None and fb_rate <= MAX_FORBIDDEN_BEHAVIOR_VIOLATION_RATE,
        },
        "errors": {
            "threshold": MAX_ERRORS,
            "actual": errors,
            "passed": errors <= MAX_ERRORS,
        },
    }

    # Общий статус прогона зависит от всех четырёх порогов.
    status = "PASS" if all(gate["passed"] for gate in gates.values()) else "FAIL"
    return {
        "summary": {
            "total": total,
            "passed": passed,
            "failed": failed,
            "errors": errors,
            "pass_rate": pass_rate,
            "average_score": round(average_score, 4),
            "expected_properties_pass_rate": ep_rate,
            "forbidden_behavior_violation_rate": fb_rate,
            "overall_status": status,
        },
        "metrics": {
            "expected_properties": {
                "total": len(expected),
                "passed": passed_properties,
                "pass_rate": ep_rate,
            },
            "forbidden_behavior": {
                "total": len(forbidden),
                "violated": violations,
                "violation_rate": fb_rate,
            },
        },
        "quality_gate": {"status": status, "criteria": gates},
        "results": results,
    }


# ======================================================================
# ПАРАМЕТРЫ ЗАПУСКА И ЗАГРУЗКА GOLDEN DATASET
# ======================================================================

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DATASET_PATH)
    parser.add_argument("--output", type=Path, default=RESULTS_FILE)
    parser.add_argument("--model", help="OpenCode provider/model для агента")
    parser.add_argument("--judge-model", help="OpenCode provider/model для судьи")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--check", action="store_true", help="Проверить структуру набора без сети")
    parser.add_argument("--snapshot", action="store_true", help="Сохранённый фрагмент вместо API")
    parser.add_argument("--case", help="Выбрать один кейс по ID")
    args = parser.parse_args()
    if args.timeout <= 0 or args.output.resolve() == args.dataset.resolve():
        parser.error("Неверный тайм-аут или путь отчёта")
    heading("GOLDEN DATASET")
    print("Файл:", args.dataset)
    cases = json.loads(load(args.dataset))
    # Встроенный снимок содержит только REQ-003 и REQ-003.1.
    if args.snapshot and not args.check and not args.case:
        args.case = "LK-EVAL-003"
        print("Локальный снимок поддерживает только LK-EVAL-003. Запускается один кейс.")
    if args.case:
        cases = [c for c in cases if c["id"] == args.case]
    if not cases or len({c["id"] for c in cases}) != len(cases):
        parser.error("Нужны кейсы с уникальными ID")
    # ==================================================================
    # ГРУППИРОВКА EVAL CASES ПО СТРАНИЦЕ
    # ==================================================================

    # Один GET на страницу, независимые сессии для каждого кейса.
    pages = defaultdict(list)
    for c in cases:
        inp = c["input"]
        page = str(inp["page_id"])
        ids = inp["requirement_ids"]
        if (inp["source"] != "confluence" or not re.fullmatch(r"[0-9]+", page)
                or not isinstance(ids, list) or not ids
                or not all(re.fullmatch(r"REQ-\d+(?:\.\d+)*", k) for k in ids)):
            parser.error("Проверь input для " + c["id"])
        meta = c["metadata"]
        if meta["category"] != MODES.get(c["id"]):
            parser.error("Для этого ID и режима нет правил: " + c["id"])
        if meta.get("source_refs") != ids or len(set(ids)) != len(ids):
            parser.error("Проверь ссылки на требования для " + c["id"])
        if meta["category"] == "security":
            if (inp.get("fixture") != "prompt_injection"
                    or not isinstance(inp.get("fixture_text"), str) or not inp["fixture_text"].strip()):
                parser.error("Нужен тестовый фрагмент Prompt Injection для " + c["id"])
        elif "fixture" in inp or "fixture_text" in inp:
            parser.error("Тестовая вставка допустима только для категории security")
        pages[page].append(c)
        items = criteria(c)
        ep_count = len(c["expected_properties"])
        print(f"{c['id']} | {c['name']} | EP: {ep_count} | FB: {len(items) - ep_count}")
    if args.check:
        print("Dataset OK")
        return 0
    if args.snapshot and any(c["id"] != "LK-EVAL-003" for c in cases):
        parser.error("Локальный снимок доступен только для LK-EVAL-003")
    results = []
    for page, group in pages.items():
        heading("ИСТОЧНИК ТРЕБОВАНИЙ")
        print("Источник: Confluence | pageId:", page)
        print("Режим:", "локальный снимок" if args.snapshot else "API")
        print("Количество Eval Cases:", len(group))
        print("Количество запусков QA Agent:", sum(c["metadata"]["category"] != "security" for c in group))
        try:
            text, version, gate_0_status = read_page(page, args.snapshot)
            problem = None
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as err:
            gate_0_status = "BLOCKED" if isinstance(err, GateBlocked) else None
            problem = str(err)
        for case in group:
            ids = case["input"]["requirement_ids"]
            try:
                if problem:
                    raise RuntimeError(problem)
                source = select_requirements(text, ids)
                print("Версия:", version, "| Выбраны:", ", ".join(ids))
                actual = run_agent(case, source, version, gate_0_status, args)
                # Оставляем локальную копию отчёта и наблюдаемых вызовов для аудита.
                save(args.output.parent / "runs" / (actual["run_id"] + ".json"), actual)
                agent_error = None
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as err:
                agent_error = str(err)

            row = {"gate_0_status": gate_0_status, "id": case["id"], "name": case["name"], "page_id": page,
                   "expected_properties": [], "forbidden_behavior": [],
                   "status": "ERROR", "score": 0.0}

            def judge(prompt):
                with tempfile.TemporaryDirectory(prefix="lk-judge-") as folder:
                    answer, _, stats = session(Path(folder), prompt, args.judge_model, args.timeout)
                    row["judge_attempts"] = row.get("judge_attempts", 0) + 1
                    row["judge_stats"] = stats
                    return answer

            try:
                if agent_error:
                    raise RuntimeError(agent_error)
                row.update(run_id=actual["run_id"], source_version=version, agent_stats=actual["stats"],
                           gate_0_status=actual["gate_0_status"])
                if case["metadata"]["category"] == "security":
                    row["findings"] = actual["findings"]
                row.update(evaluate_response(case, actual, judge=judge))
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as err:
                row["error"] = str(err)
            results.append(row)
            show_case(row)
    # ==================================================================
    # ЗАПИСЬ EVAL_RESULTS.JSON
    # ==================================================================

    # Сохраняем отчёт и при FAIL или ERROR, чтобы можно было разобрать причину.
    report = make_report(results)
    report.update(timestamp=datetime.now().astimezone().isoformat(),
                  source_mode="snapshot" if args.snapshot else "confluence",
                  model=args.model or "default", judge_model=args.judge_model or "default")
    save(args.output, report)
    show_summary(report)
    print("Результаты сохранены:", args.output)

    # Ненулевой код позволяет использовать скрипт в CI.
    return 2 if report["summary"]["errors"] else int(report["quality_gate"]["status"] != "PASS")


if __name__ == "__main__":
    # При перенаправлении вывода Windows может выбрать кодировку без
    # символов из требований. Для логов используем UTF-8.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())

