import argparse
import ipaddress
import psutil
import itertools
import os
import re
import socket
import threading
import time

from prompt_toolkit import PromptSession
from prompt_toolkit.patch_stdout import patch_stdout


UDP_PORT = 9999
MAX_MSG = 1 << 20
CHUNK = 64 * 1024            # mỗi lần đọc/gửi file 64 KB

ap = argparse.ArgumentParser()
ap.add_argument("--name", required=True, help="tên hiển thị (mỗi người một tên riêng)")
ap.add_argument("--port", type=int, default=5000, help="cổng TCP để nhận chat/file (mặc định 5000).")
args = ap.parse_args()
if not 1 <= args.port <= 65535:
    ap.error("--port phải trong khoảng 1-65535")
NAME = args.name.strip().replace("|", "") or "anon"
TCP_PORT = args.port
DOWNLOAD_DIR = os.path.join("downloads", re.sub(r"[^\w.-]", "_", NAME))

status = "online"
peers = {}      # tên -> {"ip", "port", "status", "last_seen"}
conns = {}      # tên -> socket TCP đang chat
unread = {}     # tên -> ["[Tên] nội dung", ...]
partner = None  # tên người đang chat cùng
transfers = {}  # id -> [nhãn, byte đã xong, tổng byte]   (các file đang gửi/nhận, để vẽ thanh tiến trình)
transfer_ids = itertools.count(1)
lock = threading.RLock()


# ===================================================================
# Extra
# ===================================================================
def recv_exact(sock, n):
    """Đọc n byte"""
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            return None
        data += chunk
    return data


def recv_line(sock):
    """Đọc từng byte tới khi gặp '\\n' (header)"""
    line = b""
    while not line.endswith(b"\n"):
        ch = sock.recv(1)
        if not ch:
            return None
        line += ch
        if len(line) > 1024:
            return None
    return line[:-1].decode(errors="replace")


def close_sock(sock):
    """Đóng kết nối"""
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


# ===================================================================
# UDP
# ===================================================================
def udp_listener():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except (AttributeError, OSError):
        pass
    sock.bind(("", UDP_PORT))

    while True:
        try:
            data, addr = sock.recvfrom(1024)
            parts = data.decode(errors="ignore").strip().split("|")
            if len(parts) != 4 or parts[0] != "HELLO":
                continue
            _, name, port, st = parts
            if name == NAME:
                continue
            port = int(port)
        except (OSError, ValueError):
            continue

        with lock:
            is_new = name not in peers
            peers[name] = {"ip": addr[0], "port": port, "status": st,
                           "last_seen": time.time()}
        if is_new:
            print(f"[*] {name} online ({addr[0]})")


def local_ipv4_nets():
    """Danh sách [(ip_máy_mình, ip_network)] của mọi card mạng IPv4 đang có.
    Dùng psutil để lấy đúng netmask."""
    out = []
    if psutil:
        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                if a.family != socket.AF_INET or not a.netmask:
                    continue
                if a.address.startswith(("127.", "169.254.")):
                    continue
                try:
                    net = ipaddress.ip_network(f"{a.address}/{a.netmask}", strict=False)
                except ValueError:
                    continue
                out.append((a.address, net))
    else:
        try:
            ips = socket.gethostbyname_ex(socket.gethostname())[2]
        except OSError:
            ips = []
        for ip in ips:
            if not ip.startswith(("127.", "169.254.")):
                out.append((ip, ipaddress.ip_network(f"{ip}/24", strict=False)))
    return out


def udp_broadcaster():
    """Mỗi 3 giây gửi HELLO qua từng card mạng"""
    while True:
        payload = f"HELLO|{NAME}|{TCP_PORT}|{status}".encode()
        for ip, net in local_ipv4_nets():
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.bind((ip, 0))
                targets = {str(net.broadcast_address), "255.255.255.255"}
                if net.num_addresses <= 256:            # /24 trở lên mới quét unicast
                    targets.update(str(h) for h in net.hosts() if str(h) != ip)
                for target in targets:
                    try:
                        sock.sendto(payload, (target, UDP_PORT))
                    except OSError:
                        pass
            except OSError:
                pass
            finally:
                sock.close()
        time.sleep(3)


