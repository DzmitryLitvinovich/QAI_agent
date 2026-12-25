# QAI Agent — Multi-Agent QA Workflow

Учебный проект по декомпозиции QA Agent Instructions на специализированных агентов и организации их совместной работы в OpenCode.

Проект рассчитан на запуск из IntelliJ IDEA через встроенный Terminal. Основной агент — `qa-orchestrator`; он управляет workflow и делегирует отдельные этапы специализированным агентам.

## 1. Архитектура

| Агент | Роль | Результат |
|---|---|---|
| `qa-orchestrator` | Координирует процесс, вызывает subagents, проверяет Quality Gates, управляет подтверждениями и интеграциями | `state.json`, `summary.md` и контроль всего workflow |
| `requirement-review` | Анализирует полноту, однозначность, противоречия и риски требований | `requirements_review.md`, `requirements_review.json` |
| `task-design` | Проектирует Jira-задачи только по требованиям со статусом `ready` | `jira_tasks.json` |
| `test-design` | Проектирует Qase suites и test cases по требованиям со статусом `ready` | `test_model.json` |

Общие правила находятся в AGENTS.md. Порядок этапов, контракты артефактов и Quality Gates определены в .opencode/agents/qa-orchestrator.md. Детальные инструкции конкретных этапов находятся в Skills (.opencode/skills/*/SKILL.md).

## 2. Структура проекта

```text
QAI_agent/
├── AGENTS.md
├── README.md
├── opencode.json
├── .env.example
├── .gitignore
├── .opencode/
│   ├── agents/
│   │   ├── qa-orchestrator.md
│   │   ├── requirement-review.md
│   │   ├── task-design.md
│   │   └── test-design.md
│   ├── skills/
│   │   ├── requirement-review/SKILL.md
│   │   ├── task-design/SKILL.md
│   │   └── test-design/SKILL.md
│   └── plugins/
│       └── confluence.ts
└── artefacts/
```

## 3. Использованные интеграции

- **Confluence** — чтение страницы требований через локальный plugin `.opencode/plugins/confluence.ts`.
- **Jira** — MCP endpoint Atlassian, настроенный в `opencode.json`.
- **Qase** — MCP server, запускаемый через `npx`; токен передаётся через `QASE_API_TOKEN`.

Для Confluence необходимы переменные окружения:
- `CONFLUENCE_URL`
- `CONFLUENCE_EMAIL`
- `CONFLUENCE_API_TOKEN`

Для Qase:
- `QASE_API_TOKEN`

Перед запуском создай локальный `.env` или настрой переменные окружения ОС/IDE. Не коммить `.env` и не вставляй реальные токены в `opencode.json`, инструкции агентов или артефакты.

## 4. Запуск из IntelliJ IDEA

1. Открой папку `QAI_agent` в IntelliJ IDEA.
2. Установи Node.js и OpenCode, если они ещё не установлены.
3. Открой встроенный Terminal в IDEA (`Alt+F12`).
4. Проверь доступность OpenCode:

   ```bash
   opencode --version
   ```

5. Настрой переменные окружения для Confluence и Qase (см. раздел выше). Для Jira пройди предусмотренную Atlassian авторизацию, если OpenCode её запросит.
6. Из корня проекта запусти:

   ```bash
   opencode
   ```

7. Используй `qa-orchestrator` (он указан как `default_agent` в `opencode.json`).

Перед первым запуском проверь доступность MCP-интеграций и используй безопасный dry-run. Не разрешай запись в Jira/Qase до просмотра preview и отдельного явного подтверждения.

## 5. Пример задания Orchestrator

Подставь реальные идентификаторы своей страницы и проектов:

```text
Выполни QA workflow для Confluence page ID: <PAGE_ID>.
Jira project key: <PROJECT_KEY>.
Qase project code: <QASE_CODE>.
Создай новый run_id и сохрани артефакты в artefacts/<run_id>/.
Сначала выполни анализ требований и подготовь dry-run preview.
Не создавай и не изменяй сущности в Jira/Qase до отдельного подтверждения.
```

## 6. Workflow и контроль качества

Gate 0 проверяет текст Confluence перед передачей модели. Плагину нужен Python 3.10+. На Windows он проверяет установки в %LOCALAPPDATA%/Programs/Python, затем PATH. Для явного выбора задай переменную окружения QAI_PYTHON с абсолютным путём к python.exe и перезапусти OpenCode. При BLOCKED поле findings содержит код причины без исходных данных. Eval Runner применяет те же проверки к странице и локальному снимку. При PASS используется проверенный текст, при MASKED — текст с заменами email, телефонов и паролей. При BLOCKED или ошибке обработка останавливается. Eval Runner отмечает такой кейс как ERROR без оценки. Регулярные выражения распознают известные шаблоны секретов и попыток изменить инструкции, но могут пропустить новые формулировки.

Локальные тесты без ключей и LLM запускаются командой `python -m unittest discover -s tests -v`. GitHub Actions запускает Security Tests при push и pull request.

1. Оркестратор уточняет ID страницы и проверяет оба проекта до чтения Confluence. После успешного Gate 0 плагин резервирует для нового запуска каталог `artefacts/run-YYYYMMDDTHHMMSSZ-<page_id>/` по времени UTC. Повторные проверки и resume не создают каталог. Оркестратор сохраняет состояние и нормализованный `requirements.md`.
2. `requirement-review` выполняет анализ и формирует отчёт со статусами `ready`, `ambiguous`, `conflict`, `incomplete`.
3. Gate 1 проверяет все требования. Если есть хотя бы один нерешённый `blocker`, оркестратор останавливает весь запуск, записывает `status = blocked` и причину в `state.json` и показывает вопросы по требованиям. Подтверждение пользователя и `resume` не снимают блокировку. Исправь требования в Confluence и запусти повторное ревью в новом запуске с `rerun_of`. Если блокеров нет, оркестратор запускает `task-design` и `test-design` параллельно для готовых требований. При частичной готовности сначала согласуй список `ready`.
4. Специализированные агенты создают локальные проектные артефакты, но не выполняют внешние write-операции.
5. Orchestrator проверяет Jira/Test Design Quality Gates, формирует dry-run preview и запрашивает подтверждение.
6. После подтверждения оркестратор проверяет возможные дубликаты, перед каждой записью в Jira или Qase сверяет версию источника и повторяет Gate 1. Результаты операций сохраняются в журнале.
7. После успешной сверки всех операций на Gate 4 оркестратор формирует отчёт. Итоговый `summary.md` фиксирует результаты, блокеры и статусы Quality Gates.

В `.opencode/agents/qa-orchestrator.md` определены пять Quality Gates: Requirements Review, Jira Design, Test Design, External Write и Final.

## 7. Надёжность и ограничения

В `AGENTS.md` и `.opencode/agents/qa-orchestrator.md` заданы правила:
- **Idempotency:** operation ledger, предварительный поиск, сверка payload и read-back; при неопределённом исходе запись получает статус `unknown` до reconciliation.
- **Partial Failures:** успешные результаты сохраняются независимо от ошибок соседних операций; предусмотрены checkpoints и безопасное возобновление.
- **Human in the Loop:** внешние create/write операции запрещены до явного подтверждения пользователя, привязанного к целевому проекту и payload.

Это правила и контракты поведения агентов. Их реальное выполнение зависит от подключённых MCP-инструментов и должно быть проверено в окружении запуска. Предварительный поиск и ledger не гарантируют строгую exactly-once семантику, если целевая API не поддерживает idempotency key или уникальные ограничения.

Документация OpenCode: https://opencode.ai/docs/

## 8. Безопасность и настройка окружения

В OpenCode V2 проект по умолчанию запрещает инструменты. Запускай `qa-orchestrator` интерактивно без `--auto`. Для создания выбирай разовое разрешение после сверки preview. Постоянное разрешение может убрать следующий запрос. Отказ останавливает операцию. Для повторной загрузки правил начни новый сеанс.

| Роль | Разрешённая запись |
|---|---|
| Оркестратор | requirements.md, state.json, dry_run_preview.md, summary.md. Создание задачи Jira, сьюта и кейса Qase требует подтверждения |
| requirement-review | requirements_review.md и requirements_review.json |
| task-design | jira_tasks.json |
| test-design | test_model.json |

Только оркестратор читает Confluence через Gate 0, ищет и сверяет сущности Jira и Qase. SHA-256 рассчитывает локальный инструмент `qa_payload_hash`. Shell, прямое чтение .env, изменение конфигурации и удаление внешних сущностей запрещены. Шаблон `artefacts/run-*/` разделяет типы файлов по ролям, но не изолирует разные запуски одной роли. Для Evaluation создаётся отдельный временный проект без MCP, где разрешено только ревью. Судья работает без инструментов.

Проверка правил и регрессий — `python -m unittest discover -s tests -v`.

В PowerShell из корня проекта создай локальный файл, если его ещё нет.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Заполни свои значения в `.env` или передай их через переменные окружения процесса. Для Confluence укажи базовый URL без `/wiki`. Не публикуй заполненный файл.

При push и pull request GitHub Actions запускает Gitleaks для поиска секретов в истории Git. Если подключён локальный хук `pre-commit`, Gitleaks также проверяет подготовленные изменения перед коммитом.
