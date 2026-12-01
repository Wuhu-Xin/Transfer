# -*- coding: utf-8 -*-
"""
Transfer 互传助手 - 局域网跨设备文件传输服务
------------------------------------------------
一个电脑起服务，手机 / 平板 / 电脑用浏览器打开同一个网址即可互传文件。
跨品牌、跨系统、不装 App、不走微信、不需要外网。

用法: python transfer_server.py  (默认端口 8899)
"""

import os
import io
import re
import sys
import socket
import secrets
import webbrowser
import mimetypes
import threading
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from flask import (
    Flask, request, jsonify, send_file, make_response, Response
)

# 无控制台模式（EXE --noconsole）下 stdout/stderr 可能为 None，重定向到空设备
import builtins
if sys.platform == "win32":
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = None  # 占位，下方重新赋值

def _app_dir():
    """程序目录：源码模式=脚本所在目录；EXE 模式=exe 所在目录（文件库存这里）"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent

def _res_dir():
    """资源目录：index.html 等。EXE 模式在 _MEIPASS 临时解压目录"""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", _app_dir()))
    return Path(__file__).resolve().parent

APP_DIR = _app_dir()
RES_DIR = _res_dir()
BASE_DIR = APP_DIR
FILES_DIR = APP_DIR / "文件库"
FILES_DIR.mkdir(exist_ok=True)

# 写一份启动日志到程序目录，方便无窗口时排错
_log_path = APP_DIR / "运行日志.txt"

def log(msg):
    print(msg)
    try:
        with open(_log_path, "a", encoding="utf-8") as fh:
            fh.write(str(msg) + "\n")
    except Exception:
        pass

PORT = int(os.environ.get("TRANSFER_PORT", "8899"))
ACCESS_CODE = "".join(secrets.choice("0123456789") for _ in range(4))
TEXT_CLIP = {"text": "", "device": "", "time": ""}
TEXT_LOCK = threading.Lock()

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024 * 1024  # 5GB


# ---------------- 工具函数 ----------------

def lan_ips():
    """返回本机局域网 IPv4 列表（去掉回环 / 虚拟网卡常见段）"""
    ips = []

    def add(ip):
        if ip and ip not in ips and not ip.startswith("127."):
            ips.append(ip)

    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        add(s.getsockname()[0])
    except Exception:
        pass
    finally:
        if s:
            s.close()

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except Exception:
        pass

    # 覆盖常见网段: 192.168.x(家用路由/安卓热点) 10.x 172.x(苹果热点 172.20.x)
    good = [i for i in ips if i.startswith(("192.168.", "10.", "172."))]
    return good or ips or ["127.0.0.1"]


def primary_ip():
    return lan_ips()[0]


def safe_name(name):
    name = os.path.basename(str(name).replace("\\", "/"))
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "未命名文件"


def unique_path(name):
    name = safe_name(name)
    p = FILES_DIR / name
    if not p.exists():
        return p
    stem, ext = os.path.splitext(name)
    i = 1
    while True:
        cand = FILES_DIR / f"{stem} ({i}){ext}"
        if not cand.exists():
            return cand
        i += 1


def human_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def file_kind(name):
    ext = os.path.splitext(name)[1].lower().lstrip(".")
    groups = {
        "image": {"jpg", "jpeg", "png", "gif", "bmp", "webp", "svg", "heic", "tif", "tiff"},
        "video": {"mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "m4v", "rmvb"},
        "audio": {"mp3", "wav", "aac", "flac", "m4a", "ogg", "wma"},
        "doc": {"doc", "docx", "xls", "xlsx", "ppt", "pptx", "pdf", "txt", "md", "csv", "rtf"},
        "zip": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz"},
        "app": {"apk", "exe", "msi", "dmg", "ipa"},
    }
    for kind, exts in groups.items():
        if ext in exts:
            return kind
    return "other"


def authorized():
    supplied = request.args.get("code") or request.cookies.get("transfer_code", "")
    return supplied == ACCESS_CODE


# ---------------- 访问码校验 ----------------

@app.before_request
def gate():
    p = request.path
    # 放行：首页、校验接口、二维码（未登录也能扫码进入）
    if p in ("/", "/verify", "/qrcode", "/favicon.ico"):
        return None
    # 本机（电脑自己）访问免访问码；只有手机/平板等局域网设备才需要码
    if request.remote_addr in ("127.0.0.1", "::1"):
        return None
    if authorized():
        return None
    return jsonify({"error": "需要访问码", "need_code": True}), 401


@app.route("/verify")
def verify():
    if request.args.get("code", "") == ACCESS_CODE:
        resp = make_response(jsonify({"ok": True}))
        resp.set_cookie("transfer_code", ACCESS_CODE, max_age=60 * 60 * 24 * 30,
                        httponly=True, samesite="Lax")
        return resp
    return jsonify({"ok": False, "error": "访问码不对"}), 403


@app.route("/logout")
def logout():
    resp = make_response(jsonify({"ok": True}))
    resp.delete_cookie("transfer_code")
    return resp


# ---------------- 页面 / 信息 ----------------

@app.route("/")
def index():
    html = (RES_DIR / "index.html").read_text(encoding="utf-8")
    resp = make_response(html)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/info")
def api_info():
    count = sum(1 for p in FILES_DIR.iterdir() if p.is_file() and not p.name.startswith("."))
    return jsonify({
        "ips": lan_ips(),
        "port": PORT,
        "code": ACCESS_CODE,
        "url": f"http://{primary_ip()}:{PORT}/?code={ACCESS_CODE}",
        "file_count": count,
        "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })


# ---------------- 二维码 ----------------

def make_qr_png(text):
    import qrcode
    from qrcode.constants import ERROR_CORRECT_M
    qr = qrcode.QRCode(version=None, error_correction=ERROR_CORRECT_M,
                       box_size=8, border=2)
    qr.add_data(text)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#1f2937", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


@app.route("/qrcode")
def qrcode_img():
    url = request.args.get("text") or f"http://{primary_ip()}:{PORT}/?code={ACCESS_CODE}"
    resp = make_response(send_file(make_qr_png(url), mimetype="image/png"))
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------- 文件 ----------------

@app.route("/api/files")
def api_files():
    items = []
    for p in FILES_DIR.iterdir():
        if not p.is_file() or p.name.startswith("."):
            continue
        st = p.stat()
        items.append({
            "name": p.name,
            "size": st.st_size,
            "size_text": human_size(st.st_size),
            "kind": file_kind(p.name),
            "mtime": st.st_mtime,
            "time": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
        })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return jsonify(items)


@app.route("/upload", methods=["POST"])
def upload():
    device = (request.form.get("device") or "未知设备")[:40]
    files = request.files.getlist("files")
    saved = []
    for f in files:
        if not f or not f.filename:
            continue
        target = unique_path(f.filename)
        f.save(target)
        saved.append({
            "name": target.name,
            "size_text": human_size(target.stat().st_size),
            "kind": file_kind(target.name),
        })
    return jsonify({"ok": True, "saved": saved, "device": device})


@app.route("/download/<path:name>")
def download(name):
    p = FILES_DIR / safe_name(name)
    if not p.is_file():
        return "文件不存在", 404
    return send_file(p, as_attachment=True, download_name=p.name,
                     mimetype=mimetypes.guess_type(p.name)[0] or "application/octet-stream")


@app.route("/preview/<path:name>")
def preview(name):
    p = FILES_DIR / safe_name(name)
    if not p.is_file():
        return "文件不存在", 404
    return send_file(p, mimetype=mimetypes.guess_type(p.name)[0] or "application/octet-stream")


@app.route("/delete", methods=["POST"])
def delete():
    data = request.get_json(silent=True) or {}
    name = data.get("name") or request.form.get("name", "")
    p = FILES_DIR / safe_name(name)
    if p.is_file() and p.parent == FILES_DIR:
        p.unlink()
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "文件不存在"}), 404


@app.route("/rename", methods=["POST"])
def rename():
    data = request.get_json(silent=True) or {}
    old = data.get("old", "")
    new = data.get("new", "")
    src = FILES_DIR / safe_name(old)
    if not src.is_file() or not new.strip():
        return jsonify({"ok": False}), 404
    dst = unique_path(new)
    src.rename(dst)
    return jsonify({"ok": True, "name": dst.name})


# ---------------- 文字 / 剪贴板快传 ----------------

@app.route("/api/text", methods=["GET", "POST"])
def api_text():
    global TEXT_CLIP
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        text = str(data.get("text", "")).strip()
        device = str(data.get("device", "未知设备"))[:40]
        if text:
            with TEXT_LOCK:
                TEXT_CLIP = {
                    "text": text[:20000],
                    "device": device,
                    "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
        return jsonify({"ok": True})
    with TEXT_LOCK:
        return jsonify(TEXT_CLIP)


# ---------------- 启动 ----------------

def pick_port(start):
    for port in range(start, start + 20):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
            s.close()
            return port
        except OSError:
            s.close()
    return start


def main():
    global PORT
    PORT = pick_port(PORT)
    ip = primary_ip()
    url = f"http://{ip}:{PORT}/?code={ACCESS_CODE}"

    # 记录本机展示页地址，供「打开电脑端页面.bat」读取（端口可能顺延）
    try:
        (BASE_DIR / "local_url.txt").write_text(f"http://127.0.0.1:{PORT}/", encoding="ascii")
    except Exception:
        pass

    # 生成桌面扫码图
    try:
        with open(BASE_DIR / "扫码访问.png", "wb") as fh:
            fh.write(make_qr_png(url).getvalue())
    except Exception as e:
        log(f"[提示] 扫码图生成失败（不影响使用）: {e}")

    # 写一份显眼的访问信息文件（EXE 无黑窗口，用户看这个）
    try:
        info_txt = (
            "互传助手已启动\n"
            "========================================\n"
            f"访问码：{ACCESS_CODE}\n\n"
            f"电脑本机：http://127.0.0.1:{PORT}/\n"
        )
        for x in lan_ips():
            info_txt += f"手机/平板：http://{x}:{PORT}/?code={ACCESS_CODE}\n"
        info_txt += (
            "========================================\n"
            "手机/平板：扫「扫码访问.png」二维码最快（自动免输码）\n"
            "或输入上面的网址 + 访问码进入。\n"
            "电脑端浏览器已自动打开。\n"
        )
        (BASE_DIR / "访问信息.txt").write_text(info_txt, encoding="utf-8")
    except Exception:
        pass

    line = "=" * 64
    for s in [
        "\n" + line,
        "  Transfer 互传助手  已启动",
        line,
        f"  本机访问 : http://127.0.0.1:{PORT}/?code={ACCESS_CODE}",
    ]:
        log(s)
    for x in lan_ips():
        log(f"  局域网   : http://{x}:{PORT}/?code={ACCESS_CODE}")
    for s in [
        f"  访问码   : {ACCESS_CODE}",
        f"  扫码图   : {BASE_DIR / '扫码访问.png'}",
        f"  访问信息 : {BASE_DIR / '访问信息.txt'}",
        f"  文件目录 : {FILES_DIR}",
        line,
        "  手机 / 平板 / 另一台电脑：同一 WiFi 下扫码或输入上面地址",
        "  电脑端页面已自动在浏览器打开；若没弹出，双击「打开电脑端页面.bat」",
        "  关闭服务：源码模式按 Ctrl+C；EXE 模式用任务管理器结束进程",
        line + "\n",
    ]:
        log(s)

    # 启动后自动为本机打开展示页面（延迟等 Flask 就绪）
    def _open_browser():
        import time
        time.sleep(1.2)
        try:
            webbrowser.open(f"http://127.0.0.1:{PORT}/")
        except Exception:
            pass
    threading.Thread(target=_open_browser, daemon=True).start()

    app.run(host="0.0.0.0", port=PORT, threaded=True, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
