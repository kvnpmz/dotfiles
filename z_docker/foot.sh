#!/bin/sh
exec docker run -it \
    --name main-box-foot \
    --security-opt no-new-privileges \
    --cap-drop ALL --cap-add DAC_OVERRIDE --cap-add CHOWN --cap-add FOWNER \
    --pids-limit 4096 --memory=24g --memory-swap=28g --cpus=8 --shm-size=2g \
    --device /dev/dri \
    --dns 8.8.8.8 --dns 1.1.1.1 \
    -e XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" -e WAYLAND_DISPLAY="$WAYLAND_DISPLAY" \
    --mount type=bind,source="$XDG_RUNTIME_DIR",target="$XDG_RUNTIME_DIR" \
    --mount type=bind,source="$HOME/src/zigfoot",target=/workspace \
    --mount type=bind,source="$HOME/Applications",target=/home/kevin/Applications \
    --mount type=bind,source="$HOME/.config/goose",target=/home/kevin/.config/goose \
    --mount type=bind,source="$HOME/z_docker/state/foot/goose-config",target=/root/.config/goose \
    --mount type=bind,source="$HOME/z_docker/state/foot/goose",target=/root/.local/share/goose \
    --mount type=bind,source="$HOME/z_docker/state/foot/opencode",target=/root/.local/share/opencode \
    --mount type=bind,source="$HOME/z_docker/state/foot/claude",target=/root/.claude \
    --mount type=bind,source="$HOME/z_docker/state/foot/codex",target=/root/.codex \
    void-dev:latest /bin/sh