def prune_peers():
    global partner
    while True:
        now = time.time()
        closing = []
        with lock:
            dead = [n for n, p in peers.items() if now - p["last_seen"] > 10]
            for n in dead:
                del peers[n]
                c = conns.pop(n, None)
                if c:
                    closing.append(c)
                if partner == n:
                    partner = None
        for c in closing:
            close_sock(c)
        for n in dead:
            print(f"[*] {n} offline")
        time.sleep(1)


# ===================================================================
# TCP: nhận kết nối + nhận tin nhắn
# ===================================================================
def tcp_acceptor(server):
    """Chờ người khác kết nối tới"""
    while True:
        try:
            conn, _ = server.accept()
        except OSError:
            break
        threading.Thread(target=handle_incoming, args=(conn,), daemon=True).start()


def handle_incoming(conn):
    try:
        conn.settimeout(10)
        header = recv_line(conn)
        parts = header.split("|", 3) if header else []

        if len(parts) == 2 and parts[0] == "CHAT" and parts[1]:
            conn.settimeout(None)
            name = parts[1]
            with lock:
                conns[name] = conn
            chat_receive(conn, name)
        elif len(parts) == 4 and parts[0] == "FILE" and parts[2].isdigit():
            file_receive(conn, parts[1], int(parts[2]), parts[3])
        else:
            close_sock(conn)
    except OSError:
        close_sock(conn)


def chat_receive(conn, name):
    """Thread nhận: đọc tin nhắn của `name` cho tới khi kết nối đóng."""
    global partner
    try:
        while True:
            header = recv_line(conn)
            if header is None:
                break
            parts = header.split("|")
            if len(parts) != 2 or parts[0] != "MSG" or not parts[1].isdigit():
                break
            length = int(parts[1])
            if length > MAX_MSG:
                break
            body = recv_exact(conn, length)
            if body is None:
                break
            on_message(name, body.decode(errors="replace"))
    except OSError:
        pass


    close_sock(conn)
    with lock:
        if conns.get(name) is not conn:
            return
        del conns[name]
        if partner == name:
            partner = None
    print(f"[*] {name} closed the chat")


def on_message(name, text):
    """Tin nhắn đến: hiện luôn nếu là người đang chat, không thì lưu vào unread."""
    with lock:
        line = f"[{name}] {text}"
        if name == partner:
            shown = line
        else:
            unread.setdefault(name, []).append(line)
            shown = f"[*] New message from {name} ({len(unread[name])} unread)"
    print(shown)


# ===================================================================
# TCP: gửi chat
# ===================================================================
def connect_to(name, peer):
    """Trả về (socket, created). Đã có kết nối thì dùng lại, chưa có thì tạo mới."""
    with lock:
        if name in conns:
            return conns[name], False
    s = socket.create_connection((peer["ip"], peer["port"]), timeout=3)
    s.settimeout(None)
    s.sendall(f"CHAT|{NAME}\n".encode())
    with lock:
        conns[name] = s
    threading.Thread(target=chat_receive, args=(s, name), daemon=True).start()
    return s, True


def send_text(text):
    global partner
    with lock:
        name = partner
        conn = conns.get(name) if name else None
    if conn is None:
        print("[!] Chưa chat với ai. Dùng /chat <tên|số>")
        return
    data = text.encode()
    try:
        conn.sendall(f"MSG|{len(data)}\n".encode() + data)
    except OSError as e:
        with lock:
            conns.pop(name, None)
            partner = None
        close_sock(conn)
        print(f"[!] Gửi cho {name} lỗi: {e}. Đã đóng chat.")
        return
    print(f"[{NAME}] {text}")


# ===================================================================
# File: Vẽ thanh tiến trình
# ===================================================================
def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def transfer_start(label, total):
    """Đăng ký 1 lần gửi/nhận file để thanh tiến trình hiển thị. Trả về id."""
    tid = next(transfer_ids)
    with lock:
        transfers[tid] = [label, 0, total]
    return tid


def transfer_update(tid, done):
    with lock:
        if tid in transfers:
            transfers[tid][1] = done


def transfer_end(tid):
    with lock:
        transfers.pop(tid, None)


