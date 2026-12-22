"""Common job API. Run via rld-script, locally or inside the script image."""

import contextlib
import json
import re
import sys
from types import ModuleType


class Job:
    """A per-run scope. State is committed by the runner after success."""

    def __init__(self, request):
        self.job_id = request["job_id"]
        self.run_id = request["run_id"]
        self.started_at = request["started_at"]
        self.argv = request["argv"]
        self.config = request["config"]
        self.state = request["state"]
        self.dry_run = request["dry_run"]
        self.events = []
        self.notices = []

    def log(self, phase, **counts):
        """Durable event labels and counters. No raw stdout or free-form payload."""
        for value in (phase, *counts):
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", value):
                raise ValueError("Use stable lower-case event names")
        if not all(isinstance(value, int) for value in counts.values()):
            raise TypeError("Counters must be integers")
        self.events.append({"phase": phase, "counts": counts})

    def notify(self, title, message, *, key="", essential=False, reason=""):
        """The runner handles delivery after successful completion."""
        if essential and not reason.strip():
            raise ValueError("An essential notification requires a reason")
        self.notices.append(dict(title=title, message=message, key=key,
                                 essential=essential, reason=reason))


def main():
    request = json.load(sys.stdin)
    module = ModuleType("rld_job")
    module.__file__ = request["job_id"] + ".py"
    sys.modules[module.__name__] = module
    job = Job(request)
    # Route print() to diagnostics so stdout contains one unambiguous reply.
    with contextlib.redirect_stdout(sys.stderr):
        exec(compile(request["script"], module.__file__, "exec"), vars(module))
        result = module.main(job)
    json.dump(dict(schema_version=1, run_id=request["run_id"], result=result,
                   state=job.state, events=job.events, notices=job.notices),
              sys.stdout, allow_nan=False)


if __name__ == "__main__":
    sys.modules["rld"] = sys.modules[__name__]
    main()
