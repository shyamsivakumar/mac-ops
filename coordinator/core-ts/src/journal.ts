import { appendFile, mkdir, readdir, readFile, stat } from "node:fs/promises"
import path from "node:path"
import { Effect, Result, Schema } from "effect"
import {
  JOURNAL_SCHEMA_VERSION,
  JournalEventSchema,
  UnknownJournalRowSchema,
  type JournalEvent
} from "./events.generated"

export class JournalReadError extends Schema.TaggedError<JournalReadError>()("JournalReadError", {
  path: Schema.String,
  message: Schema.String
}) {}

export class JournalWriteError extends Schema.TaggedError<JournalWriteError>()("JournalWriteError", {
  path: Schema.String,
  message: Schema.String
}) {}

export class JournalValidationError extends Schema.TaggedError<JournalValidationError>()("JournalValidationError", {
  message: Schema.String
}) {}

export interface JournalReadResult {
  readonly events: ReadonlyArray<JournalEvent>
  readonly unknownKinds: Readonly<Record<string, number>>
  readonly unknownCount: number
  readonly malformedCount: number
}

const decodeJournalEvent = Schema.decodeUnknownResult(JournalEventSchema)
const decodeUnknownRow = Schema.decodeUnknownResult(UnknownJournalRowSchema)
const validateEventEffect = Schema.decodeUnknownEffect(JournalEventSchema)

const errorMessage = (cause: unknown): string =>
  cause instanceof Error ? cause.message : String(cause)

export function parseJournalLines(lines: Iterable<string>): JournalReadResult {
  const events: Array<JournalEvent> = []
  const unknownKinds: Record<string, number> = {}
  let unknownCount = 0
  let malformedCount = 0

  for (const rawLine of lines) {
    const line = rawLine.trim()
    if (line.length === 0) {
      continue
    }

    let parsed: unknown
    try {
      parsed = JSON.parse(line)
    } catch {
      malformedCount += 1
      continue
    }

    const knownResult = decodeJournalEvent(parsed)
    if (Result.isSuccess(knownResult)) {
      events.push(knownResult.success)
      continue
    }

    const unknownResult = decodeUnknownRow(parsed)
    if (Result.isSuccess(unknownResult)) {
      const kind = unknownResult.success.event
      unknownKinds[kind] = (unknownKinds[kind] ?? 0) + 1
      unknownCount += 1
      continue
    }

    malformedCount += 1
  }

  return {
    events,
    unknownKinds,
    unknownCount,
    malformedCount
  }
}

const resolveJournalFiles = Effect.fn("resolveJournalFiles")(function*(
  targetPath: string
): Effect.fn.Return<ReadonlyArray<string>, JournalReadError> {
  const resolved = path.resolve(targetPath)
  const info = yield* Effect.tryPromise({
    try: () => stat(resolved),
    catch: (cause) =>
      new JournalReadError({
        path: resolved,
        message: `Cannot stat journal path: ${errorMessage(cause)}`
      })
  })

  if (!info.isDirectory()) {
    return [resolved]
  }

  const entries = yield* Effect.tryPromise({
    try: () => readdir(resolved),
    catch: (cause) =>
      new JournalReadError({
        path: resolved,
        message: `Cannot read journal directory: ${errorMessage(cause)}`
      })
  })

  const jsonlFiles = entries
    .filter((name) => name.startsWith("events-") && name.endsWith(".jsonl"))
    .sort()
    .map((name) => path.join(resolved, name))

  if (jsonlFiles.length === 0) {
    return yield* new JournalReadError({
      path: resolved,
      message: `No events-*.jsonl files found in ${resolved}`
    })
  }

  return jsonlFiles
})

export const readJournal = Effect.fn("readJournal")(function*(
  targetPath: string
): Effect.fn.Return<JournalReadResult, JournalReadError> {
  const files = yield* resolveJournalFiles(targetPath)
  const events: Array<JournalEvent> = []
  const unknownKinds: Record<string, number> = {}
  let unknownCount = 0
  let malformedCount = 0

  for (const filePath of files) {
    const content = yield* Effect.tryPromise({
      try: () => readFile(filePath, "utf8"),
      catch: (cause) =>
        new JournalReadError({
          path: filePath,
          message: `Failed to read journal file: ${errorMessage(cause)}`
        })
    })

    const parsed = parseJournalLines(content.split(/\r?\n/))
    events.push(...parsed.events)
    unknownCount += parsed.unknownCount
    malformedCount += parsed.malformedCount
    for (const [kind, count] of Object.entries(parsed.unknownKinds)) {
      unknownKinds[kind] = (unknownKinds[kind] ?? 0) + count
    }
  }

  return {
    events,
    unknownKinds,
    unknownCount,
    malformedCount
  }
})

export const appendEvent = Effect.fn("appendEvent")(function*(
  filePath: string,
  event: JournalEvent
): Effect.fn.Return<JournalEvent, JournalValidationError | JournalWriteError> {
  const validated = yield* validateEventEffect(event).pipe(
    Effect.mapError(
      (err) =>
        new JournalValidationError({
          message: `Invalid journal event: ${err.message}`
        })
    )
  )

  const normalized: JournalEvent = {
    v: validated.v ?? JOURNAL_SCHEMA_VERSION,
    ...validated
  }
  const line = `${JSON.stringify(normalized)}\n`
  const resolved = path.resolve(filePath)

  yield* Effect.tryPromise({
    try: async () => {
      await mkdir(path.dirname(resolved), { recursive: true })
      await appendFile(resolved, line, "utf8")
    },
    catch: (cause) =>
      new JournalWriteError({
        path: resolved,
        message: `Failed to append journal event: ${errorMessage(cause)}`
      })
  })

  return normalized
})