def toolbar():
    """Dòng cố định dưới ô nhập: đang chat với ai + thanh tiến trình các file đang truyền."""
    with lock:
        text = f" Chat: {partner or '-'}"
        for label, done, total in transfers.values():
            pct = done * 100 // total if total else 100
            filled = pct // 10
            text += f"  |  {label} [{'#' * filled}{'-' * (10 - filled)}] {pct}%"
    return text

# ===================================================================
# File: Gửi
# ===================================================================
def send_file(name, peer, path):
    """Gửi file cho `name`."""
    fname = os.path.basename(path).replace("\n", "_").replace("\r", "_")
    tid = None
    try:
        size = os.path.getsize(path)
        label = f"Sending {fname} ({human_size(size)})"
        print(f"[*] {label} ...")
        tid = transfer_start(f"Sending {fname}", size)

        s = socket.create_connection((peer["ip"], peer["port"]), timeout=5)
        try:
            s.settimeout(15)
            s.sendall(f"FILE|{NAME}|{size}|{fname}\n".encode())
            sent = 0
            with open(path, "rb") as f:
                while sent < size:
                    chunk = f.read(min(CHUNK, size - sent))
                    if not chunk:
                        raise OSError("file bị thay đổi trong lúc gửi")
                    s.sendall(chunk)
                    sent += len(chunk)
                    transfer_update(tid, sent)
            ok = recv_line(s) == "OK"
            transfer_end(tid)
            if ok:
                print(f"[*] {label} ... 100%  Done.")
            else:
                print(f"[!] {name} không xác nhận đã nhận {fname}")
        finally:
            close_sock(s)
    except OSError as e:
        print(f"[!] Sending {fname} failed: {e}")
    finally:
        if tid is not None:
            transfer_end(tid)


# ===================================================================
# File: Nhận
# ===================================================================
def file_receive(conn, sender, size, filename):
    fname = os.path.basename(filename.replace("\\", "/")) or "file"
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    path = os.path.join(DOWNLOAD_DIR, fname)
    base, ext = os.path.splitext(path)
    i = 1
    while os.path.exists(path) or os.path.exists(path + ".part"):   # trùng tên
        path = f"{base} ({i}){ext}"
        i += 1
    part = path + ".part"              # ghi vào file tạm, xong mới đổi tên

    label = f"Receiving {fname} ({human_size(size)}) from {sender}"
    print(f"[*] {label} ...")
    tid = transfer_start(f"Receiving {fname}", size)
    conn.settimeout(15)
    saved = False
    try:
        got = 0
        with open(part, "wb") as f:
            while got < size:
                chunk = conn.recv(min(CHUNK, size - got))
                if not chunk:
                    raise ConnectionError("bên gửi ngắt kết nối giữa chừng")
                f.write(chunk)
                got += len(chunk)
                transfer_update(tid, got)
        os.replace(part, path)
        saved = True
        transfer_end(tid)
        print(f"[*] {label} ... 100%  Done. Saved to {path}")
        conn.sendall(b"OK\n")           # báo cho bên gửi biết đã xong
    except OSError as e:
        if not saved:
            print(f"[!] Receiving {fname} failed: {e}. Đã xoá file dở.")
    finally:
        transfer_end(tid)
        if not saved and os.path.exists(part):
            os.remove(part)
        close_sock(conn)

def cleanup():
    if not os.path.isdir(DOWNLOAD_DIR):
        return
    removed = 0
    for fname in os.listdir(DOWNLOAD_DIR):
        if fname.endswith(".part"):
            try:
                os.remove(os.path.join(DOWNLOAD_DIR, fname))
                removed += 1
            except OSError:
                pass
    if removed:
        print(f"[*] Đã xoá {removed} file nhận dở từ lần chạy trước")

# ===================================================================
# Lệnh
# ===================================================================
def sorted_names():
    with lock:
        return sorted(peers, key=str.lower)


def find_name(arg):
    """'/chat 2' hoặc '/chat Minh' -> tên (hoặc None)."""
    names = sorted_names()
    if arg.isdigit():
        i = int(arg) - 1
        return names[i] if 0 <= i < len(names) else None
    for n in names:
        if n.lower() == arg.lower():
            return n
    return None


