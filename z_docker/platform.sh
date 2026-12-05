#!/bin/sh
exec docker run -it \
    --name main-box-platform \
    --user 1000:1000 --group-add 13 \ 
    --security-opt no-new-privileges \
    --cap-drop ALL --cap-add DAC_OVERRIDE --cap-add CHOWN --cap-add FOWNER \
    --pids-limit 1024 --memory=16g --memory-swap=16g --cpus=8 --shm-size=2g \
    --device /dev/dri \
    --dns 8.8.8.8 --dns 1.1.1.1 \
    -e XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" -e WAYLAND_DISPLAY="$WAYLAND_DISPLAY" \
    --mount type=bind,source="$XDG_RUNTIME_DIR",target="$XDG_RUNTIME_DIR" \
    --mount type=bind,source="/home/kevin/realkevbase-platform",target=/workspace \
    --mount type=bind,source="/home/kevin/z_ob/etsy/TemplatePrintable",target=/workspace/zz_tp \ 
    --mount type=bind,source="$HOME/.config/goose",target=/home/kevin/.config/goose \
    void-dev:latest /bin/sh
