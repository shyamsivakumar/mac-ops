import { appendFile, mkdir, readFile, stat } from "node:fs/promises"
import path from "node:path"
import { Effect, Result, Schema } from "effect"
import { JOURNAL_SCHEMA_VERSION, JournalEventSchema, UnknownJournalRowSchema, type JournalEvent } from "./events.generated"
import { errMsg, isRecord, KNOWN_EVENTS, listJournalFiles, pushAll } from "./util"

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

export function parseJournalLines(lines: Iterable<string>): JournalReadResult {
  const events: Array<JournalEvent> = [], unknownKinds: Record<string, number> = {}
  let unknownCount = 0, malformedCount = 0
  for (const raw of lines) {
    const line = raw.trim(); if (!line) continue
    let parsed: unknown
    try { parsed = JSON.parse(line) } catch { malformedCount += 1; continue }
    if (isRecord(parsed) && typeof parsed.event === "string" && KNOWN_EVENTS.has(parsed.event)) {
      const known = decodeKnown(parsed)
      if (Result.isSuccess(known)) { events.push(known.success); continue }
    }
    const unk = decodeUnknown(parsed)
    if (Result.isSuccess(unk)) { const k = unk.success.event; unknownKinds[k] = (unknownKinds[k] ?? 0) + 1; unknownCount += 1; continue }
    malformedCount += 1
  }
  return { events, unknownKinds, unknownCount, malformedCount }
}

const resolveFiles = Effect.fn("resolveJournalFiles")(function*(targetPath: string): Effect.fn.Return<ReadonlyArray<string>, JournalReadError> {
  const resolved = path.resolve(targetPath)
  const info = yield* Effect.tryPromise({ try: () => stat(resolved), catch: (c) => new JournalReadError({ path: resolved, message: `Cannot stat journal path: ${errMsg(c)}` }) })
  if (!info.isDirectory()) return [resolved]
  const files = yield* Effect.tryPromise({ try: () => listJournalFiles(resolved), catch: (c) => new JournalReadError({ path: resolved, message: `Cannot read journal directory: ${errMsg(c)}` }) })
  if (files.length === 0) return yield* new JournalReadError({ path: resolved, message: `No events-*.jsonl files found in ${resolved}` })
  return files
})

export const readJournal = Effect.fn("readJournal")(function*(targetPath: string): Effect.fn.Return<JournalReadResult, JournalReadError> {
  const files = yield* resolveFiles(targetPath)
  const chunks = yield* Effect.tryPromise({
    try: () => Promise.all(files.map(async (fp) => ({ fp, content: await readFile(fp, "utf8") }))),
    catch: (c) => new JournalReadError({ path: targetPath, message: `Failed to read journal file: ${errMsg(c)}` })
  })
  const events: Array<JournalEvent> = [], unknownKinds: Record<string, number> = {}
  let unknownCount = 0, malformedCount = 0
  for (const { content } of chunks) {
    const parsed = parseJournalLines(content.split(/\r?\n/))
    pushAll(events, parsed.events)
    unknownCount += parsed.unknownCount; malformedCount += parsed.malformedCount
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
