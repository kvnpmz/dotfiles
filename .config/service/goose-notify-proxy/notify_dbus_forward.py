#!/usr/bin/python3 -B
"""Forward D-Bus connections from the container bridge socket into kevin's session bus.

- Rewrites only the auth-phase EXTERNAL UID token to kevin's UID (container root -> host kevin).
- Disables UNIX_FD passing on both sides (plain stream pipe cannot carry SCM_RIGHTS).
- Rewrites Goose's hardcoded task-completion notification body ("Click here to bring
  Goose back into focus.") to an empty body and clears its actions, since focusing a
  container Wayland window from a bridged host notification does not work.
"""

import asyncio
import os
import struct
import sys

import struct

GOOSE_FOCUS_HINT = "Click here to bring Goose back into focus."
NOTIF_PATH = "/org/freedesktop/Notifications"
NOTIF_IFACE = "org.freedesktop.Notifications"
NOTIF_MEMBER = "Notify"
NOTIF_SIG = "susssasa{sv}i"


def align(pos, a):
    return (pos + a - 1) & ~(a - 1)


def type_align(ch):
    if ch in ("y", "g", "v"):
        return 1
    if ch in ("n", "q"):
        return 2
    if ch in ("b", "i", "u", "h", "s", "o", "a"):
        return 4
    return 8  # x, t, d, (, {


def read_string(buf, pos, end, endian):
    if pos + 4 > end:
        raise ValueError("short string len")
    ln = struct.unpack(endian + "I", buf[pos:pos + 4])[0]
    s = pos + 4
    if s + ln + 1 > end or buf[s + ln] != 0:
        raise ValueError("bad string bounds")
    return buf[s:s + ln].decode("utf-8"), s + ln + 1


def one_type_len(sig, start):
    t = sig[start]
    if t == "a":
        sub = one_type_str(sig, start + 1)
        return 1 + len(sub)
    if t == "(":
        d = 0
        for i in range(start, len(sig)):
            if sig[i] == "(":
                d += 1
            elif sig[i] == ")":
                d -= 1
                if d == 0:
                    return i + 1 - start
        raise ValueError("unclosed tuple sig")
    if t == "{":
        klen = one_type_len(sig, start + 1)
        vlen = one_type_len(sig, start + 1 + klen)
        if sig[start + 1 + klen + vlen] != "}":
            raise ValueError("bad dict sig")
        return 1 + klen + vlen + 1
    return 1


def one_type_str(sig, start):
    ln = one_type_len(sig, start)
    return sig[start:start + ln]


def skip_val(buf, pos, end, sig, endian, depth=0):
    if depth > 32 or not sig:
        raise ValueError("bad sig")
    t = sig[0]
    pos = align(pos, type_align(t))
    if pos > end:
        raise ValueError("pos past end")
    if t in ("s", "o"):
        return read_string(buf, pos, end, endian)[1]
    if t == "g":
        ln = buf[pos]
        if pos + 1 + ln + 1 > end:
            raise ValueError("g bounds")
        return pos + 1 + ln + 1
    if t == "y":
        return pos + 1
    if t in ("n", "q"):
        return pos + 2
    if t in ("b", "i", "u", "h"):
        return pos + 4
    if t in ("x", "t", "d"):
        return pos + 8
    if t == "v":
        slen = buf[pos]
        vsig = buf[pos + 1:pos + 1 + slen].decode("ascii")
        vp = pos + 1 + slen + 1
        return skip_val(buf, vp, end, vsig, endian, depth + 1)
    if t == "a":
        ln = struct.unpack(endian + "I", buf[pos:pos + 4])[0]
        p = pos + 4
        arr_end = p + ln
        if arr_end > end:
            raise ValueError("array overruns")
        rest = sig[1:]
        if rest.startswith("{"):
            ksig = one_type_str(rest, 1)
            vsig = rest[1 + len(ksig):-1]
            while p < arr_end:
                p = align(p, 8)
                p = skip_val(buf, p, arr_end, ksig, endian, depth + 1)
                p = skip_val(buf, p, arr_end, vsig, endian, depth + 1)
        else:
            while p < arr_end:
                p = skip_val(buf, p, arr_end, rest, endian, depth + 1)
        if p != arr_end:
            raise ValueError("array element overrun")
        return arr_end
    if t == "(":
        d = 1
        i = 1
        while d > 0:
            if sig[i] == "(":
                d += 1
            elif sig[i] == ")":
                d -= 1
            i += 1
        inner = sig[1:i - 1]
        rest_of_tuple = inner
        p = align(pos, 8)
        while rest_of_tuple:
            sub = one_type_str(rest_of_tuple, 0)
            p = skip_val(buf, p, end, sub, endian, depth + 1)
            rest_of_tuple = rest_of_tuple[len(sub):]
        return p
    raise ValueError(f"unsupported sig type {t}")


def encode_string(s, endian):
    raw = s.encode("utf-8") if isinstance(s, str) else bytes(s)
    return struct.pack(endian + "I", len(raw)) + raw + b"\x00"


