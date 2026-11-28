# Vendored third-party code

## actual-http-api

| | |
|---|---|
| Upstream | https://github.com/jhonderson/actual-http-api (MIT) |
| Vendored commit | `4821217d9dd2f1eb9bcdd92f88e37aa9b7bad8e9` (2026-11-24, v26.11.0) |
| Audit | `../SECURITY-AUDIT.md` (2026-11-28) |
| Local changes | Added `Dockerfile.pinned` (pinned base image, no install scripts, non-root). Removed the upstream sample `.env`. No source changes. |

The image is **built from this directory**, never pulled from Docker Hub.

### Updating (deliberately, e.g. when Actual releases a new version)

```bash
NEW=<commit sha from upstream>
git clone https://github.com/jhonderson/actual-http-api /tmp/aha && git -C /tmp/aha checkout $NEW
diff -ru --exclude=.git --exclude=Dockerfile.pinned vendor/actual-http-api /tmp/aha | less   # read every change
grep -rnE "fetch\(|https?://|child_process|eval\(|new Function" /tmp/aha/src /tmp/aha/server.js   # no new outbound calls
(cd /tmp/aha && npm ci --omit=dev --ignore-scripts && npm audit --omit=dev)                     # 0 vulnerabilities
rsync -a --delete --exclude .git --exclude .env --exclude Dockerfile.pinned /tmp/aha/ vendor/actual-http-api/
# update the commit above, commit, then: docker compose build actual-api && docker compose up -d && ./scripts/verify.sh
```

Keep actual-http-api's major.minor version equal to Actual server's (`26.11.x` ↔ `26.11.x`): the bundled `@actual-app/api` must match the server.
