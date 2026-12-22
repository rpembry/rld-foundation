"""A repeatable smoke test. No external side effects."""

def main(job):
    job.log("started")
    previous = int(job.state.get("runs", 0))
    job.state["runs"] = previous + 1
    job.log("counted", previous=previous)
    return {"message": job.config.get("message", "Fedora script runner ready"),
            "counter": job.state["runs"], "dry_run": job.dry_run, "args": len(job.argv)}
