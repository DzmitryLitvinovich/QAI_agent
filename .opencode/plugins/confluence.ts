import { existsSync, mkdirSync, readdirSync } from "node:fs"
import { isAbsolute, join } from "node:path"
import { execFile } from "node:child_process"
import { fileURLToPath } from "node:url"
import { Plugin } from "@opencode/plugin"

const checker = fileURLToPath(new URL("../../guardrails/security_check.py", import.meta.url))
function blocked(reason: string): string {
    return JSON.stringify({ status: "BLOCKED", content: null, findings: [reason] })
}

// Reserve only a fresh directory, never reuse another run's files.
function reserveRun(pageId: string): string {
    const createdAt = new Date().toISOString()
    const stamp = createdAt.slice(0, 19).replace(/[-:]/g, "") + "Z"
    const runId = "run-" + stamp + "-" + pageId
    const base = fileURLToPath(new URL("../../artefacts/", import.meta.url))
    mkdirSync(base, { recursive: true })
    mkdirSync(join(base, runId))
    return runId
}

function pythonExecutable(): string | undefined {
    const configured = process.env.QAI_PYTHON
    if (configured) return isAbsolute(configured) && existsSync(configured) ? configured : undefined
    // OpenCode в IDE может унаследовать PATH с заглушкой WindowsApps.
    if (process.platform === "win32" && process.env.LOCALAPPDATA) {
        const base = join(process.env.LOCALAPPDATA, "Programs", "Python")
        if (existsSync(base)) {
            const installed = readdirSync(base)
                .filter(name => /^Python3[1-9][0-9]$/.test(name))
                .sort().reverse()
                .map(name => join(base, name, "python.exe"))
                .find(path => existsSync(path))
            if (installed) return installed
        }
    }
    return "python"
}

async function checkedPage(response: Response, pageId: string): Promise<string> {
    if (!response.ok) return blocked("HTTP_" + response.status)
    if (!response.body) return blocked("EMPTY_RESPONSE")
    if (!existsSync(checker)) return blocked("CHECKER_NOT_FOUND")
    const python = pythonExecutable()
    if (!python) return blocked("PYTHON_NOT_FOUND")
    const reader = response.body.getReader()
    const chunks: Uint8Array[] = []
    let size = 0
    while (true) {
        const { done, value } = await reader.read()
        if (done) break
        size += value.byteLength
        if (size > 4_000_000) {
            await reader.cancel()
            return blocked("SIZE")
        }
        chunks.push(value)
    }
    return new Promise((resolve) => {
        const child = execFile(python, ["-I", checker, pageId],
            { timeout: 15000, windowsHide: true, maxBuffer: 32_000_000, encoding: "utf8" },
            (error, stdout) => {
                if (error) {
                    const reason = error.code === "ENOENT" ? "PYTHON_NOT_FOUND"
                        : error.killed ? "CHECK_TIMEOUT" : "CHECK_PROCESS_FAILED"
                    return resolve(blocked(reason))
                }
                try {
                    const result = JSON.parse(stdout)
                    if (result.status === "BLOCKED" && result.content === null) return resolve(stdout)
                    if (["PASS", "MASKED"].includes(result.status) && result.id === pageId &&
                        typeof result.content === "string" && result.content.trim() &&
                        Number.isInteger(result.version) && result.version > 0) return resolve(stdout)
                } catch { /* Не возвращаем исходный ответ при ошибке проверки. */ }
                resolve(blocked("INVALID_CHECK_RESULT"))
            })
        if (!child.stdin) return resolve(blocked("CHECK_STDIN_FAILED"))
        child.stdin.on("error", () => resolve(blocked("CHECK_STDIN_FAILED")))
        child.stdin.end(Buffer.concat(chunks))
    })
}

function confluenceEnv() {
    const baseUrl = process.env.CONFLUENCE_URL?.replace(/\/+$/, "")
    const email = process.env.CONFLUENCE_EMAIL
    const token = process.env.CONFLUENCE_API_TOKEN

    if (!baseUrl || !email || !token) {
        throw new Error(
            "Не заданы переменные окружения Confluence: CONFLUENCE_URL, CONFLUENCE_EMAIL, CONFLUENCE_API_TOKEN"
        )
    }

    return {
        baseUrl,
        auth: Buffer.from(`${email}:${token}`).toString("base64")
    }
}

export default Plugin.define({
    id: "confluence",

    async setup(ctx) {
        await ctx.tool.transform((editor) => {
            editor.add({
                name: "confluence_get_page",
                description: "Gate 0 после проверки проектов. newRun=true только для нового запуска, false для resume и сверок. BLOCKED останавливает запуск.",
                input: {
                    type: "object",
                    properties: {
                        pageId: { type: "string", pattern: "^[1-9][0-9]*$" },
                        jiraProjectKey: { type: "string", minLength: 1 },
                        qaseProjectCode: { type: "string", minLength: 1 },
                        newRun: { type: "boolean" }
                    },
                    required: ["pageId", "jiraProjectKey", "qaseProjectCode", "newRun"],
                    additionalProperties: false
                },
                options: { codemode: true },
                execute: async (input, context) => {
                    if (context.agent !== "qa-orchestrator") return { content: blocked("PERMISSION_DENIED") }
                    const { pageId, jiraProjectKey, qaseProjectCode, newRun } = input as {
                        pageId: string, jiraProjectKey: string, qaseProjectCode: string, newRun: boolean
                    }
                    if (typeof pageId !== "string" || !/^[1-9][0-9]*$/.test(pageId) ||
                        typeof jiraProjectKey !== "string" || !jiraProjectKey.trim() ||
                        typeof qaseProjectCode !== "string" || !qaseProjectCode.trim() ||
                        typeof newRun !== "boolean") return { content: blocked("INVALID_INPUTS") }
                    const { baseUrl, auth } = confluenceEnv()

                    const response = await fetch(
                        `${baseUrl}/wiki/api/v2/pages/${encodeURIComponent(pageId)}?body-format=storage`,
                        {
                            method: "GET",
                            redirect: "error",
                            headers: {
                                Authorization: `Basic ${auth}`,
                                Accept: "application/json"
                            },
                            signal: context.signal
                        }
                    ).catch(() => null)
                    if (!response) return { content: blocked("NETWORK_ERROR") }
                    const content = await checkedPage(response, pageId).catch(() => blocked("CHECK_IO_FAILED"))
                    const result = JSON.parse(content)
                    if (!newRun || result.status === "BLOCKED") return { content }
                    try {
                        result.run_id = reserveRun(pageId)
                        return { content: JSON.stringify(result) }
                    } catch (error) {
                        const collision = (error as { code?: string }).code === "EEXIST"
                        return { content: blocked(collision ? "RUN_ID_COLLISION" : "RUN_DIR_FAILED") }
                    }
                }
            })
        })
    }
})