def put_aligned(buf, pos, data, align_val):
    pos = align(pos, align_val)
    pad = pos - len(buf)
    return buf + b"\x00" * pad + data


class NotifyStreamFilter:
    def __init__(self, replace_body=True, clear_actions=True):
        self.buf = bytearray()
        self.replace_body = replace_body
        self.clear_actions = clear_actions

    def feed(self, data):
        self.buf.extend(data)
        out = bytearray()
        while True:
            if len(self.buf) < 16:
                break
            first = self.buf[0]
            if first == ord("l"):
                endian = "<"
            elif first == ord("B"):
                endian = ">"
            else:
                out.extend(self.buf)
                self.buf.clear()
                break
            mtype = self.buf[1]
            blen, serial, hlen = struct.unpack(endian + "III", bytes(self.buf[4:16]))
            total = 16 + align(hlen, 8) + blen
            if total > 64 * 1024 * 1024:
                out.extend(self.buf)
                self.buf.clear()
                break
            if len(self.buf) < total:
                break
            msg = bytes(self.buf[:total])
            del self.buf[:total]
            if mtype == 1 and blen > 0:
                try:
                    out.extend(self._rewrite_msg(msg, endian, blen, hlen, total))
                except Exception:
                    out.extend(msg)
            else:
                out.extend(msg)
        return bytes(out)

    def _rewrite_msg(self, msg, endian, blen, hlen, total):
        fields_end = 16 + hlen
        pos = 16
        path = iface = member = sig = None
        while pos < fields_end:
            p = align(pos, 8)
            if p >= fields_end:
                break
            idx = msg[p]
            slen = msg[p + 1]
            vsig = msg[p + 2:p + 2 + slen].decode("ascii")
            vp = p + 2 + slen + 1
            if vsig in ("s", "o"):
                val, endp = read_string(msg, vp, fields_end, endian)
            elif vsig == "g":
                gln = msg[vp]
                val = msg[vp + 1:vp + 1 + gln].decode("ascii")
                endp = vp + 1 + gln + 1
            else:
                endp = skip_val(msg, vp, fields_end, vsig, endian)
                val = None
            if idx == 1:
                path = val
            elif idx == 2:
                iface = val
            elif idx == 3:
                member = val
            elif idx == 8:
                sig = val
            pos = endp

        if path != NOTIF_PATH or member != NOTIF_MEMBER or sig != NOTIF_SIG:
            return msg
        if iface not in (NOTIF_IFACE, None):
            return msg

        body = msg[16 + align(hlen, 8):total]
        p = 0
        app_name, p = read_string(body, p, blen, endian)
        p = align(p, 4)
        repl_id = struct.unpack(endian + "I", body[p:p + 4])[0]
        p += 4
        p = align(p, 4)
        app_icon, p = read_string(body, p, blen, endian)
        p = align(p, 4)
        summary, p = read_string(body, p, blen, endian)
        p = align(p, 4)
        body_field, p_after_body = read_string(body, p, blen, endian)

        if not (self.replace_body and body_field == GOOSE_FOCUS_HINT):
            return msg

        # Locate actions ('as'), hints ('a{sv}'), timeout ('i')
        a_pos = align(p_after_body, 4)
        a_len = struct.unpack(endian + "I", body[a_pos:a_pos + 4])[0]
        a_data_start = a_pos + 4  # string elements align 4 -> aligned to 4 already
        a_end = a_pos + 4 + a_len
        if a_end > blen:
            raise ValueError("actions overrun")

        h_pos = align(a_end, 4)
        h_len = struct.unpack(endian + "I", body[h_pos:h_pos + 4])[0]
        h_data_start = align(h_pos + 4, 8)  # dict entries align 8
        h_end = h_data_start + h_len
        if h_end > blen:
            raise ValueError("hints overrun")
        hints_raw_data = body[h_data_start:h_end]

        t_pos = align(h_end, 4)
        if t_pos + 4 > blen:
            raise ValueError("timeout overrun")
        timeout_raw = body[t_pos:t_pos + 4]

        nb = bytearray(encode_string(app_name, endian))
        nb += b"\x00" * (align(len(nb), 4) - len(nb)) + struct.pack(endian + "I", repl_id)
        nb += b"\x00" * (align(len(nb), 4) - len(nb)) + encode_string(app_icon, endian)
        nb += b"\x00" * (align(len(nb), 4) - len(nb)) + encode_string(summary, endian)
        nb += b"\x00" * (align(len(nb), 4) - len(nb)) + encode_string("", endian)

        if self.clear_actions:
            nb += b"\x00" * (align(len(nb), 4) - len(nb)) + struct.pack(endian + "I", 0)
        else:
            orig_actions_full = body[a_pos:a_end]
            nb += b"\x00" * (align(len(nb), 4) - len(nb)) + orig_actions_full

        # hints: u32 length at 4-aligned pos, data at 8-aligned pos relative to body start
        cur = align(len(nb), 4)
        nb += b"\x00" * (cur - len(nb))
        data_pos = align(cur + 4, 8)
        nb += struct.pack(endian + "I", len(hints_raw_data))
        nb += b"\x00" * (data_pos - (cur + 4))
        nb += hints_raw_data
        nb += b"\x00" * (align(len(nb), 4) - len(nb)) + timeout_raw

        new_body = bytes(nb)
        new_hlen_pad = align(hlen, 8) - hlen
        header = bytearray(msg[:16])
        struct.pack_into(endian + "I", header, 4, len(new_body))
        return bytes(header) + bytes(msg[16:fields_end]) + b"\x00" * new_hlen_pad + new_body


