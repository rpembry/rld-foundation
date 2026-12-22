# Shared script runner

Write a job as one Python file with a `main(job)` function. The runner handles launch, locking, deadlines, metadata, state, and handoff to the guest notification command. The same script runs inside a disposable container or directly under guest Python.

## First run

The VM installer places this directory at `/opt/rld/lib` and runs `install.sh` as guest root. All other commands here run as the ordinary guest user. The image belongs to that user's container store.

```sh
rld-script build
rld-script run demo
rld-script run demo --local
rld-script history demo
rld-script run capacity --dry-run --config /opt/rld/lib/examples/capacity.json -- --free-gib 3
```

The two demo runs share a counter. The second should increment the first by one, even across backends. The capacity preview evaluates a synthetic reading and reports one proposed notice and zero accepted deliveries. There is no timer, background job, or automatic delivery during installation.

## A new script

Save the following as `count.py` and run `rld-script run ./count.py -- one two`. Each job gets one state record and a lock. By default the file stem is the job ID, so use `--name` to distinguish two files named alike or retain state across a rename. Keep IDs opaque and stable.

```python
from rld import Job

def main(job: Job):
    total = job.state.get("items", 0) + len(job.argv)
    job.log("counted", items=len(job.argv))
    job.state["items"] = total
    return {"total": total}
```

- `job.argv` contains the strings after `--`. The optional `--config PATH` supplies a JSON object as `job.config`. Keep credentials out of arguments and settings.
- `job.job_id`, `job.run_id`, and `job.started_at` identify the operation. `job.state` must remain a JSON object. Results must also be JSON serializable.
- `job.log("phase", files=3)` records fixed labels and numeric counters. Use stable labels without sensitive data. The CLI prints the job result, but run history omits arguments, configuration, raw output, message bodies, and result data. Scripts should avoid putting private data in returned values. Use `--diagnostics` only when stderr is safe to display.
- `--dry-run` sets `job.dry_run`, skips dispatch, and discards state changes. The job still executes. Local scripts must guard their own side effects.
- `job.notify("Title", "Message", key="stable-event-key")` requests a notification after the worker succeeds. The runner calls `rld-notify` in the VM outside the container. The broker handles quiet hours, duplicate suppression, and delivery. Omit the key for content-based matching. Use an event-specific key across retries when appropriate. For a trusted job, essential delivery needs both `essential=True, reason="..."` in the request and `--allow-essential` on that invocation. Grant this only to reviewed scripts and images. Neither job input nor script output can grant it.
- A nonzero exit or exception leaves state unchanged. The default worker deadline is 300 seconds. Use `--timeout SECONDS` to override it. The runner does not automatically repeat a failed operation.

## Runtime and extension

The default is a Dockerfile built by rootless Podman. Use `RLD_ENGINE=docker` for both build and run if the guest already has a working Docker service. The default image is `localhost/rld-scripts:1`. The build needs the Fedora x86-64 system Python 3.11+, `python3-libs`, `rpm`, `ldd`, and `tzdata`. Build as the same user that runs the jobs. Rootless Podman needs a valid user namespace and subordinate IDs.

The builder assembles an offline layer using the installed Python RPM file list, its dynamic dependencies, time zones, and `rld.py`. It builds in an empty directory and prints the layer SHA-256. Identical packaged runtime files and library code give the same normalized layer. Rebuild after OS or library updates. An engine's image manifest may differ. For exact long-term replay, retain the matching Fedora image, script source, and configuration separately.

The default worker has a read-only root filesystem and temporary scratch space. Its only application input is the per-run request on stdin. No guest home, container socket, provider credentials, or network connection is passed through. It sends back JSON on stdout. Run only trusted code. In particular, `--local` executes with the guest user's filesystem, network, and environment access.

For reusable private helpers, build a derived image from a dedicated directory containing only its Dockerfile and the reviewed Python package. Use the output of `/usr/bin/python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))'` in the guest to adapt the Python version if it changes.

```dockerfile
FROM localhost/rld-scripts:1
COPY helpers/ /usr/lib64/python3.15/helpers/
```

```sh
podman build --network=none --pull=never -t localhost/rld-helpers:1 .
rld-script run ./count.py --image localhost/rld-helpers:1 -- one
```

An extended job can import `helpers`. Preserve the entrypoint and reply format. Install any equivalent local dependencies independently if you also need `--local`.

## Operations and recovery

The ledger is under `${XDG_STATE_HOME:-$HOME/.local/state}/rld/scripts/jobs.sqlite3` in the guest. `rld-script history [JOB] --limit 20` prints one JSON object per run, newest first. Each includes the script hash, ID, backend, UTC timestamps, status, phase, exit code, counters, notification counts, and the job's latest success and failure. Preview runs are flagged and never advance those success or failure markers. Accepted means the broker took the request. Device receipt is a separate outcome.

Exit 75 indicates an overlapping run was skipped. Exit 124 indicates a worker timeout. Engine or runner errors typically return 125. Exit 69 with phase `notification` means at least one handoff failed. Script state remains unchanged. Some notices may already be accepted, and script-specific side effects may have occurred. Reconcile the recorded counts and the broker's history before retrying. Interrupted jobs still marked running become unknown when the same job acquires the lock again.

Back up the guest ledger while jobs are idle or with the SQLite backup API. To recover, restore it privately with mode 0600 while idle, reinstall the matching source, and rebuild as the guest user. Rolling back the VM does not undo a message already accepted by the host. Removing the launcher or image leaves the ledger intact.

Run the isolated tests with `/usr/bin/python3 -IB /opt/rld/lib/tests/test_runner.py -v`. Tests fake the engine and broker. The first-run sequence above checks the actual engine and the shared state path.
