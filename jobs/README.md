# GPU jobs

`gpu-jobd` runs local-model test jobs on the gaming PC. The Pocket extension exposes `gpu_job` with `submit`, `status`, `cancel`, and `list`. After `submit`, end the turn; the job system performs unload, execution, cleanup, and wake-up.

## API

The service listens on `192.168.0.3:8996`. It accepts only `192.168.0.21` and `127.0.0.1`, with header `X-GPU-Job: 1`.

- `POST /jobs`: submit `{session_key, pocket_session, title, python, script, args, cwd, timeout_s, stall_timeout_s, results}`; returns `{id}`.
- `GET /jobs/<id>`: returns state, rc, times, reason, result paths, notes, and the last 60 log lines.
- `POST /jobs/<id>/cancel`: request cancellation.
- `GET /jobs?session=<key>`: list jobs for one session.
- `GET /health`: authenticated health check.

## Rules

- `python` must be in the allowlist in `/etc/gpu-jobd.json`.
- `script` and `cwd` must be under `H:\llm\` or `H:\Basalt\`.
- `args` is a list of strings, not a shell command. `%`, `!`, and double quotes are rejected to prevent cmd.exe expansion.
- `timeout_s` defaults to 1800 seconds and has a maximum of 10800 seconds.
- **Stalls:** a running job with no new log line, GPU use under 5%, no VRAM change and no CPU time in its process tree is marked `stalled_s` after 120 s and ended after `stall_timeout_s` (default 600, 60..10800, 0 = never). Repeating one line does not count as output.
- Cleanup also unloads a live engine the job left loaded (cancel, crash), and says so in `notes`.
- Up to three failed polls of the PC in a row are tolerated and noted in `notes`; the fourth fails the job.
- The live engines load only on request: a script that uses one must `POST /v1/load` first. Waiting for `loaded=true` alone never ends.
- One job runs at a time; at most three jobs are queued per session and eight total.
- Results are written under `H:\llm\gpu-jobs\<id>\`; the job receives `GPU_JOB_DIR`.

## See jobs in Pocket

- `gpu-job/` is the browser half of `gpu-job.ts`: a status item under the message box, a chip on the owning session, and the "GPU jobs" panel (state, times, live log, Cancel).
- `gpu-jobs-view.ts` gives PiP one read-only tool, `gpu_jobs`. Turn it on in Menu -> Extensions.
- Install: copy `gpu-job.ts`, `gpu-job.test.ts`, `gpu-jobs-view.ts` and `gpu-job/` to `/root/.pi-pocket/extensions/` on LXC 116. Pocket reloads them itself.

## Install

From the dashboard repository, with Ryan's approval for a live install:

```sh
python3 jobs/install.py
```

The installer backs up existing files under `/var/lib/gpu-jobd/backups/`, installs `/usr/local/bin/gpu-jobd` and `gpu-jobd.service`, enables the service, and restarts it. Use `--no-start` to install without starting it. Check `systemctl is-active gpu-jobd.service` and `curl -sS -H 'X-GPU-Job: 1' http://192.168.0.3:8996/health`.

## Read a failed job

Inspect `GET /jobs/<id>` for `state`, `rc`, `reason`, `duration_s`, `result_paths`, `notes`, and `log_tail`. The full log and return code are at `H:\llm\gpu-jobs\<id>\job.log` and `job.rc` on the PC. A nonzero rc means the job process failed; a timeout, game start, cleanup error, or integrity change has its own reason. Do not unload or restart the loaded engine yourself.
