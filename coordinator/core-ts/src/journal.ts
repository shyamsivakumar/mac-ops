import { appendFile, mkdir, readdir, readFile, stat } from "node:fs/promises"
import path from "node:path"
import { Effect, Result, Schema } from "effect"
import { JOURNAL_SCHEMA_VERSION, JournalEventSchema, UnknownJournalRowSchema, type JournalEvent } from "./events.generated"

export class JournalReadError extends Schema.TaggedError<JournalReadError>()("JournalReadError", { path: Schema.String, message: Schema.String }) {}
export class JournalWriteError extends Schema.TaggedError<JournalWriteError>()("JournalWriteError", { path: Schema.String, message: Schema.String }) {}
export class JournalValidationError extends Schema.TaggedError<JournalValidationError>()("JournalValidationError", { message: Schema.String }) {}
export interface JournalReadResult {
  readonly events: ReadonlyArray<JournalEvent>; readonly unknownKinds: Readonly<Record<string, number>>
  readonly unknownCount: number; readonly malformedCount: number
}

const decodeKnown = Schema.decodeUnknownResult(JournalEventSchema)
const decodeUnknown = Schema.decodeUnknownResult(UnknownJournalRowSchema)
const validateEventEffect = Schema.decodeUnknownEffect(JournalEventSchema)
const errMsg = (cause: unknown): string => (cause instanceof Error ? cause.message : String(cause))

export function parseJournalLines(lines: Iterable<string>): JournalReadResult {
  const events: Array<JournalEvent> = [], unknownKinds: Record<string, number> = {}
  let unknownCount = 0, malformedCount = 0
  for (const raw of lines) {
    const line = raw.trim(); if (!line) continue
    let parsed: unknown
    try { parsed = JSON.parse(line) } catch { malformedCount += 1; continue }
    const known = decodeKnown(parsed)
    if (Result.isSuccess(known)) { events.push(known.success); continue }
    const unk = decodeUnknown(parsed)
    if (Result.isSuccess(unk)) { const k = unk.success.event; unknownKinds[k] = (unknownKinds[k] ?? 0) + 1; unknownCount += 1; continue }
    malformedCount += 1
  }
  return { events, unknownKinds, unknownCount, malformedCount }
}

const resolveFiles = Effect.fn("resolveJournalFiles")(function*(targetPath: string): Effect.fn.Return<ReadonlyArray<string>, JournalReadError> {
  const resolved = path.resolve(targetPath)
  const info = yield* Effect.tryPromise({
    try: () => stat(resolved),
    catch: (c) => new JournalReadError({ path: resolved, message: `Cannot stat journal path: ${errMsg(c)}` })
  })
  if (!info.isDirectory()) return [resolved]
  const entries = yield* Effect.tryPromise({
    try: () => readdir(resolved),
    catch: (c) => new JournalReadError({ path: resolved, message: `Cannot read journal directory: ${errMsg(c)}` })
  })
  const files = entries.filter((n) => n.startsWith("events-") && n.endsWith(".jsonl")).sort().map((n) => path.join(resolved, n))
  if (files.length === 0) return yield* new JournalReadError({ path: resolved, message: `No events-*.jsonl files found in ${resolved}` })
  return files
})

export const readJournal = Effect.fn("readJournal")(function*(targetPath: string): Effect.fn.Return<JournalReadResult, JournalReadError> {
  const files = yield* resolveFiles(targetPath)
  const events: Array<JournalEvent> = [], unknownKinds: Record<string, number> = {}
  let unknownCount = 0, malformedCount = 0
  for (const filePath of files) {
    const content = yield* Effect.tryPromise({
      try: () => readFile(filePath, "utf8"),
      catch: (c) => new JournalReadError({ path: filePath, message: `Failed to read journal file: ${errMsg(c)}` })
    })
    const parsed = parseJournalLines(content.split(/\r?\n/))
    events.push(...parsed.events); unknownCount += parsed.unknownCount; malformedCount += parsed.malformedCount
    for (const [k, v] of Object.entries(parsed.unknownKinds)) unknownKinds[k] = (unknownKinds[k] ?? 0) + v
  }
  return { events, unknownKinds, unknownCount, malformedCount }
})

export const appendEvent = Effect.fn("appendEvent")(function*(filePath: string, event: JournalEvent): Effect.fn.Return<JournalEvent, JournalValidationError | JournalWriteError> {
  const validated = yield* validateEventEffect(event).pipe(
    Effect.mapError((err) => new JournalValidationError({ message: `Invalid journal event: ${err.message}` }))
  )
  const normalized: JournalEvent = { v: validated.v ?? JOURNAL_SCHEMA_VERSION, ...validated }
  const resolved = path.resolve(filePath)
  yield* Effect.tryPromise({
    try: async () => { await mkdir(path.dirname(resolved), { recursive: true }); await appendFile(resolved, `${JSON.stringify(normalized)}\n`, "utf8") },
    catch: (c) => new JournalWriteError({ path: resolved, message: `Failed to append journal event: ${errMsg(c)}` })
  })
  return normalized
})
