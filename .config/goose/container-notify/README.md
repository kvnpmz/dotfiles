Container-side files for native notifications in main-box-reel:
- gd -> container /usr/bin/gd (launcher; exports bridge DBUS_SESSION_BUS_ADDRESS and LD_LIBRARY_PATH)
- libnotify.so.4 -> container /root/libnotify-lib/libnotify.so.4 (from host Void libnotify.so.4.0.0)
Backups in dtx only. Normally kept in the void-dev:latest image via docker_snap -c main-box-reel.
