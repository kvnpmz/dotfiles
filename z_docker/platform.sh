#!/bin/sh
exec docker run -it \
    --name main-box-platform \
    --security-opt no-new-privileges \
    --cap-drop ALL --cap-add DAC_OVERRIDE --cap-add CHOWN --cap-add FOWNER \
    --pids-limit 4096 --memory=24g --memory-swap=28g --cpus=8 --shm-size=2g \
    --device /dev/dri \
    --dns 8.8.8.8 --dns 1.1.1.1 \
    -e XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" -e WAYLAND_DISPLAY="$WAYLAND_DISPLAY" \
    --mount type=bind,source="$XDG_RUNTIME_DIR",target="$XDG_RUNTIME_DIR" \
    --mount type=bind,source="/home/kevin/realkevbase-platform",target=/workspace \
    --mount type=bind,source="/home/kevin/z_ob/etsy/TemplatePrintable",target=/workspace/zz_tp \
    --mount type=bind,source="$HOME/.config/goose",target=/home/kevin/.config/goose \
    --mount type=bind,source="$HOME/z_docker/state/platform/goose-config",target=/root/.config/goose \
    --mount type=bind,source="$HOME/z_docker/state/platform/goose",target=/root/.local/share/goose \
    --mount type=bind,source="$HOME/z_docker/state/platform/opencode",target=/root/.local/share/opencode \
    --mount type=bind,source="$HOME/z_docker/state/platform/claude",target=/root/.claude \
    --mount type=bind,source="$HOME/z_docker/state/platform/codex",target=/root/.codex \
    void-dev:latest /bin/sh
