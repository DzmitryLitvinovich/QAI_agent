import { Plugin } from "@opencode/plugin"

export default Plugin.define({
    id: "qa-clock",
    async setup(ctx) {
        await ctx.tool.transform(editor => {
            editor.add({
                name: "qa_utc_now",
                description: "Current UTC time in ISO 8601 for workflow checkpoints.",
                input: { type: "object", properties: {}, additionalProperties: false },
                execute: async (_input, context) => {
                    if (context.agent !== "qa-orchestrator") throw new Error("PERMISSION_DENIED")
                    return { content: new Date().toISOString() }
                }
            })
        })
    }
})
