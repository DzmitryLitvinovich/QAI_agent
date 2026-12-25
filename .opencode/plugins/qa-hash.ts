import { createHash } from "node:crypto"
import { Plugin } from "@opencode/plugin"

// Sort object keys recursively. Preserve array order and JSON scalar types.
function canonical(value: unknown): string {
    if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]"
    if (value !== null && typeof value === "object") {
        const obj = value as Record<string, unknown>
        return "{" + Object.keys(obj).sort().map(key =>
            JSON.stringify(key) + ":" + canonical(obj[key])).join(",") + "}"
    }
    return JSON.stringify(value)
}

export default Plugin.define({
    id: "qa-hash",
    async setup(ctx) {
        await ctx.tool.transform(editor => {
            editor.add({
                name: "qa_payload_hash",
                description: "SHA-256 of a JSON payload with sorted object keys. No file or network access.",
                input: {
                    type: "object",
                    properties: { payload: { type: "object", additionalProperties: true } },
                    required: ["payload"], additionalProperties: false
                },
                execute: async (input, context) => {
                    if (context.agent !== "qa-orchestrator") throw new Error("PERMISSION_DENIED")
                    const { payload } = input as { payload: Record<string, unknown> }
                    return { content: createHash("sha256").update(canonical(payload)).digest("hex") }
                }
            })
        })
    }
})
