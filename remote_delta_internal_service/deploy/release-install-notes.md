# Release Deployment Notes

Production is systemd-first. Docker files remain only as a legacy/local option and must not be used for the current host deployment unless explicitly requested.

The current production API starts from the Git worktree until the systemd unit is replaced by an operator with sudo access.

## Create a Release

```bash
cd /mnt/data/services/delta_internal_service
bash deploy/create-release.sh
```

This creates:

- `/mnt/data/services/delta_internal_service/deploy/releases/<version>`
- `/mnt/data/services/delta_internal_service/deploy/current -> releases/<version>`

## Switch API systemd to the Release Symlink

```bash
sudo cp /mnt/data/services/delta_internal_service/deploy/systemd/repair-mvp-api.release.service /etc/systemd/system/repair-mvp-api.service
sudo systemctl daemon-reload
sudo systemctl restart repair-mvp-api
sudo systemctl status repair-mvp-api --no-pager -l
curl -fsS http://127.0.0.1:18080/health
```

## Normal Release After systemd Is Switched

```bash
cd /mnt/data/services/delta_internal_service
bash deploy/start-systemd.sh
```

## Roll Back

```bash
cd /mnt/data/services/delta_internal_service
ln -sfn /mnt/data/services/delta_internal_service/deploy/releases/<previous-version> deploy/current
sudo systemctl restart repair-mvp-api
```

## Legacy Docker

The old Docker deployment path is guarded to avoid accidental production use:

```bash
REPAIR_DEPLOY_MODE=docker bash deploy/start.sh
```
