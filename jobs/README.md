# GPU jobs

`gpu-jobd` runs local-model test jobs on the gaming PC. The Pocket extension exposes `gpu_job` with `submit`, `status`, `cancel`, and `list`. After `submit`, end the turn; the job system performs unload, execution, cleanup, and wake-up.

## API

The service listens on `192.168.0.3:8996`. It accepts only `192.168.0.21` and `127.0.0.1`, with header `X-GPU-Job: 1`.

- `POST /jobs`: submit `{session_key, pocket_session, title, python, script, args, cwd, timeout_s, results}`; returns `{id}`.
- `GET /jobs/<id>`: returns state, rc, times, reason, result paths, notes, and the last 60 log lines.
- `POST /jobs/<id>/cancel`: request cancellation.
- `GET /jobs?session=<key>`: list jobs for one session.
- `GET /health`: authenticated health check.

## Rules

- `python` must be in the allowlist in `/etc/gpu-jobd.json`.
- `script` and `cwd` must be under `H:\llm\` or `H:\Basalt\`.
- `args` is a list of strings, not a shell command. `%`, `!`, and double quotes are rejected to prevent cmd.exe expansion.
- `timeout_s` defaults to 1800 seconds and has a maximum of 10800 seconds.
- One job runs at a time; at most three jobs are queued per session and eight total.
- Results are written under `H:\llm\gpu-jobs\<id>\`; the job receives `GPU_JOB_DIR`.

## Install

From the dashboard repository, with Ryan's approval for a live install:

```sh
python3 jobs/install.py
```

The installer backs up existing files under `/var/lib/gpu-jobd/backups/`, installs `/usr/local/bin/gpu-jobd` and `gpu-jobd.service`, enables the service, and restarts it. Use `--no-start` to install without starting it. Check `systemctl is-active gpu-jobd.service` and `curl -sS -H 'X-GPU-Job: 1' http://192.168.0.3:8996/health`.

## Read a failed job

Inspect `GET /jobs/<id>` for `state`, `rc`, `reason`, `duration_s`, `result_paths`, `notes`, and `log_tail`. The full log and return code are at `H:\llm\gpu-jobs\<id>\job.log` and `job.rc` on the PC. A nonzero rc means the job process failed; a timeout, game start, cleanup error, or integrity change has its own reason. Do not unload or restart the loaded engine yourself.
