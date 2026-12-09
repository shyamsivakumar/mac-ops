import { Duration, Effect, Exit, Option, Schedule, Schema } from "effect"

export class ActivityTimeoutError extends Schema.TaggedError<ActivityTimeoutError>()(
  "ActivityTimeoutError",
  {
    activityId: Schema.String,
    timeoutMs: Schema.Number,
    message: Schema.String
  }
) {}

export class ActivityFailedError extends Schema.TaggedError<ActivityFailedError>()(
  "ActivityFailedError",
  {
    activityId: Schema.String,
    attempts: Schema.Int,
    message: Schema.String,
    cause: Schema.optional(Schema.Unknown)
  }
) {}

export type ActivityError = ActivityTimeoutError | ActivityFailedError

export interface Activity<TInput = unknown> {
  readonly id: string
  readonly kind: string
  readonly payload: TInput
}

export interface ActivityAdapter<TInput = unknown, TOutput = unknown> {
  readonly execute: (
    activity: Activity<TInput>,
    signal: AbortSignal
  ) => Promise<TOutput> | Effect.Effect<TOutput, unknown>
  readonly onCancel?: (activity: Activity<TInput>) => void | Promise<void>
}

export interface RunActivitiesOptions {
  readonly concurrency?: number
  readonly timeoutMs?: number
  readonly retries?: number
  readonly retryDelayMs?: number
}

const DEFAULT_CONCURRENCY = 8
const DEFAULT_TIMEOUT_MS = 30_000
const DEFAULT_RETRIES = 2
const DEFAULT_RETRY_DELAY_MS = 25

const formatCause = (cause: unknown): string =>
  cause instanceof Error ? cause.message : String(cause)

export const runActivity = <TInput, TOutput>(
  activity: Activity<TInput>,
  adapter: ActivityAdapter<TInput, TOutput>,
  options?: Omit<RunActivitiesOptions, "concurrency">
): Effect.Effect<TOutput, ActivityError> => {
  const timeoutMs = Math.max(1, options?.timeoutMs ?? DEFAULT_TIMEOUT_MS)
  const retries = Math.max(0, options?.retries ?? DEFAULT_RETRIES)
  const retryDelayMs = Math.max(1, options?.retryDelayMs ?? DEFAULT_RETRY_DELAY_MS)
  let attempts = 0

  const attemptEffect: Effect.Effect<TOutput, ActivityFailedError> = Effect.acquireUseRelease(
    Effect.sync(() => new AbortController()),
    (controller) =>
      Effect.suspend(() => {
        attempts += 1
        const result = adapter.execute(activity, controller.signal)
        const eff = Effect.isEffect(result)
          ? result
          : Effect.tryPromise({
              try: () => result,
              catch: (cause) => cause
            })

        return eff.pipe(
          Effect.mapError(
            (cause) =>
              new ActivityFailedError({
                activityId: activity.id,
                attempts,
                message: formatCause(cause),
                cause
              })
          )
        )
      }),
    (controller, exit) =>
      Effect.gen(function*() {
        if (!Exit.isSuccess(exit)) {
          controller.abort()
        }
        if (Exit.hasInterrupts(exit) && adapter.onCancel) {
          yield* Effect.tryPromise({
            try: () => Promise.resolve(adapter.onCancel!(activity)),
            catch: () => undefined
          }).pipe(Effect.ignore)
        }
      })
  )

  const retried =
    retries > 0
      ? attemptEffect.pipe(
          Effect.retry(
            Schedule.exponential(Duration.millis(retryDelayMs)).pipe(
              Schedule.upTo({ times: retries })
            )
          )
        )
      : attemptEffect

  return retried.pipe(
    Effect.timeoutOption(Duration.millis(timeoutMs)),
    Effect.flatMap((maybeValue) =>
      Option.isSome(maybeValue)
        ? Effect.succeed(maybeValue.value)
        : Effect.fail(
            new ActivityTimeoutError({
              activityId: activity.id,
              timeoutMs,
              message: `Activity ${activity.id} timed out after ${timeoutMs}ms`
            })
          )
    )
  )
}

export const runActivities = <TInput, TOutput>(
  activities: Iterable<Activity<TInput>>,
  adapter: ActivityAdapter<TInput, TOutput>,
  options?: RunActivitiesOptions
): Effect.Effect<Array<TOutput>, ActivityError> => {
  const concurrency = Math.max(1, options?.concurrency ?? DEFAULT_CONCURRENCY)
  return Effect.forEach(
    activities,
    (activity) => runActivity(activity, adapter, options),
    { concurrency }
  )
}
