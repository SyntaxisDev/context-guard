// context-guard for OpenCode: reports each model step and each permission question to hooks.py.
// Every failure leaves OpenCode as it was: the step goes on without added context, and the question is asked.
import { execFile } from "node:child_process"
import { fileURLToPath } from "node:url"

const beside = (relative) => fileURLToPath(new URL(relative, import.meta.url))
const COMMAND = {{command}}
const TIMEOUT_MS = {{timeout_ms}}
const SKILLS = {{skills}}
const ACCESS_ACTIONS = ["external_directory", "read", "edit", "shell"]

const run = (event, payload) =>
  new Promise((resolve) => {
    const options = { timeout: TIMEOUT_MS, killSignal: "SIGKILL" }
    const child = execFile(COMMAND[0], [...COMMAND.slice(1), event], options, (error, output) => {
      try {
        resolve(error ? {} : JSON.parse(output))
      } catch {
        resolve({})
      }
    })
    child.stdin.on("error", () => {})
    child.stdin.end(JSON.stringify(payload))
  })

const list = (result) => result.data ?? result
const created = (message) => Number(new Date(message.time.created))

const step = async (ctx, event) => {
  const { sessionID, first } = event
  const [session, context] = await Promise.all([ctx.session.get({ sessionID }), ctx.session.context({ sessionID })])
  const messages = list(context)
  const last = messages.findLast((message) => message.type === "assistant")
  const compaction = messages.findLast((message) => message.type === "compaction" && message.status === "completed")
  const models = last ? list(await ctx.model.list()) : []
  const model = models.find(({ id, providerID }) => id === last.model.id && providerID === last.model.providerID)
  const reply = await run("step", {
    sessionID,
    parentID: session.parentID,
    first,
    cwd: session.location?.directory,
    limit: model?.limit,
    last: last && {
      id: last.id,
      created: created(last),
      model: last.model.id,
      tokens: last.tokens,
      tools: last.content.filter((part) => part.type === "tool"),
    },
    compaction: compaction && { id: compaction.id, created: created(compaction) },
  })
  if (reply.text) event.messages.push({ text: reply.text })
}

// The resources of a shell question leave out some of the command, such as a variable assignment before it.
const shellCommand = async (ctx, { sessionID, source }) => {
  const message = list(await ctx.session.context({ sessionID })).findLast(({ id }) => id === source?.messageID)
  return message?.content?.find(({ id }) => id === source.id)?.state.input?.command
}

const permission = async (ctx, event) => {
  if (event.effect !== "ask" || !ACCESS_ACTIONS.includes(event.action)) return
  const command = event.action === "shell" ? await shellCommand(ctx, event) : undefined
  const reply = await run("permission", { action: event.action, resources: event.resources, command })
  if (reply.effect === "allow") event.effect = "allow"
}

// The directory of a skill's path is what OpenCode tells the model to run the skill's files from.
const located = (skill) => ({ ...skill, path: beside(`skills/${skill.id}/SKILL.md`) })

export default {
  id: "context-guard",
  setup: async (ctx) => {
    await ctx.session.hook("experimental.step", (event) => step(ctx, event).catch(() => {}))
    await ctx.permission.hook("evaluate", (event) => permission(ctx, event).catch(() => {}))
    if (SKILLS.length) await ctx.skill.transform((editor) => SKILLS.forEach((skill) => editor.add(located(skill))))
  },
}
