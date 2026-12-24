import sqlite3

DB = "/home/kevin/.local/share/goose/sessions/sessions.db"


def session_effort(session_id, timeout=0.25):
    if not session_id:
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True, timeout=timeout)
        try:
            row = con.execute(
                "select model_config_json from sessions where id=?", (session_id,)
            ).fetchone()
        finally:
            con.close()
    except Exception:
        return None
    if not row or not row[0]:
        return None
    import json as _json
    try:
        cfg = _json.loads(row[0])
    except Exception:
        return None
    rp = cfg.get("request_params") or {}
    return rp.get("thinking_effort") or rp.get("reasoning_effort")