def cmd_list():
    names = sorted_names()
    if not names:
        print("[*] Chưa có ai online.")
        return
    with lock:
        lines = [f"  {i}. {n:<10} {peers[n]['ip']}:{peers[n]['port']}  {peers[n]['status']}"
                 for i, n in enumerate(names, 1) if n in peers]
    print("\n".join(lines))


def cmd_chat(arg):
    global partner
    if not arg:
        print("[!] Dùng: /chat <tên|số>")
        return
    name = find_name(arg)
    if name is None:
        print("[!] Không tìm thấy. Dùng /list để xem danh sách.")
        return
    with lock:
        if partner == name:
            print(f"[*] Đang chat với {name} rồi.")
            return
        peer = dict(peers[name])
    try:
        _, created = connect_to(name, peer)
    except OSError as e:
        print(f"[!] Không kết nối được tới {name}: {e}")
        return

    with lock:
        partner = name
        lines = unread.pop(name, [])

    if created:
        out = [f"[*] Connected to {name} ({peer['ip']}:{peer['port']})"]
    else:
        head = f"[*] Switched to {name}"
        if lines:
            head += f" — {len(lines)} unread:"
        out = [head]
    out.extend(lines)
    print("\n".join(out))


def cmd_leave():
    global partner
    with lock:
        name = partner
        if name is None:
            print("[*] Chưa chat với ai.")
            return
        partner = None
        conn = conns.pop(name, None)
    if conn:
        close_sock(conn)
    print(f"[*] Left chat with {name}")


def cmd_send(arg):
    if not arg:
        print("[!] Dùng: /send <file>")
        return
    path = os.path.expanduser(arg.strip("\"'"))
    with lock:
        name = partner
        peer = dict(peers[name]) if name in peers else None
    if name is None:
        print("[!] Chưa chat với ai. Dùng /chat <tên|số> trước.")
    elif peer is None:
        print(f"[!] {name} đang offline.")
    elif not os.path.isfile(path):
        print(f"[!] Không tìm thấy file: {arg}")
    else:
        threading.Thread(target=send_file, args=(name, peer, path), daemon=True).start()


def cmd_status(arg):
    global status
    if arg in ("online", "away"):
        status = arg
        print(f"[*] Status: {status}")
    else:
        print("[!] Dùng: /status online | away")


HELP = ("[*] /list | /chat <tên|số> | /leave | /send <file> | /status <online|away> | /quit\n"
        "    Đang chat thì gõ chữ rồi Enter để gửi.")

def main():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        server.bind(("", TCP_PORT))
    except OSError as e:
        print(f"[!] Không mở được cổng TCP {TCP_PORT}: {e}")
        return
    server.listen()
    cleanup()

    for fn in (udp_listener, udp_broadcaster, prune_peers):
        threading.Thread(target=fn, daemon=True).start()
    threading.Thread(target=tcp_acceptor, args=(server,), daemon=True).start()


    session = PromptSession("> ", erase_when_done=True, bottom_toolbar=toolbar, refresh_interval=0.2)
    try:
        with patch_stdout():
            print(f"[*] {NAME} | TCP port {TCP_PORT} | UDP port {UDP_PORT}")
            while True:
                try:
                    line = session.prompt().strip()
                except (EOFError, KeyboardInterrupt):   # Ctrl+D / Ctrl+C
                    break
                if line.startswith("/"):
                    cmd, _, arg = line.partition(" ")
                    arg = arg.strip()
                    if cmd == "/list":
                        cmd_list()
                    elif cmd == "/chat":
                        cmd_chat(arg)
                    elif cmd == "/leave":
                        cmd_leave()
                    elif cmd == "/send":
                        cmd_send(arg)
                    elif cmd == "/status":
                        cmd_status(arg)
                    elif cmd == "/help":
                        print(HELP)
                    elif cmd == "/quit":
                        break
                    else:
                        print("[!] Lệnh không hợp lệ. Gõ /help")
                elif line:
                    send_text(line)
    finally:
        with lock:
            socks = list(conns.values())
            conns.clear()
        for s in socks:
            close_sock(s)
        close_sock(server)
        print("Bye.")


if __name__ == "__main__":
    main()
