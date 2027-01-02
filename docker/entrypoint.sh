#!/bin/bash
set -uo pipefail

REPO_URL="${GITEM_REPO_URL}"
BRANCH="${GITEM_BRANCH:-master}"
POLL_INTERVAL="${POLL_INTERVAL_SECONDS:-600}"
BOT_SCRIPT="${BOT_SCRIPT:-commande_ai.py}"
APP_DIR="/app"

BOT_PID=""

log() {
    echo "[WATCHER] $(date -u '+%Y-%m-%dT%H:%M:%SZ') $*"
}

start_bot() {
    cd "$APP_DIR" || exit 1
    python3 "$BOT_SCRIPT" &
    BOT_PID=$!
    echo "${BOT_PID}" > /tmp/bot.pid
    log "Bot started (PID: ${BOT_PID})"
}

stop_bot() {
    if [ -n "${BOT_PID}" ] && kill -0 "${BOT_PID}" 2>/dev/null; then
        log "Stopping bot (PID: ${BOT_PID})"
        kill "${BOT_PID}"
        # Wait up to 10 s for graceful shutdown, then force-kill
        local timeout=10
        while [ "${timeout}" -gt 0 ] && kill -0 "${BOT_PID}" 2>/dev/null; do
            sleep 1
            timeout=$((timeout - 1))
        done
        if kill -0 "${BOT_PID}" 2>/dev/null; then
            log "Bot did not stop gracefully, force-killing (PID: ${BOT_PID})"
            kill -9 "${BOT_PID}" 2>/dev/null || true
        fi
        wait "${BOT_PID}" 2>/dev/null || true
        BOT_PID=""
    fi
    rm -f /tmp/bot.pid
}

req_hash() {
    md5sum "${APP_DIR}/requirements.txt" 2>/dev/null | cut -d' ' -f1 || echo "none"
}

shutdown() {
    log "Received shutdown signal, stopping..."
    stop_bot
    exit 0
}

trap shutdown SIGTERM SIGINT

cd "$APP_DIR" || exit 1

# Fetch latest code on startup (best-effort: fall back to build-time snapshot)
log "Fetching latest code from ${REPO_URL} (branch: ${BRANCH})"
if git fetch origin "${BRANCH}" 2>/dev/null; then
    git reset --hard "origin/${BRANCH}"
    log "Repository up to date"
else
    log "Warning: Could not fetch updates at startup, using build-time snapshot"
fi

CURRENT_SHA=$(git rev-parse HEAD)
log "Starting - SHA: ${CURRENT_SHA}"

LAST_REQ_HASH=$(cat /app/.requirements.hash 2>/dev/null || echo "none")
CURRENT_REQ_HASH=$(req_hash)

if [ "${LAST_REQ_HASH}" != "${CURRENT_REQ_HASH}" ]; then
    log "requirements.txt changed or cache missing, installing dependencies..."
    pip install --no-cache-dir -q -r requirements.txt
    echo "${CURRENT_REQ_HASH}" > /app/.requirements.hash
    LAST_REQ_HASH="${CURRENT_REQ_HASH}"
else
    log "requirements.txt unchanged, skipping dependency install"
fi

start_bot

while true; do
    sleep "${POLL_INTERVAL}" || true

    # Restart bot if it crashed between polls
    if [ -n "${BOT_PID}" ] && ! kill -0 "${BOT_PID}" 2>/dev/null; then
        log "Bot process (PID: ${BOT_PID}) died unexpectedly, restarting..."
        start_bot
        continue
    fi

    # Check for upstream changes
    if ! git fetch origin "${BRANCH}" 2>/dev/null; then
        log "Failed to fetch updates, will retry in ${POLL_INTERVAL}s"
        continue
    fi

    REMOTE_SHA=$(git rev-parse "origin/${BRANCH}")

    if [ "${CURRENT_SHA}" != "${REMOTE_SHA}" ]; then
        log "Update detected: ${CURRENT_SHA} -> ${REMOTE_SHA}"
        stop_bot
        git reset --hard "origin/${BRANCH}"
        CURRENT_SHA="${REMOTE_SHA}"
        NEW_REQ_HASH=$(req_hash)
        if [ "${LAST_REQ_HASH}" != "${NEW_REQ_HASH}" ]; then
            log "requirements.txt changed, reinstalling dependencies..."
            pip install --no-cache-dir -q -r requirements.txt
            echo "${NEW_REQ_HASH}" > /app/.requirements.hash
            LAST_REQ_HASH="${NEW_REQ_HASH}"
        fi
        log "Updated to SHA: ${CURRENT_SHA}"
        start_bot
    else
        log "No update (SHA: ${CURRENT_SHA})"
    fi
done
