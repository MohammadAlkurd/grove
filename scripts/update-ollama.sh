#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "$0")/../.runtime"
archive=ollama-linux-amd64.tar.zst
sha=6145ff43ff5238ad5ff4ddec271f45ab87e6f068dd6be8c288b95417e78c4bc2
if [[ -e "$archive.aria2" ]]; then
    echo "Waiting for the Ollama 0.40.22 download..."
    while [[ -e "$archive.aria2" ]]; do
        if ! pgrep -u "$UID" -f 'aria2c .*ollama-linux-amd64.tar.zst' >/dev/null; then
            echo "Download interrupted. No changes made." >&2
            exit 1
        fi
        sleep 3
    done
fi
printf '%s  %s\n' "$sha" "$archive" | sha256sum --check -
if [[ $(curl -fsS --max-time 3 http://127.0.0.1:11434/api/version || true) == *'"0.40.22"'* ]]; then
    echo "Ollama 0.40.22 is already running."
    exit 0
fi

# Stage alongside the installation so switching the binary and libraries uses renames.
stage=$(sudo mktemp -d /usr/local/ollama-update.XXXXXXXX)
echo "Backup directory: $stage"
sudo tar --zstd --no-same-owner -xf "$archive" -C "$stage"
sudo test -x "$stage/bin/ollama"
sudo test -d "$stage/lib/ollama"
sudo test -f /usr/local/bin/ollama
sudo test -d /usr/local/lib/ollama
rollback() {
    trap - EXIT
    echo "Update failed. Restoring the previous installation." >&2
    sudo systemctl stop ollama
    for part in bin lib; do
        if sudo test -e "$stage/old-$part"; then
            if sudo test -e "/usr/local/$part/ollama"; then
                sudo mv "/usr/local/$part/ollama" "$stage/failed-$part"
            fi
            sudo mv "$stage/old-$part" "/usr/local/$part/ollama"
        fi
    done
    sudo systemctl start ollama
}
sudo systemctl stop ollama
trap rollback EXIT
for part in bin lib; do
    sudo mv "/usr/local/$part/ollama" "$stage/old-$part"
    sudo mv "$stage/$part/ollama" "/usr/local/$part/ollama"
done
sudo systemctl start ollama
for attempt in {1..20}; do
    if [[ $(curl -fs --max-time 2 http://127.0.0.1:11434/api/version || true) == *'"0.40.22"'* ]]; then
        trap - EXIT
        echo "Ollama 0.40.22 is running."
        exit 0
    fi
    sleep 1
done
exit 1
