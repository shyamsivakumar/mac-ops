import os, subprocess, sys

if __package__:
    from . import core_policy, models
else:
    if (d := os.path.dirname(os.path.abspath(__file__))) not in sys.path:
        sys.path.insert(0, d)
    import core_policy, models

SEVERITY_BAR, KEEP_AT, MISSING, ASK = core_policy.SEVERITY_BAR, core_policy.KEEP_AT, core_policy.MISSING, core_policy.SCORE_ASK
BLOCKING_WORD, FENCE, FOOTER = core_policy.BLOCKING_WORD, core_policy.FENCE, core_policy.FOOTER
blocking, findings_of, without = core_policy.score_blocking, core_policy.findings_of, core_policy.without
_CALL_ERRORS = (OSError, subprocess.SubprocessError, ValueError)

def scores_for(findings, call):
    return core_policy.scores_for(findings, call, bar=SEVERITY_BAR, ask=ASK, call_errors=_CALL_ERRORS)

def score_findings(report, call):
    return core_policy.score_findings(report, call, keep_at=KEEP_AT, bar=SEVERITY_BAR, ask=ASK, call_errors=_CALL_ERRORS, scorer=scores_for)


def pi_call(prompt):
    identities = models.pi_identities()
    blocked = models.blocked_identities()
    spec = next(
        (s for s in models.pi_routes("quick") if identities.get(s) not in blocked), None
    )
    if spec is None:
        return ""
    provider, model = spec.split("/", 1)
    done = subprocess.run(
        [
            "pi",
            "--provider",
            provider,
            "--model",
            model,
            "--no-session",
            "--no-tools",
            "-p",
            prompt,
        ],
        check=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return done.stdout if done.returncode == 0 else ""