def find_bus_socket():
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            if os.stat(f"/proc/{pid}").st_uid != 1000:
                continue
            env = open(f"/proc/{pid}/environ", "rb").read().split(b"\0")
            for e in env:
                if e.startswith(b"DBUS_SESSION_BUS_ADDRESS=unix:path="):
                    addr = e.decode().split("=", 1)[1]
                    if addr.startswith("unix:"):
                        addr = addr[5:]
                    for part in addr.split(","):
                        if part.startswith("path="):
                            return part[5:]
        except OSError:
            continue
    raise SystemExit("no kevin session bus found")


class AuthRewriter:
    def __init__(self, kevin_uid_hex):
        self.kevin_uid_hex = kevin_uid_hex
        self.buf = bytearray()
        self.done = False
        self.expect_hex = False
        self.extra_client = bytearray()
        self.nsf = NotifyStreamFilter()

    def feed(self, data):
        self.extra_client.clear()
        if self.done:
            return self.nsf.feed(data)
        self.buf.extend(data)
        out = bytearray()
        while True:
            nl = self.buf.find(b"\r\n")
            if nl < 0:
                if len(self.buf) > 8192:
                    self.done = True
                    out.extend(self.nsf.feed(bytes(self.buf)))
                    self.buf.clear()
                break
            line = bytes(self.buf[:nl])
            del self.buf[:nl + 2]
            prefix = b"\x00" if line.startswith(b"\x00") else b""
            body = line[len(prefix):]
            if body.startswith(b"NEGOTIATE_UNIX_FD"):
                self.expect_hex = False
                self.extra_client.extend(b'ERROR "UNIX_FD not supported"\r\n')
                continue
            if body.startswith(b"AUTH EXTERNAL"):
                parts = body.split()
                if len(parts) >= 3:
                    extra = b" " + b" ".join(parts[3:]) if len(parts) > 3 else b""
                    line = prefix + b"AUTH EXTERNAL " + self.kevin_uid_hex + extra
                    self.expect_hex = False
                else:
                    self.expect_hex = True
            elif self.expect_hex and body.startswith(b"DATA"):
                line = prefix + b"DATA " + self.kevin_uid_hex
                self.expect_hex = False
            elif self.expect_hex and body and not body.startswith((b"AUTH", b"NEGOTIATE", b"BEGIN", b"CANCEL", b"ERROR")):
                line = prefix + self.kevin_uid_hex
                self.expect_hex = False
            else:
                if body.startswith((b"AUTH", b"NEGOTIATE", b"BEGIN", b"CANCEL", b"ERROR")):
                    self.expect_hex = False
            out.extend(line + b"\r\n")
            if body == b"BEGIN":
                self.done = True
                out.extend(self.nsf.feed(bytes(self.buf)))
                self.buf.clear()
                break
        return bytes(out)


async def pipe(reader, writer, rw=None, client_w=None):
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            payload = rw.feed(data) if rw is not None else data
            if payload:
                writer.write(payload)
                await writer.drain()
            if rw is not None and client_w is not None and rw.extra_client:
                client_w.write(bytes(rw.extra_client))
                await client_w.drain()
                rw.extra_client.clear()
    except (OSError, ConnectionError):
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
            else:
                writer.close()
        except (OSError, AttributeError):
            pass


async def handle(client_r, client_w, bus_path, kevin_uid_hex):
    try:
        up_r, up_w = await asyncio.open_unix_connection(bus_path)
    except OSError:
        client_w.close()
        return
    rw = AuthRewriter(kevin_uid_hex)
    try:
        await asyncio.gather(
            pipe(client_r, up_w, rw, client_w),
            pipe(up_r, client_w),
        )
    finally:
        client_w.close()
        up_w.close()


async def main():
    listen_path = sys.argv[1]
    bus_path = find_bus_socket()
    kevin_uid_hex = str(1000).encode().hex().encode()
    try:
        os.unlink(listen_path)
    except FileNotFoundError:
        pass
    old_umask = os.umask(0)
    try:
        server = await asyncio.start_unix_server(
            lambda r, w: handle(r, w, bus_path, kevin_uid_hex), path=listen_path
        )
    finally:
        os.umask(old_umask)
    os.chmod(listen_path, 0o666)
    print(f"listening on {listen_path} -> {bus_path} (uid token {kevin_uid_hex.decode()}, unix_fd disabled, notify body cleaned)", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
