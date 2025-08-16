# Lantern
> Note: sometimes stacks don’t come up at boot even with restart policies. Lantern is a pragmatic band-aid we can remove later when they fix the issues related to that.

<p align="center">
    <img src="logo.png" alt="Lantern Logo" width="350" height="350">
</p>

Ensures Docker Compose services that *should* be running (based on restart policy) are up. It scans directories matching your glob patterns, looks for a `.auto_start` file, and starts missing services.

---

## Requirements
- Docker CLI with `docker compose` or `docker-compose` in PATH
- Python 3.12+
- User can access the Docker daemon

## Install

Download the repository

```bash
git clone https://git.scarlettbytes.nl/scarlett/lantern.git
cd lantern
```

### Manual

Creates the link to the run.py so your cli can call it easily.

Registers the systemctl service.

```bash
sudo ./install.sh "/[path]/[to]/[root]/[folder]/*" "/[2nd]/[path]/*"
```

Check if link is available 
```bash
./install.sh --status
```

Check if service is running
```bash
sudo systemctl status lantern
```

### Pip

`pip install .`

This installs two commands:
- lantern            -> the scanner/runner
- lantern-install    -> systemd oneshot installer

#### for development:
`pip install -e . `



## Uninstall

```bash
sudo ./install.sh --uninstall
sudo rm -rf /usr/local/bin/lantern
```

## Configuration

### `.auto_start` file
Place a `.auto_start` in each target directory. Each non-empty, non-comment line is an allowlist entry:
- Exact service names or fnmatch-style globs (e.g., `worker-*`)
- Empty file = allow all services that “should” run

Example:
```
web
api
worker-*
```

## Usage
You can also just call it on-demand to run a number of docker containers.

lantern [OPTIONS] PATTERN [PATTERN...]

### examples
`lantern -v /srv/* /opt/projects/*`
`lantern --dry-run /docker/*`

```
options:
  -h, --help           show this help message and exit
  --level LEVEL        Exact depth (levels below each matched base dir) to check for '.auto_start'. 0 = the base dir itself.
  --dry-run            Show what would be started without making changes.
  -j, --jobs JOBS      Parallelism for scanning/starting (default: number of CPUs).
  -v, --verbose        Increase verbosity (-v, -vv).
  --log-file LOG_FILE  Optional path to write a detailed log file.
```

## How decisions are made (short)
- Reads compose via `docker compose config --format json`
- A service *should run* if:
  - `restart: always | unless-stopped | on-failure`
  - or `deploy.restart_policy.condition: any | on-failure`
- A service is *running* if state resembles `running`, `up`, `healthy`, or `starting`
- Starts the difference with `docker compose up -d <svc...>`

## Exit codes
0 = ok
1 = errors occurred in one or more dirs
2 = compose not available

## Troubleshooting
- “compose not available” → install Docker CLI v2 or `docker-compose`
- “unable to read compose config” → run `docker compose config` in that dir; fix errors
- Nothing starts → check `.auto_start` allowlist and service restart policy