"""Проверка матрицы разрешений OpenCode V2 без MCP и LLM."""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals"))
from eval_runner import evaluation_config

CONFIG = json.loads((ROOT / "opencode.json").read_text("utf8"))
QA = "qa-orchestrator"
ROLES = {
    QA: {"requirements.md", "state.json", "dry_run_preview.md", "summary.md"},
    "requirement-review": {"requirements_review.md", "requirements_review.json"},
    "task-design": {"jira_tasks.json"},
    "test-design": {"test_model.json"},
}
CREATE = ("jira_createJiraIssue", "qase_qase_suite_create", "qase_qase_case_create")


def matches(pattern, value):
    expression = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
    return re.fullmatch(expression, value.replace("\\", "/"), re.I) is not None


def effect(role, action, resource="*", config=CONFIG):
    rules = config["permissions"] + config.get("agents", {}).get(role, {}).get("permissions", [])
    for rule in reversed(rules):
        if matches(rule["action"], action) and matches(rule["resource"], resource):
            return rule["effect"]
    return "ask"


class PermissionsTests(unittest.TestCase):
    def test_default_deny(self):
        for role in (*ROLES, "build"):
            for action in ("shell", "grep", "glob", "webfetch", "external_directory",
                           "execute", "future_tool", "opencode_read_mcp_resource"):
                self.assertEqual(effect(role, action), "deny", (role, action))

    def test_private_files(self):
        for role in ROLES:
            for path in (".env", ".env.local", ".git/config", "opencode.json",
                         ".opencode/plugins/confluence.ts", "evals/results/runs/log.json"):
                for action in ("read", "edit"):
                    self.assertEqual(effect(role, action, path), "deny", (role, action, path))

    def test_instructions_read_only(self):
        for role in ROLES:
            self.assertEqual(effect(role, "edit", "AGENTS.md"), "deny")
            self.assertEqual(effect(role, "edit", f".opencode/skills/{role}/SKILL.md"), "deny")

    def test_artifact_ownership(self):
        for role, own in ROLES.items():
            for name in set.union(*ROLES.values()):
                path = "artefacts/run-20261225T140426Z-589825/" + name
                self.assertEqual(effect(role, "edit", path), "allow" if name in own else "deny",
                                 (role, name))
                if name in own:
                    self.assertEqual(effect(role, "read", path), "allow")

    def test_delegation(self):
        for role in ROLES:
            for target in (*ROLES, "general", "explore"):
                allowed = role == QA and target in ROLES and target != QA
                self.assertEqual(effect(role, "subagent", target), "allow" if allowed else "deny")

    def test_own_skill(self):
        for role in ROLES.keys() - {QA}:
            for skill in ROLES.keys() - {QA}:
                self.assertEqual(effect(role, "skill", skill), "allow" if skill == role else "deny")

    def test_read_and_hash_only_for_orchestrator(self):
        for role in ROLES:
            for action in ("confluence_get_page", "qa_payload_hash", "jira_getJiraIssue",
                           "jira_searchJiraIssuesUsingJql", "qase_qase_get", "qase_qase_list"):
                self.assertEqual(effect(role, action), "allow" if role == QA else "deny")

    def test_clock_only_for_workflow_orchestrator(self):
        isolated = evaluation_config(True)
        for role in (*ROLES, "build"):
            self.assertEqual(effect(role, "qa_utc_now"), "allow" if role == QA else "deny")
            self.assertEqual(effect(role, "qa_utc_now", config=isolated), "deny")

    def test_creation_requires_approval(self):
        for action in CREATE:
            self.assertEqual(effect(QA, action), "ask")

    def test_subagents_cannot_create(self):
        for role in ROLES.keys() - {QA}:
            for action in CREATE:
                self.assertEqual(effect(role, action), "deny")

    def test_unsafe_mcp_tools(self):
        for role in ROLES:
            for action in ("jira_executeWrite", "jira_executeRead", "jira_executeDestructive",
                           "jira_getConfluenceContent", "jira_editJiraIssue", "jira_transitionJiraIssue",
                           "qase_qase_case_delete", "qase_qase_case_update", "qase_qase_suite_delete",
                           "qase_qase_case_bulk_create", "qase_qase_project_access_grant"):
                self.assertEqual(effect(role, action), "deny", (role, action))

    def test_review_isolated(self):
        c = evaluation_config(True)
        self.assertNotIn("mcp", c)
        for role in ROLES:
            for action in (*CREATE, "confluence_get_page", "shell"):
                self.assertEqual(effect(role, action, config=c), "deny")
        for target in ROLES.keys() - {QA}:
            self.assertEqual(effect(QA, "subagent", target, c),
                             "allow" if target == "requirement-review" else "deny")
        path = "artefacts/eval-abc/requirements_review.json"
        self.assertEqual(effect(QA, "edit", path, c), "deny")
        self.assertEqual(effect("requirement-review", "edit", path, c), "allow")

    def test_judge_no_tools(self):
        self.assertEqual(evaluation_config(False), {
            "permissions": [{"action": "*", "resource": "*", "effect": "deny"}]})
