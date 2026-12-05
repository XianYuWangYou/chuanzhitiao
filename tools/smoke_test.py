"""冒烟测试：不启动 GUI，只起 Web 服务并验证核心接口是否还能正常工作。

用法:
    python tools/smoke_test.py          # 跑一遍，全部通过则退出码为 0
    python tools/smoke_test.py --keep   # 保留临时目录，方便排查失败现场

设计原则:
  * 只用标准库 + 项目已有依赖，不引入 pytest / httpx
  * 全程使用临时目录，跑完后仓库里的 data/ 保持原样
  * 标为「已知问题」的检查失败不会让退出码非 0，只做提示（修好后请改成硬断言）
"""

import argparse
import http.client
import io
import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

HOST = "127.0.0.1"


class SmokeTest:

    def __init__(self, keep: bool = False, verbose: bool = False):
        self.keep = keep
        self.verbose = verbose
        self.czt = None
        self.tmp = None
        self.work = None
        self.port = 0
        self.server = None
        self.thread = None
        self.results = []
        self._snapshot = {}
        self._stream_data = b""

    # ---------------- 环境准备 ----------------

    def _free_port(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((HOST, 0))
            return s.getsockname()[1]

    def _snapshot_repo_files(self):
        for name in ("config.json", "chat_history.json", "chat.db"):
            path = REPO_ROOT / name
            self._snapshot[path] = path.read_bytes() if path.exists() else None

    def _restore_repo_files(self):
        for path, data in self._snapshot.items():
            try:
                if data is None:
                    if path.exists():
                        path.unlink()
                elif not path.exists() or path.read_bytes() != data:
                    path.write_bytes(data)
                    print(f"[WARN] 已还原被导入过程改动的 {path.name}")
            except Exception as e:
                print(f"[WARN] 还原 {path.name} 失败: {e}")

    def _setup(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="czt_smoke_"))
        self.work = self.tmp / "work"
        self.work.mkdir(parents=True, exist_ok=True)

        # 导入 chuanzhitiao 会立刻创建 AppState 并建工作目录。
        # 用 CZT_CONFIG_DIR 把配置目录整体挪进临时目录，导入过程就不会碰仓库里的
        # data/，也不会在仓库根建 work/。
        os.environ["CZT_CONFIG_DIR"] = str(self.tmp)

        import chuanzhitiao as czt

        self.czt = czt
        czt.app_state.config = czt.ConfigManager(str(self.tmp / "config.json"))
        czt.app_state.config.save_directory = str(self.work)
        czt.app_state.chat_messages.clear()
        czt.app_state._next_chat_id = 1
        czt._thumbnail_cache.clear()

        if not self.verbose:
            czt.logger.append = lambda message, level="INFO", ui=True: None

    def _start_server(self):
        import uvicorn

        self.port = self._free_port()
        config = uvicorn.Config(
            self.czt.app, host=HOST, port=self.port,
            log_level="warning", access_log=False,
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, name="smoke-uvicorn", daemon=True)
        self.thread.start()

        deadline = time.time() + 20
        while time.time() < deadline:
            if self.server.started:
                return
            if not self.thread.is_alive():
                raise RuntimeError("uvicorn 启动失败（服务线程已退出）")
            time.sleep(0.05)
        raise RuntimeError("uvicorn 启动超时（20 秒）")

    def _stop_server(self):
        if self.server is None:
            return
        self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout=15)

    def _teardown(self):
        self._stop_server()
        # 不关连接的话 Windows 上 sqlite 文件仍被占用，临时目录删不干净
        try:
            self.czt.app_state.chat_store.close()
        except Exception:
            pass
        if self.tmp is not None and not self.keep:
            shutil.rmtree(self.tmp, ignore_errors=True)
        elif self.tmp is not None:
            print(f"[INFO] 临时目录保留在: {self.tmp}")

    # ---------------- HTTP 辅助 ----------------

    def req(self, method, path, body=None, headers=None, timeout=20):
        conn = http.client.HTTPConnection(HOST, self.port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hdrs, data
        finally:
            conn.close()

    def jreq(self, method, path, obj=None):
        body = None
        headers = {}
        if obj is not None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        status, hdrs, data = self.req(method, path, body, headers)
        try:
            payload = json.loads(data) if data else None
        except Exception:
            payload = None
        return status, payload, data

    def upload_multipart(self, files):
        boundary = "----CZTSmoke" + uuid.uuid4().hex
        chunks = []
        for filename, data, ctype in files:
            chunks.append(f"--{boundary}\r\n".encode())
            chunks.append(
                f'Content-Disposition: form-data; name="files"; filename="{filename}"\r\n'.encode())
            chunks.append(f"Content-Type: {ctype}\r\n\r\n".encode())
            chunks.append(data)
            chunks.append(b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode())
        body = b"".join(chunks)
        status, hdrs, data = self.req(
            "POST", "/upload", body,
            {"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            payload = json.loads(data) if data else None
        except Exception:
            payload = None
        return status, payload

    def upload_stream(self, filename, data, batch=""):
        params = {"filename": filename, "size": len(data)}
        if batch:
            params["batch"] = batch
        query = urllib.parse.urlencode(params)
        status, hdrs, raw = self.req(
            "POST", f"/upload?{query}", data,
            {"Content-Type": "application/octet-stream"})
        try:
            payload = json.loads(raw) if raw else None
        except Exception:
            payload = None
        return status, payload

    def file_names(self):
        status, payload, _ = self.jreq("GET", "/api/files")
        assert status == 200, f"GET /api/files 返回 {status}"
        return {f["name"] for f in payload["files"]}

    # ---------------- 检查项 ----------------

    def t_index(self):
        status, _, body = self.req("GET", "/")
        assert status == 200, f"GET / 返回 {status}"
        text = body.decode("utf-8", "ignore")
        assert "传纸条" in text, "首页缺少应用名"
        assert "/upload" in text and "/api/chat" in text, "首页缺少关键接口引用"

    def t_index_offline(self):
        """首页不应从外部加载任何资源：开热点无外网时页面与预览必须仍可用"""
        _, _, body = self.req("GET", "/")
        text = body.decode("utf-8", "ignore")
        assert not re.search(r'(?:src|href)\s*=\s*["\']https?://', text, re.I), \
            "首页仍在从外部加载资源（script/link）"
        assert not re.search(r'url\(\s*["\']?https?://', text, re.I), \
            "首页 CSS 仍在引用外部资源"

    def t_index_chat_features(self):
        """网页聊天页应具备与桌面端一致的聚合、时间分隔、折叠与内联预览能力"""
        _, _, body = self.req("GET", "/")
        text = body.decode("utf-8", "ignore")
        for marker in ("chat-time-sep", "chat-text-toggle", "chat-inline-img",
                       "chatRenderEntries", "_chatExpandedTexts", "toggleChatBatch",
                       "chatSendBtn", "autoGrowChatInput",
                       "retryChatFile", "state_revision",
                       "refreshChatProfiles", "pollChatUnread", "loadOlderChat",
                       "chatSliceFromEnd", "seedChatMaxId", "chatMerge"):
            assert marker in text, f"首页缺少聊天交互实现: {marker}"

    def t_static_pdfjs(self):
        status, _, body = self.req("GET", "/static/pdf/pdf.min.js")
        assert status == 200, f"本地 pdf.min.js 返回 {status}"
        assert len(body) > 50 * 1024, f"pdf.min.js 体积异常: {len(body)}"
        status, _, body = self.req("GET", "/static/pdf/pdf.worker.min.js")
        assert status == 200, f"本地 pdf.worker.min.js 返回 {status}"
        assert len(body) > 200 * 1024, f"pdf.worker.min.js 体积异常: {len(body)}"

    def t_pwa_manifest(self):
        """网页端可「添加到主屏幕」：manifest、图标都要能本地取到，不能指向外网"""
        _, _, body = self.req("GET", "/")
        text = body.decode("utf-8", "ignore")
        assert 'rel="manifest"' in text, "首页缺少 manifest 声明"
        assert 'rel="apple-touch-icon"' in text, "首页缺少 iOS 主屏图标"

        status, hdrs, raw = self.req("GET", "/static/manifest.webmanifest")
        assert status == 200, f"manifest 返回 {status}"
        assert "manifest+json" in (hdrs.get("content-type") or ""), \
            f"manifest 类型异常: {hdrs.get('content-type')}"
        data = json.loads(raw.decode("utf-8"))
        assert data.get("start_url") == "/" and data.get("display") == "standalone", \
            f"manifest 关键字段异常: {data}"
        for icon in data.get("icons", []):
            assert icon["src"].startswith("/static/"), f"图标指向非本地资源: {icon}"
            status, hdrs, body = self.req("GET", icon["src"])
            assert status == 200, f"图标 {icon['src']} 返回 {status}"
            assert "image/png" in (hdrs.get("content-type") or ""), \
                f"图标类型异常: {hdrs.get('content-type')}"

    def t_status(self):
        status, payload, _ = self.jreq("GET", "/api/status")
        assert status == 200 and isinstance(payload, dict), f"/api/status 返回 {status}"
        assert "pending_files" in payload and "save_directory" in payload, f"字段缺失: {payload}"
        # 每次请求都会续期在线状态，桌面端靠它显示「在线 N 台」
        assert self.czt.app_state.online_device_count() >= 1, "在线设备未被记录"

    def t_log_file(self):
        czt = self.czt
        lg = czt.Logger()
        # 必须用与模块级 logger 不同的目录：它导入时就打开过 <CZT_CONFIG_DIR>/logs/app.log，
        # Windows 不允许 os.replace 一个仍被本进程其他句柄打开的文件。
        lg._file_path = self.tmp / "logtest" / "app.log"
        lg.FILE_MAX_BYTES = 300
        lg.append("文件通道写入", "INFO", ui=False)
        lg.append("界面通道写入", "INFO")
        text = lg._file_path.read_text(encoding="utf-8")
        assert "文件通道写入" in text and "界面通道写入" in text, "日志未落盘"
        assert "启动 v" in text, "缺少启动分隔行"

        for i in range(40):
            lg.append(f"填充 {i}", "INFO", ui=False)
        assert (self.tmp / "logtest" / "app.log.1").exists(), "日志未按大小滚动"

        lg.clear()
        assert lg._file_path.read_text(encoding="utf-8") == "", "清空后日志文件仍有内容"

    def t_files_empty(self):
        assert self.file_names() == set(), "初始文件列表应为空"

    def t_upload_multipart(self):
        status, payload = self.upload_multipart([
            ("alpha.txt", b"hello alpha", "text/plain"),
            ("notes.txt", b"notes", "text/plain"),
        ])
        assert status == 200, f"multipart 上传返回 {status}: {payload}"
        assert len(payload.get("files", [])) == 2, f"应保存 2 个文件: {payload}"
        assert (self.work / "alpha.txt").read_bytes() == b"hello alpha", "文件内容不一致"

    def t_upload_multipart_dup(self):
        status, payload = self.upload_multipart([("alpha.txt", b"second", "text/plain")])
        assert status == 200, f"重名上传返回 {status}: {payload}"
        name = payload["files"][0]
        assert name != "alpha.txt", "同名文件被直接覆盖，应自动改名"
        assert (self.work / name).read_bytes() == b"second", "改名后的文件内容不一致"

    def t_upload_stream(self):
        self._stream_data = bytes(range(256)) * 400
        status, payload = self.upload_stream("beta.bin", self._stream_data)
        assert status == 200, f"流式上传返回 {status}: {payload}"
        assert (self.work / "beta.bin").read_bytes() == self._stream_data, "流式上传内容不一致"

    def t_list_after_upload(self):
        names = self.file_names()
        assert {"alpha.txt", "beta.bin", "notes.txt"} <= names, f"文件列表缺少文件: {names}"

    def t_download(self):
        status, headers, body = self.req("GET", "/download/beta.bin")
        assert status == 200, f"下载返回 {status}"
        assert body == self._stream_data, "下载内容与上传内容不一致"
        assert "attachment" in headers.get("content-disposition", ""), "下载缺少 attachment"

    def t_preview(self):
        status, headers, body = self.req("GET", "/preview/alpha.txt")
        assert status == 200, f"预览返回 {status}"
        assert body == b"hello alpha", "预览内容不一致"
        assert headers.get("x-content-type-options") == "nosniff", "预览缺少 nosniff"

    def t_preview_blocks_executable(self):
        target = self.work / "evil.html"
        target.write_text("<script>alert(1)</script>", encoding="utf-8")
        try:
            status, headers, _ = self.req("GET", "/preview/evil.html")
            assert status == 200, f"预览返回 {status}"
            assert headers.get("content-type", "").startswith("text/html"), \
                f"内容类型异常: {headers.get('content-type')}"
            assert "attachment" in headers.get("content-disposition", ""), \
                "可执行类型预览必须强制 attachment"
            assert headers.get("x-content-type-options") == "nosniff", "缺少 nosniff"
        finally:
            for _ in range(10):
                try:
                    target.unlink()
                    break
                except PermissionError:
                    time.sleep(0.1)

    def t_thumbnail(self):
        from PIL import Image
        Image.new("RGB", (64, 64), (10, 20, 30)).save(self.work / "shot.png")
        status, headers, body = self.req("GET", "/thumbnail/shot.png")
        assert status == 200, f"缩略图返回 {status}"
        assert headers.get("content-type", "").startswith("image/jpeg"), \
            f"缩略图类型异常: {headers.get('content-type')}"
        assert body[:2] == b"\xff\xd8", "缩略图不是合法 JPEG"

    def t_thumbnail_non_image(self):
        status, _, _ = self.req("GET", "/thumbnail/alpha.txt")
        assert status == 415, f"非图片应返回 415，实际 {status}"

    def t_view_mode(self):
        status, payload, _ = self.jreq("POST", "/api/view", {"view": "details"})
        assert status == 200 and payload.get("view") == "details", f"设置视图返回 {status}: {payload}"
        status, payload, _ = self.jreq("GET", "/api/view")
        assert payload.get("view") == "details", f"视图未持久化: {payload}"
        status, _, _ = self.jreq("POST", "/api/view", {"view": "bogus"})
        assert status == 400, f"非法视图应返回 400，实际 {status}"

    def t_chat(self):
        status, payload, _ = self.jreq("POST", "/api/chat", {"text": "smoke 你好"})
        assert status == 200, f"发纸条返回 {status}: {payload}"
        assert "saved_file" not in payload, f"纸条不应再落 .txt: {payload}"
        assert not any(n.startswith("纸条_") for n in self.file_names()), \
            "工作目录里出现了纸条 .txt 文件"

        status, payload, _ = self.jreq("GET", "/api/chat")
        assert status == 200, f"拉取聊天返回 {status}"
        assert any(m["text"] == "smoke 你好" for m in payload["messages"]), "聊天记录缺少刚发的纸条"
        assert payload["max_id"] >= 1, f"max_id 异常: {payload}"

        status, _, _ = self.jreq("POST", "/api/chat", {"text": "   "})
        assert status == 400, f"空白纸条应返回 400，实际 {status}"

        status, payload, _ = self.jreq("POST", "/api/chat", {"text": "x" * (33 * 1024)})
        assert status == 413, f"超长纸条应返回 413，实际 {status}: {payload}"

    def t_peer_info(self):
        """头像详情卡片：设备/主机的 IP、在线状态、消息条数可查，两端字段一致"""
        _, _, body = self.req("GET", "/")
        page = body.decode("utf-8", "ignore")
        for marker in ("peerModal", "openPeerCard", "/api/host_info"):
            assert marker in page, f"首页缺少设备详情卡片实现: {marker}"

        status, payload, _ = self.jreq("POST", "/api/chat", {"text": "peer smoke"})
        assert status == 200, f"准备消息失败 {status}: {payload}"

        status, payload, _ = self.jreq("GET", f"/api/device_info/{HOST}")
        assert status == 200, f"设备详情返回 {status}: {payload}"
        assert payload.get("kind") == "device" and payload.get("ip") == HOST, \
            f"设备详情字段异常: {payload}"
        assert payload.get("online") is True, f"当前请求方应显示在线: {payload}"
        assert payload.get("last_seen", 0) > 0, f"未记录最近活跃时间: {payload}"
        msgs = payload.get("messages")
        assert isinstance(msgs, int) and msgs >= 1, f"消息条数异常: {payload}"
        assert (payload.get("default_avatar") or "").startswith("/static/"), \
            f"默认头像地址异常: {payload}"
        assert payload.get("name") is not None, f"昵称字段缺失: {payload}"

        status, payload, _ = self.jreq("GET", "/api/host_info")
        assert status == 200, f"主机详情返回 {status}: {payload}"
        assert payload.get("kind") == "host" and payload.get("ip"), \
            f"主机详情字段异常: {payload}"
        assert payload.get("online") is True, f"主机应恒为在线: {payload}"
        assert isinstance(payload.get("messages"), int), f"主机消息条数异常: {payload}"

        status, payload, _ = self.jreq("GET", "/api/device_info/10.9.9.9")
        assert status == 200, f"陌生设备详情返回 {status}: {payload}"
        assert payload.get("online") is False, f"陌生设备不应在线: {payload}"
        assert payload.get("messages") == 0, f"陌生设备消息条数应为 0: {payload}"

    def t_delete(self):
        status, payload, _ = self.jreq("DELETE", "/files/notes.txt")
        assert status == 200, f"删除返回 {status}: {payload}"
        assert "notes.txt" not in self.file_names(), "删除后文件仍在列表中"

    def t_chat_file_message(self):
        """上传完成应自动生成带 file 字段的聊天消息，删除文件后该引用被标记失效"""
        status, payload, _ = self.jreq("GET", "/api/chat")
        assert status == 200, f"拉取聊天返回 {status}"
        files = [m["file"] for m in payload["messages"] if isinstance(m.get("file"), dict)]
        assert any(f["name"] == "beta.bin" and f.get("size") == len(self._stream_data) for f in files), \
            f"流式上传未生成文件消息: {files}"
        assert any(f["name"] == "alpha.txt" for f in files), f"multipart 上传未生成文件消息: {files}"
        notes = [f for f in files if f["name"] == "notes.txt"]
        assert notes and notes[0].get("deleted") is True, f"已删除文件的聊天引用未标记失效: {files}"

    def t_chat_incremental(self):
        """since_id 增量拉取；记录被清空时返回 reset 让网页端重拉全量"""
        status, payload, _ = self.jreq("GET", "/api/chat")
        max_id = payload["max_id"]
        rev = payload.get("revision")
        assert isinstance(rev, int), f"聊天接口缺少 revision 字段: {payload}"
        assert isinstance(payload.get("state_revision"), int), \
            f"聊天接口缺少 state_revision 字段，网页端无法感知删除/重试改写: {payload}"

        status, head, _ = self.jreq("GET", "/api/chat/head")
        assert status == 200, f"未读轻量接口返回 {status}"
        assert head.get("max_id") == max_id, f"未读轻量接口 max_id 不一致: {head} vs {max_id}"
        assert isinstance(head.get("state_revision"), int), f"未读轻量接口缺少 state_revision: {head}"

        status, payload, _ = self.jreq("GET", f"/api/chat?since_id={max_id}")
        assert payload["messages"] == [], f"无新消息时增量拉取应为空: {payload}"

        status, _, _ = self.jreq("POST", "/api/chat", {"text": "增量测试"})
        assert status == 200, f"发纸条返回 {status}"
        status, payload, _ = self.jreq("GET", f"/api/chat?since_id={max_id}")
        assert [m["text"] for m in payload["messages"]] == ["增量测试"], \
            f"增量拉取未精确返回新增消息: {payload}"

        self.czt.app_state.clear_chat()
        status, payload, _ = self.jreq("GET", f"/api/chat?since_id={max_id}")
        assert payload["reset"] is True, f"清空聊天后未返回 reset 标记: {payload}"
        assert payload["messages"] == [], f"清空后不应再返回历史消息: {payload}"
        assert payload["max_id"] == 0, f"清空后 id 未从 0 重新开始: {payload}"

    def t_chat_delete_message(self):
        """聊天记录可按 id 删除：内存与库里都不留，state_revision 递增让网页端重拉"""
        st = self.czt.app_state
        with st._chat_lock:
            first = st._append_chat("in", "组里第一条")
            second = st._append_chat("in", "组里第二条")
            middle = st._append_chat("out", "待删的中间消息")
            a = st._append_chat("out", "批次删除 A")
            b = st._append_chat("out", "批次删除 B")
        assert second["id"] > first["id"], "消息 id 未自增"

        rev_before = st.chat_state_revision
        assert st.delete_chat_message(middle["id"]) is True, "单条删除失败"
        assert st.chat_state_revision > rev_before, "删除后 state_revision 未递增"
        assert st.delete_chat_message(middle["id"]) is False, "重复删除应返回 False"

        status, payload, _ = self.jreq("GET", "/api/chat")
        assert status == 200, f"拉取聊天返回 {status}"
        assert all(m["id"] != middle["id"] for m in payload["messages"]), \
            "接口仍返回已删除的消息"
        assert any(m["id"] == first["id"] for m in payload["messages"]), "误删了其它消息"
        assert all(m["id"] != middle["id"] for m in st.chat_store.load_recent(200)), \
            "聊天库里仍残留已删除的消息"

        removed = st.delete_chat_messages([a["id"], b["id"]])
        assert removed == 2, f"整批删除返回 {removed}"
        assert all(m["id"] not in (a["id"], b["id"])
                   for m in st.chat_store.load_recent(200)), "整批删除后聊天库仍有残留"
        st.clear_chat()

    def t_chat_snapshot_isolated(self):
        """接口拿到的是快照：清理线程事后给 file 加 deleted，不能污染已返回的数据"""
        st = self.czt.app_state
        with st._chat_lock:
            entry = st._append_chat("in", "快照测试", {"name": "snap.bin", "size": 1})
        # chat_snapshot() 内部自己会加 _chat_lock，不能套在外层锁里调用
        snap = st.chat_snapshot()
        target = next(m for m in snap if m["id"] == entry["id"])
        with st._chat_lock:
            entry["file"]["deleted"] = True
        assert target["file"].get("deleted") is None, "快照与原始消息共享了 file 字典"
        st.clear_chat()

    def t_cache_clean(self):
        """超容量上限时从最旧的文件开始删并标记引用失效；上限为 0 时一个都不删"""
        import os
        cfg = self.czt.app_state.config
        old = (cfg.cache_limit_value, cfg.cache_limit_unit)
        try:
            cfg.cache_limit_unit = "GB"
            cfg.cache_limit_value = 100
            old_path = self.work / "old_cache.bin"
            old_path.write_bytes(b"old!")
            ts = time.time() - 2 * 3600
            os.utime(old_path, (ts, ts))
            self.czt.app_state.send_outgoing_chat("", {"name": "old_cache.bin", "size": 4})

            cfg.cache_limit_value = 0
            self.czt.app_state.clean_cache()
            assert old_path.exists(), "上限为 0 时不应删除任何缓存文件"

            cfg.cache_limit_unit = "MB"
            cfg.cache_limit_value = 1
            self.czt.app_state.clean_cache()
            assert not old_path.exists(), "超出容量上限后最旧的缓存文件未被清理"
            msgs = self.czt.app_state.chat_messages
            assert any(m.get("file", {}).get("name") == "old_cache.bin"
                       and m["file"].get("deleted") is True for m in msgs), \
                "被清理文件的聊天引用未标记失效"
            total = sum(p.stat().st_size for p in self.work.iterdir()
                        if p.is_file() and not p.name.startswith("."))
            assert total <= 1024 * 1024, f"缓存总量未降到上限内: {total}"
        finally:
            cfg.cache_limit_value, cfg.cache_limit_unit = old

    def t_chat_deleted_persist(self):
        """deleted 标记要能跨重启保留；工作目录里已不存在的文件引用要自愈标记失效"""
        st = self.czt.app_state
        st.clear_chat()
        st.send_outgoing_chat("", {"name": "persist.bin", "size": 4})
        st.mark_file_deleted("persist.bin")

        st._load_chat()
        persist = [m["file"] for m in st.chat_messages
                   if isinstance(m.get("file"), dict) and m["file"]["name"] == "persist.bin"]
        assert persist and persist[0].get("deleted") is True, f"重载后 deleted 标记丢失: {persist}"

        st.send_outgoing_chat("", {"name": "ghost.bin", "size": 4})
        st._heal_chat_file_refs()
        ghost = [m["file"] for m in st.chat_messages
                 if isinstance(m.get("file"), dict) and m["file"]["name"] == "ghost.bin"]
        assert ghost and ghost[0].get("deleted") is True, f"不存在的文件引用未被自愈标记: {ghost}"

    def t_chat_failure_record(self):
        """失败卡片：error/src 跨重启保留、不被自愈标成已删除、重试就地改写不新建条目"""
        st = self.czt.app_state
        st.clear_chat()
        entry = st.record_incoming_chat(
            "", {"name": "fail.bin", "size": 10, "error": "超过上限",
                 "src": str(self.tmp / "fail.bin")}, notify=False)
        st._heal_chat_file_refs()
        last = st.chat_messages[-1]
        assert not last["file"].get("deleted"), "失败条目不应被自愈标成已删除"
        assert last["file"].get("error") == "超过上限"

        st._load_chat()
        reloaded = st.chat_messages[-1]
        assert reloaded["file"].get("error") == "超过上限", f"error 字段未持久化: {reloaded}"
        assert reloaded["file"].get("src"), f"src 字段未持久化，重试会丢失原文件路径: {reloaded}"
        mid = reloaded["id"]

        assert st.replace_chat_file(mid, {"name": "fail_ok.bin", "size": 10}), \
            "replace_chat_file 未改写目标条目"
        fixed = st.chat_messages[-1]
        assert fixed["id"] == mid, "重试成功后不应新建条目"
        assert not fixed["file"].get("error"), "重试成功后仍残留失败标记"
        assert fixed["file"]["name"] == "fail_ok.bin", f"重试成功未换成实际落盘文件名: {fixed}"
        st.clear_chat()

    def t_config_migrate(self):
        """旧版自定义工作目录应被迁移回固定 work/，且只改指向、不搬文件"""
        import os
        legacy = self.tmp / "legacy_config.json"
        legacy.write_text(json.dumps({"save_directory": "E:/图片"}, ensure_ascii=False),
                          encoding="utf-8")
        cfg = self.czt.ConfigManager(str(legacy))
        default_dir = str(self.czt._config_dir() / "work")
        assert os.path.normcase(os.path.abspath(cfg.save_directory)) == \
            os.path.normcase(os.path.abspath(default_dir)), \
            f"旧工作目录未被迁移: {cfg.save_directory}"
        saved = json.loads(legacy.read_text(encoding="utf-8"))
        assert saved["save_directory"] == default_dir, f"迁移结果未落盘: {saved['save_directory']}"

    def t_config_migrate_cache_limit(self):
        """旧版「自动清理 + 保留时长 + MB 上限」折算成单一的容量上限；关闭自动清理折算成 0"""
        legacy = self.tmp / "legacy_cache.json"
        legacy.write_text(json.dumps({
            "cache_clean_enabled": True, "cache_clean_hours": 24, "cache_max_mb": 2048,
            "max_file_size_mb": 500, "save_text_as_file": True,
        }, ensure_ascii=False), encoding="utf-8")
        cfg = self.czt.ConfigManager(str(legacy))
        assert cfg.cache_limit_value == 2048 and cfg.cache_limit_unit == "MB", \
            f"旧容量上限未迁移: {cfg.cache_limit_value}{cfg.cache_limit_unit}"
        assert cfg.cache_limit_bytes == 2048 * 1024 ** 2, f"上限字节数换算错误: {cfg.cache_limit_bytes}"
        saved = json.loads(legacy.read_text(encoding="utf-8"))
        assert "cache_clean_hours" not in saved and "cache_max_mb" not in saved, \
            f"旧配置项未清理: {sorted(saved)}"
        assert "max_file_size_mb" not in saved, f"已并入缓存的单文件上限未清理: {sorted(saved)}"
        assert "save_text_as_file" not in saved, f"已移除的纸条落盘开关未清理: {sorted(saved)}"

        legacy.write_text(json.dumps({
            "cache_clean_enabled": False, "cache_clean_hours": 24, "cache_max_mb": 2048,
        }, ensure_ascii=False), encoding="utf-8")
        cfg = self.czt.ConfigManager(str(legacy))
        assert cfg.cache_limit_value == 0, f"关闭自动清理应折算为 0: {cfg.cache_limit_value}"
        assert cfg.cache_limit_bytes == 0, "上限为 0 时字节数应为 0（不清理）"

    def t_data_layout_migration(self):
        """旧布局（程序同级散落 config/chat.db/头像/work）应搬进 data/，
        work 里的文件必须物理搬走，重复执行不能二次搬运"""
        base = self.tmp / "legacy_base"
        data = base / "data"
        (base / "work").mkdir(parents=True)
        (base / "work" / "old.bin").write_bytes(b"legacy")
        (base / "config.json").write_text(
            json.dumps({"save_directory": str(base / "work")}, ensure_ascii=False),
            encoding="utf-8")
        (base / "devices.json").write_text("{}", encoding="utf-8")
        (base / "host_avatar.png").write_bytes(b"png")
        (base / "device_avatar_abc.png").write_bytes(b"png")
        (base / "chat.db").write_bytes(b"db")

        self.czt._migrate_legacy_layout(base, data)
        assert (data / "work" / "old.bin").exists(), "work 文件未物理搬进 data/work"
        assert (data / "config.json").exists() and not (base / "config.json").exists(), \
            "config.json 未迁移"
        assert (data / "devices.json").exists() and (data / "chat.db").exists(), \
            "设备或聊天数据未迁移"
        assert (data / "avatars" / "host_avatar.png").exists(), "本机头像未迁进 data/avatars"
        assert (data / "avatars" / "device_avatar_abc.png").exists(), \
            "设备头像未迁进 data/avatars"
        assert not (base / "work").exists(), "迁移后空的旧 work 目录应删除"

        self.czt._migrate_legacy_layout(base, data)
        assert (data / "work" / "old.bin").exists(), "重复迁移改动了已迁移数据"

        # 迁移已完成（data/config.json 存在）时，残留的空 work/ 也应被清理
        (base / "work").mkdir()
        self.czt._migrate_legacy_layout(base, data)
        assert not (base / "work").exists(), "迁移完成后残留的空 work 目录未被清理"

        # 非空 work/（例如迁移时文件被占用没搬走）不能删，避免误删用户文件
        (base / "work").mkdir()
        (base / "work" / "keep.bin").write_bytes(b"keep")
        self.czt._migrate_legacy_layout(base, data)
        assert (base / "work" / "keep.bin").exists(), "非空旧 work 目录被误删"

    def t_host_avatar_path_migration(self):
        """host_avatar 存绝对路径，图片搬进 data/avatars 后必须重写配置，否则设置页头像变空"""
        d = self.tmp / "avatar_migrate"
        (d / "avatars").mkdir(parents=True)
        (d / "avatars" / "host_avatar.png").write_bytes(b"png")
        cfg_path = d / "config.json"
        cfg_path.write_text(json.dumps(
            {"host_avatar": str(self.tmp / "gone" / "host_avatar.png")}), encoding="utf-8")
        cfg = self.czt.ConfigManager(str(cfg_path))
        assert Path(cfg.host_avatar) == d / "avatars" / "host_avatar.png", \
            f"头像路径未迁移: {cfg.host_avatar}"
        assert cfg.host_avatar_path() is not None, "迁移后头像文件应可读"

    def t_json_atomic_write(self):
        """配置整体覆盖写必须原子；聊天改为逐行落库，不再整份重写 chat_history.json"""
        cfg = self.czt.ConfigManager(str(self.tmp / "atomic_config.json"))
        cfg.save()
        path = self.tmp / "atomic_config.json"
        assert path.exists(), "配置未落盘"
        assert not path.with_name(path.name + ".tmp").exists(), "配置写盘留下了 .tmp 残留"
        assert isinstance(json.loads(path.read_text(encoding="utf-8")), dict), "配置落盘内容损坏"

        st = self.czt.app_state
        st.clear_chat()
        st.send_outgoing_chat("原子写测试")
        db = st.chat_store.path
        assert db.exists(), "聊天库未创建"
        with sqlite3.connect(str(db)) as conn:
            rows = conn.execute("SELECT text FROM messages ORDER BY id").fetchall()
        assert [r[0] for r in rows] == ["原子写测试"], f"聊天库内容不符: {rows}"
        assert not st._chat_file().exists(), "迁移后不应再写 chat_history.json"

        st.clear_chat()
        with sqlite3.connect(str(db)) as conn:
            left = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        assert left == 0, f"清空聊天未清库: 剩余 {left} 行"

    def t_chat_json_migration(self):
        """旧 chat_history.json 启动时导入 chat.db，成功后改名留档、不重复导入"""
        d = self.tmp / "migrate_chat"
        d.mkdir()
        legacy = d / "chat_history.json"
        legacy.write_text(json.dumps([
            {"direction": "in", "text": "旧消息一", "time": "2026-01-01 10:00:00",
             "sender": "1.2.3.4"},
            {"direction": "out", "text": "", "time": "2026-01-01 10:00:01",
             "file": {"name": "old.bin", "size": 8, "deleted": True, "batch": "b1"}},
        ], ensure_ascii=False), encoding="utf-8")

        old_env = os.environ.get("CZT_CONFIG_DIR")
        os.environ["CZT_CONFIG_DIR"] = str(d)
        try:
            st = self.czt.AppState()
        finally:
            if old_env is None:
                os.environ.pop("CZT_CONFIG_DIR", None)
            else:
                os.environ["CZT_CONFIG_DIR"] = old_env

        assert len(st.chat_messages) == 2, f"旧记录未导入: {st.chat_messages}"
        assert st.chat_messages[0]["text"] == "旧消息一", st.chat_messages
        file_info = st.chat_messages[1]["file"]
        assert file_info["name"] == "old.bin" and file_info.get("deleted") is True \
            and file_info.get("batch") == "b1", f"旧文件字段未完整导入: {file_info}"
        assert st._next_chat_id == 3, f"导入后 id 未续上: {st._next_chat_id}"
        assert (d / "chat.db").exists(), "迁移后未生成 chat.db"
        assert not legacy.exists(), "导入成功后旧 JSON 未改名"
        assert (d / "chat_history.imported.json").exists(), "旧 JSON 留档缺失"

        st._load_chat()
        assert len(st.chat_messages) == 2, f"重复加载导致记录变化: {st.chat_messages}"

    def t_chat_db_corrupt_recovery(self):
        """chat.db 不是合法库时备份为 chat.corrupt.db 并重建，不能让程序起不来"""
        d = self.tmp / "corrupt_db"
        d.mkdir()
        (d / "chat.db").write_bytes(b"not a sqlite database" * 32)
        store = self.czt.ChatStore(d)
        assert (d / "chat.corrupt.db").exists(), "损坏的聊天库未留档"
        assert store.count() == 0, f"重建后的聊天库应为空: {store.count()}"
        mid = store.append("in", "重建后仍可写入", "2026-01-01 00:00:00", "", None)
        assert mid >= 1, "重建后的聊天库无法写入"
        assert store.count() == 1, f"写入后条数不符: {store.count()}"
        store.close()

    def t_pending_update_marker(self):
        """待应用更新标记：原子写可读回，过期 / 版本不够新 / 损坏时自动清理，
        清理程序目录时不能误删待应用的新包"""
        d = self.tmp / "pending_update"
        d.mkdir()
        app_dir = d / "app"
        app_dir.mkdir()
        new_exe = app_dir / "__update_new__chuanzhitiao_9.9.9.exe"
        new_exe.write_bytes(b"MZ" + b"\0" * 64)
        stale_old = app_dir / "__update_old__chuanzhitiao.exe"
        stale_old.write_bytes(b"old")

        old_env = os.environ.get("CZT_CONFIG_DIR")
        os.environ["CZT_CONFIG_DIR"] = str(d)
        try:
            czt = self.czt
            assert czt._update_version_token({"name": "chuanzhitiao.exe"}, {"tag_name": "v9.9.9"}) == "v9.9.9", \
                "安装包名不含版本号时应回退到发布 tag"
            assert czt._update_version_token({"name": "chuanzhitiao-v9.9.9.exe"}, {"tag_name": "v1.0.0"}) == "chuanzhitiao-v9.9.9.exe", \
                "安装包名自带版本号时应优先用文件名"
            assert czt._update_version_token({"name": "chuanzhitiao.exe"}) == "", \
                "文件名与发布信息都无法解析版本时应返回空串"
            assert czt._save_pending_update(str(new_exe), new_exe.name, "", 66), "写入待应用标记失败"
            pending = czt._load_pending_update()
            assert pending and pending["exe"] == str(new_exe), f"读取标记不符: {pending}"
            assert pending["version"] == new_exe.name, f"版本号未按原样保存: {pending}"

            czt._cleanup_stale_update_files(str(app_dir), keep=pending["exe"])
            assert new_exe.exists(), "清理遗留文件时误删了待应用的新包"
            assert not stale_old.exists(), "遗留的 __update_old__ 未被清理"

            assert not czt._save_pending_update(str(new_exe), "not-a-version", "", 66), \
                "无法解析的版本号不应写入标记"

            marker = czt._pending_update_path()
            marker.write_text(json.dumps({
                "exe": str(new_exe), "version": "0.0.1", "sha256": "", "size": 66,
                "created_at": time.time(),
            }), encoding="utf-8")
            assert czt._load_pending_update() is None, "版本不比当前新的标记应被丢弃"
            assert not marker.exists() and not new_exe.exists(), "无效标记应连同新包一起清理"

            new_exe.write_bytes(b"MZ" + b"\0" * 64)
            marker.write_text(json.dumps({
                "exe": str(new_exe), "version": "9.9.9", "sha256": "", "size": 66,
                "created_at": time.time() - 30 * 24 * 3600,
            }), encoding="utf-8")
            assert czt._load_pending_update() is None, "过期标记应被丢弃"
            assert not new_exe.exists(), "过期标记应连同新包一起清理"

            marker.write_text("{ 半截数据", encoding="utf-8")
            assert czt._load_pending_update() is None, "损坏的标记应返回 None"
            assert not marker.exists(), "损坏的标记未被清理"
        finally:
            if old_env is None:
                os.environ.pop("CZT_CONFIG_DIR", None)
            else:
                os.environ["CZT_CONFIG_DIR"] = old_env

    def t_corrupt_json_backup(self):
        """JSON 解析失败时原文件改名留档，否则下一次保存会把它静默覆盖成默认值"""
        bad_cfg = self.tmp / "corrupt_config.json"
        bad_cfg.write_text("{ 这不是 JSON", encoding="utf-8")
        self.czt.ConfigManager(str(bad_cfg))
        assert (self.tmp / "corrupt_config.corrupt.json").exists(), "损坏的配置文件未被备份"
        assert not bad_cfg.exists(), "损坏的配置文件未被移走"

        st = self.czt.app_state
        st.clear_chat()
        chat_file = st._chat_file()
        chat_file.write_text("{ 半截数据", encoding="utf-8")
        st._load_chat()
        assert chat_file.with_name("chat_history.corrupt.json").exists(), "损坏的聊天记录未被备份"
        assert st.chat_messages == [], "损坏的聊天记录应回退为空"
        assert st._next_chat_id == 1, "损坏的聊天记录回退后消息 id 未重置"

    def t_traversal(self):
        status, _, _ = self.jreq("DELETE", "/files/..%2Fconfig.json")
        assert status in (403, 404), f"删除路径穿越应被拒绝，实际 {status}"
        status, _, _ = self.req("GET", "/download/%2e%2e%2fconfig.json")
        assert status in (403, 404), f"下载路径穿越应被拒绝，实际 {status}"

    def t_too_large_stream(self):
        cfg = self.czt.app_state.config
        old = (cfg.cache_limit_value, cfg.cache_limit_unit)
        cfg.cache_limit_unit = "MB"
        cfg.cache_limit_value = 1
        try:
            big = b"x" * (2 * 1024 * 1024)
            status, _, body = self.req(
                "POST", f"/upload?filename=big.bin&size={len(big)}", big,
                {"Content-Type": "application/octet-stream"})
            assert status == 413, f"超限上传应返回 413，实际 {status}"
            assert not (self.work / "big.bin").exists(), "超限文件未被清理"
            payload = json.loads(body)
            assert payload.get("chat_id"), f"超限响应缺少 chat_id，网页端无法绑定重试: {payload}"
            msgs = self.czt.app_state.chat_messages
            assert any(m["file"].get("name") == "big.bin" and m["file"].get("error") == "超过上限"
                       for m in msgs if isinstance(m.get("file"), dict)), \
                f"超限上传未在聊天里留下失败卡片: {msgs}"
        finally:
            cfg.cache_limit_value, cfg.cache_limit_unit = old

    def t_too_large_multipart(self):
        cfg = self.czt.app_state.config
        old = (cfg.cache_limit_value, cfg.cache_limit_unit)
        cfg.cache_limit_unit = "MB"
        cfg.cache_limit_value = 1
        try:
            status, payload = self.upload_multipart(
                [("big2.bin", b"y" * (2 * 1024 * 1024), "application/octet-stream")])
            assert status == 413, f"multipart 超限应返回 413，实际 {status}: {payload}"
            assert not (self.work / "big2.bin").exists(), "超限文件未被清理"
        finally:
            cfg.cache_limit_value, cfg.cache_limit_unit = old

    def t_max_file_follows_cache(self):
        """单文件上限必须恒等于缓存上限，为 0 时退回 100GB 兜底，不能出现 0 字节上限"""
        cfg = self.czt.app_state.config
        old = (cfg.cache_limit_value, cfg.cache_limit_unit)
        try:
            cfg.cache_limit_unit = "GB"
            cfg.cache_limit_value = 3
            assert self.czt.app_state.max_file_size_bytes == 3 * 1024 ** 3, \
                f"单文件上限未跟随缓存上限: {self.czt.app_state.max_file_size_bytes}"
            cfg.cache_limit_value = 0
            limit = self.czt.app_state.max_file_size_bytes
            assert limit == self.czt.CACHE_LIMIT_MAX_BYTES, f"上限为 0 时兜底值异常: {limit}"
            assert limit > 0, "上限为 0 时不能出现 0 字节上限，否则所有上传都会被拒"
        finally:
            cfg.cache_limit_value, cfg.cache_limit_unit = old

    def t_download_all(self):
        status, _, body = self.req("GET", "/download_all")
        assert status == 200, f"打包下载返回 {status}"
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            names = set(zf.namelist())
        assert {"alpha.txt", "beta.bin"} <= names, f"压缩包内容异常: {names}"

    def t_batch_tagging(self):
        """一次多选上传共享批次号：列表带 batch、按批打包只含本批、聊天消息带 batch"""
        batch = "smoke-batch-1"
        for name, data in (("batch_a.txt", b"aa"), ("batch_b.txt", b"bb")):
            status, payload = self.upload_stream(name, data, batch)
            assert status == 200, f"带批次上传失败: {status} {payload}"

        status, payload, _ = self.jreq("GET", "/api/files")
        by_name = {f["name"]: f for f in payload["files"]}
        assert by_name["batch_a.txt"]["batch"] == batch, f"列表未带批次: {by_name['batch_a.txt']}"
        assert by_name["batch_b.txt"]["batch"] == batch, f"列表未带批次: {by_name['batch_b.txt']}"
        assert not by_name["alpha.txt"].get("batch"), f"无批次文件不应带批次: {by_name['alpha.txt']}"

        status, _, body = self.req("GET", f"/download_all?batch={batch}")
        assert status == 200, f"按批打包返回 {status}"
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            names = set(zf.namelist())
        assert names == {"batch_a.txt", "batch_b.txt"}, f"按批打包混入了其他文件: {names}"

        status, _, body = self.req("GET", "/download_all?batch=__legacy__")
        assert status == 200, f"历史文件打包返回 {status}"
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            names = set(zf.namelist())
        assert "alpha.txt" in names and "batch_a.txt" not in names, f"历史打包内容异常: {names}"

        chat_files = [m["file"] for m in self.czt.app_state.chat_messages
                      if isinstance(m.get("file"), dict)]
        tagged = [f for f in chat_files if f.get("batch") == batch]
        assert len(tagged) == 2, f"聊天消息未带批次号: {chat_files}"

    def t_upload_atomic(self):
        """上传进行中，半成品不应出现在文件列表（应写 .part 再原子改名）"""
        total = 4 * 1024 * 1024
        chunk = 256 * 1024
        conn = socket.create_connection((HOST, self.port), timeout=30)
        try:
            head = (
                f"POST /upload?filename=slow.bin&size={total} HTTP/1.1\r\n"
                f"Host: {HOST}:{self.port}\r\n"
                "Content-Type: application/octet-stream\r\n"
                f"Content-Length: {total}\r\n"
                "Connection: close\r\n\r\n"
            )
            conn.sendall(head.encode())
            conn.sendall(b"z" * chunk)
            time.sleep(0.8)

            names = self.file_names()
            assert "slow.bin" not in names, "上传中的半成品已出现在文件列表（应改为 .part + 原子重命名）"

            sent = chunk
            while sent < total:
                size = min(chunk, total - sent)
                conn.sendall(b"z" * size)
                sent += size

            conn.settimeout(30)
            raw = b""
            while True:
                data = conn.recv(65536)
                if not data:
                    break
                raw += data
            assert b"200" in raw.split(b"\r\n")[0], f"补完上传后未返回 200: {raw[:80]}"
        finally:
            conn.close()
        assert (self.work / "slow.bin").stat().st_size == total, "上传完成后文件大小不一致"
        assert not self.part_files(), f"上传完成后仍残留临时文件: {self.part_files()}"

    def t_upload_abort(self):
        """上传中途断开，不应留下任何文件（包括半成品和临时文件）"""
        conn = socket.create_connection((HOST, self.port), timeout=30)
        try:
            head = (
                f"POST /upload?filename=aborted.bin&size={1024 * 1024} HTTP/1.1\r\n"
                f"Host: {HOST}:{self.port}\r\n"
                "Content-Type: application/octet-stream\r\n"
                f"Content-Length: {1024 * 1024}\r\n"
                "Connection: close\r\n\r\n"
            )
            conn.sendall(head.encode())
            conn.sendall(b"q" * 1024)
        finally:
            conn.close()
        time.sleep(0.6)
        assert "aborted.bin" not in self.file_names(), "中断的上传留下了最终文件"
        assert not self.part_files(), f"中断的上传留下临时文件: {self.part_files()}"

    def t_upload_concurrent_same_name(self):
        """两台设备同时传同名文件，应各自拿到不同文件名，内容都不丢失"""
        results = {}

        def worker(tag):
            try:
                results[tag] = self.upload_stream("race.bin", tag.encode() * 100)
            except Exception as e:
                results[tag] = ("error", str(e))

        threads = [threading.Thread(target=worker, args=(t,)) for t in ("a", "b", "c")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        names = set()
        for tag in ("a", "b", "c"):
            status, payload = results[tag]
            assert status == 200, f"并发上传 {tag} 返回 {status}: {payload}"
            name = payload["files"][0]
            assert name not in names, f"并发上传出现同名文件 {name}，说明发生了覆盖"
            names.add(name)
            assert (self.work / name).read_bytes() == tag.encode() * 100, f"{name} 内容被其他上传污染"

    def part_files(self):
        return [p.name for p in self.work.iterdir() if p.name.endswith(".part")]

    def t_shutdown(self):
        self.czt.app_state.server = self.server
        status, payload, _ = self.jreq("POST", "/shutdown")
        assert status == 200, f"/shutdown 返回 {status}: {payload}"
        self.thread.join(timeout=15)
        assert not self.thread.is_alive(), "调用 /shutdown 后服务未在 15 秒内退出"

    def t_port_fallback(self):
        """固定端口被占用时应向后顺延，而不是直接启动失败"""
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            blocker.bind(("0.0.0.0", 0))
            blocker.listen(1)
            wanted = blocker.getsockname()[1]
            port, sock, err = self.czt.open_listen_socket(wanted)
            assert sock is not None, f"端口顺延失败: {err}"
            assert port > wanted, f"顺延方向错误: 请求 {wanted} 却返回 {port}"
            self.czt.close_listen_socket(sock)
            self.czt.close_listen_socket(sock)
        finally:
            blocker.close()

    def t_socket_handoff(self):
        """已绑定的 socket 交给 uvicorn 直接监听，避免探测与监听之间被抢占"""
        import uvicorn

        port, sock, err = self.czt.open_listen_socket(None)
        assert sock is not None, f"获取监听 socket 失败: {err}"
        config = uvicorn.Config(
            self.czt.app, host=HOST, port=port,
            log_level="warning", access_log=False,
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, name="smoke-handoff", daemon=True)
        thread.start()
        try:
            deadline = time.time() + 20
            while time.time() < deadline and not server.started:
                if not thread.is_alive():
                    raise AssertionError("uvicorn 使用外部 socket 启动失败（线程已退出）")
                time.sleep(0.05)
            assert server.started, "uvicorn 使用外部 socket 启动超时（20 秒）"
            conn = http.client.HTTPConnection(HOST, port, timeout=10)
            try:
                conn.request("GET", "/api/status")
                resp = conn.getresponse()
                body = resp.read()
                assert resp.status == 200, f"外部 socket 服务返回 {resp.status}"
                assert body, "外部 socket 服务返回空响应"
            finally:
                conn.close()
        finally:
            server.should_exit = True
            thread.join(timeout=15)

    def t_poll_interval(self):
        """网页端轮询间隔由配置注入，占位符必须被替换，越界值不得写入"""
        status, _, body = self.req("GET", "/")
        assert status == 200
        text = body.decode("utf-8", "ignore")
        assert "__CHAT_POLL_MS__" not in text, "首页轮询间隔占位符未被替换"
        expected_ms = self.czt.app_state.config.chat_poll_interval_sec * 1000
        assert f"const CHAT_POLL_MS = {expected_ms};" in text, \
            f"首页注入的轮询间隔不是 {expected_ms}ms"

        old = self.czt.app_state.config.chat_poll_interval_sec
        try:
            self.czt.app_state.config.chat_poll_interval_sec = 5
            _, _, body = self.req("GET", "/")
            assert "const CHAT_POLL_MS = 5000;" in body.decode("utf-8", "ignore"), \
                "修改间隔后首页未同步"
            self.czt.app_state.config.chat_poll_interval_sec = 999
            assert self.czt.app_state.config.chat_poll_interval_sec == 5, "越界间隔值被接受"
        finally:
            self.czt.app_state.config.chat_poll_interval_sec = old

    def t_device_profile(self):
        """设备昵称/头像按来源 IP 固化：读写、超长截断、非法图片拒绝、超限拒绝、清除"""
        from PIL import Image

        status, payload, _ = self.jreq("GET", "/api/device_profile")
        assert status == 200, f"GET /api/device_profile 返回 {status}"
        assert payload["self_ip"] == HOST, f"self_ip 异常: {payload}"
        assert payload["self"]["avatar"] is False and not payload["self"]["avatar_url"], \
            f"初始资料应为空: {payload}"
        default_avatar = payload["self"]["default_avatar"]
        assert default_avatar.startswith("/static/avatars/"), f"默认头像地址异常: {payload}"

        status, payload, _ = self.jreq("POST", "/api/device_profile", {"name": "昵" * 30})
        assert status == 200, f"保存昵称返回 {status}: {payload}"
        assert payload["profile"]["self"]["name"] == "昵" * 20, "昵称未截断到 20 字"
        assert self.czt.app_state.devices.name(HOST) == "昵" * 20, "主机端未同步昵称"
        assert (self.tmp / "devices.json").exists(), "devices.json 未落盘"

        status, _, body = self.req("GET", "/")
        text = body.decode("utf-8", "ignore")
        assert "__DEVICE_PROFILE__" not in text, "首页设备资料占位符未被替换"
        assert "昵" * 20 in text, "首页未注入设备昵称"

        buf = io.BytesIO()
        Image.new("RGB", (64, 64), (200, 40, 40)).save(buf, "PNG")
        status, _, raw = self.req("POST", "/api/device_avatar", buf.getvalue(),
                                  {"Content-Type": "application/octet-stream"})
        assert status == 200, f"上传头像返回 {status}: {raw}"
        profile = json.loads(raw)["profile"]["self"]
        assert profile["avatar"] is True and profile["avatar_url"].startswith("/api/device_avatar/"), \
            f"头像地址异常: {profile}"
        avatar_file = self.czt.app_state.devices.avatar_path(HOST)
        assert avatar_file is not None and avatar_file.parent.name == "avatars", \
            f"设备头像未落在 avatars/ 子目录: {avatar_file}"
        status, hdrs, data = self.req("GET", profile["avatar_url"])
        assert status == 200 and hdrs.get("content-type", "").startswith("image/png"), \
            f"头像读取失败: {status} {hdrs.get('content-type')}"
        with Image.open(io.BytesIO(data)) as im:
            assert im.size == (256, 256), f"头像未归一化到 256×256: {im.size}"

        status, hdrs, data = self.req("GET", default_avatar)
        assert status == 200 and hdrs.get("content-type", "").startswith("image/png"), \
            f"默认头像素材不可读: {status} {hdrs.get('content-type')}"
        with Image.open(io.BytesIO(data)) as im:
            assert im.size == (128, 128), f"默认头像素材尺寸异常: {im.size}"

        status, _, _ = self.req("POST", "/api/device_avatar", b"not an image",
                                {"Content-Type": "application/octet-stream"})
        assert status == 400, f"非图片数据应返回 400，实际 {status}"

        status, _, _ = self.req("POST", "/api/device_avatar",
                                b"\x89PNG\r\n\x1a\n" + b"0" * (2 * 1024 * 1024),
                                {"Content-Type": "application/octet-stream"})
        assert status == 413, f"超过 2MB 应返回 413，实际 {status}"

        status, payload, _ = self.jreq("DELETE", "/api/device_avatar")
        assert status == 200, f"清除头像返回 {status}: {payload}"
        assert payload["profile"]["self"]["avatar"] is False, f"清除后仍标记有头像: {payload}"
        assert self.czt.app_state.devices.avatar_path(HOST) is None, "头像文件未删除"

        status, payload, _ = self.jreq("POST", "/api/device_profile", {"name": ""})
        assert payload["profile"]["self"]["name"] == "", f"昵称未清空: {payload}"
        assert self.czt.app_state.devices.entries() == {}, f"清空后设备资料应被移除: {payload}"

    def t_device_avatar_style(self):
        """设备可选默认动物与底色（网页端与桌面端共用 devices.json），非法值被拒且选样式会清掉自定义图片"""
        from PIL import Image

        _, _, body = self.req("GET", "/")
        text = body.decode("utf-8", "ignore")
        for marker in ("profileArt", "profileColors", "pickProfileArt", "pickProfileColor",
                       "AVATAR_ART_FILES", "styleDirty"):
            assert marker in text, f"首页缺少设备头像样式实现: {marker}"

        status, payload, _ = self.jreq(
            "POST", "/api/device_profile",
            {"name": "样式", "style": {"preset": "panda.png", "bg": "#F6BD16"}})
        assert status == 200, f"保存样式返回 {status}: {payload}"
        profile = payload["profile"]["self"]
        assert profile["default_avatar"] == "/static/avatars/panda.png", \
            f"默认动物未生效: {profile}"
        assert profile["default_avatar_bg"] == "#F6BD16", f"底色未生效: {profile}"
        assert profile["preset"] == "panda.png" and profile["bg"] == "#F6BD16", \
            f"回传未带原始选择: {profile}"
        assert self.czt.app_state.devices.style(HOST) == ("panda.png", "#F6BD16"), \
            "桌面端未同步设备样式"

        buf = io.BytesIO()
        Image.new("RGB", (64, 64), (40, 120, 200)).save(buf, "PNG")
        status, _, _ = self.req("POST", "/api/device_avatar", buf.getvalue(),
                                {"Content-Type": "application/octet-stream"})
        assert status == 200, f"上传头像返回 {status}"

        status, payload, _ = self.jreq(
            "POST", "/api/device_profile",
            {"name": "样式", "style": {"preset": "dog.png", "bg": "#5B8FF9"}})
        assert status == 200, f"切换样式返回 {status}: {payload}"
        profile = payload["profile"]["self"]
        assert profile["avatar"] is False, f"选默认头像后应清掉自定义图片: {profile}"
        assert self.czt.app_state.devices.avatar_path(HOST) is None, "自定义头像文件未删除"
        assert profile["default_avatar"] == "/static/avatars/dog.png", f"动物未切换: {profile}"

        status, payload, _ = self.jreq(
            "POST", "/api/device_profile",
            {"name": "样式", "style": {"preset": "../../evil.png", "bg": "red"}})
        assert status == 200, f"非法样式返回 {status}: {payload}"
        profile = payload["profile"]["self"]
        assert profile["preset"] == "" and profile["bg"] == "", "非法 preset / 底色未被拒绝"
        assert ".." not in profile["default_avatar"], f"非法 preset 影响默认头像地址: {profile}"

        status, payload, _ = self.jreq("POST", "/api/device_profile", {"name": ""})
        assert payload["profile"]["self"]["name"] == "", f"昵称未清空: {payload}"
        assert self.czt.app_state.devices.entries() == {}, f"恢复默认后设备资料应被移除: {payload}"

    def t_host_avatar_preset(self):
        """主机默认头像的动物与底色可自选，且必须同步到网页端；非法 preset 不能穿越路径"""
        cfg = self.czt.app_state.config
        old_preset, old_bg = cfg.host_avatar_preset, cfg.host_avatar_bg
        try:
            cfg.host_avatar_preset = "panda.png"
            cfg.host_avatar_bg = "#F6BD16"
            status, payload, _ = self.jreq("GET", "/api/host_profile")
            assert status == 200, f"GET /api/host_profile 返回 {status}"
            assert payload["default_avatar"] == "/static/avatars/panda.png", \
                f"默认头像未跟随 preset: {payload}"
            assert payload["default_avatar_bg"] == "#F6BD16", f"默认头像底色未同步: {payload}"

            status, hdrs, _ = self.req("GET", payload["default_avatar"])
            assert status == 200 and hdrs.get("content-type", "").startswith("image/png"), \
                f"preset 素材不可读: {status} {hdrs.get('content-type')}"

            status, _, body = self.req("GET", "/")
            text = body.decode("utf-8", "ignore")
            assert "__HOST_PROFILE__" not in text, "首页主机资料占位符未被替换"
            assert "panda.png" in text and "#F6BD16" in text, "首页未注入主机默认头像设置"

            cfg.host_avatar_preset = "../../evil.png"
            cfg.host_avatar_bg = "red"
            assert cfg.host_avatar_preset == "" and cfg.host_avatar_bg == "", \
                "非法 preset / 底色未被拒绝"
            status, payload, _ = self.jreq("GET", "/api/host_profile")
            assert payload["default_avatar"].startswith("/static/avatars/") \
                and ".." not in payload["default_avatar"], \
                f"非法 preset 影响默认头像地址: {payload}"
        finally:
            cfg.host_avatar_preset = old_preset
            cfg.host_avatar_bg = old_bg

    # ---------------- 运行 ----------------

    def check(self, name, fn, known_issue=False):
        try:
            fn()
        except AssertionError as e:
            msg = str(e) or "断言失败"
            self.results.append((name, False, msg, known_issue))
            print(f"[{'KNOWN' if known_issue else 'FAIL'}] {name}: {msg}")
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            self.results.append((name, False, msg, known_issue))
            print(f"[FAIL] {name}: {msg}")
        else:
            self.results.append((name, True, "", known_issue))
            print(f"[PASS] {name}")

    def run(self) -> int:
        print(f"[INFO] 项目根目录: {REPO_ROOT}")
        self._snapshot_repo_files()
        try:
            self._setup()
            self._restore_repo_files()

            self._start_server()
            print(f"[INFO] 服务已启动: http://{HOST}:{self.port}（工作目录 {self.work}）")

            self.check("首页可访问", self.t_index)
            self.check("首页不依赖外网", self.t_index_offline)
            self.check("网页轮询间隔可配置", self.t_poll_interval)
            self.check("设备资料读写", self.t_device_profile)
            self.check("设备默认头像可选动物与底色", self.t_device_avatar_style)
            self.check("主机默认头像可选动物与底色", self.t_host_avatar_preset)
            self.check("网页聊天页交互", self.t_index_chat_features)
            self.check("本地 pdf.js 资源", self.t_static_pdfjs)
            self.check("可添加到主屏幕(manifest)", self.t_pwa_manifest)
            self.check("服务状态接口", self.t_status)
            self.check("日志落盘与滚动", self.t_log_file)
            self.check("初始文件列表为空", self.t_files_empty)
            self.check("multipart 批量上传", self.t_upload_multipart)
            self.check("同名文件自动改名", self.t_upload_multipart_dup)
            self.check("流式(octet-stream)上传", self.t_upload_stream)
            self.check("上传后文件列表", self.t_list_after_upload)
            self.check("单文件下载", self.t_download)
            self.check("文件预览", self.t_preview)
            self.check("可执行类型预览强制下载", self.t_preview_blocks_executable)
            self.check("图片缩略图", self.t_thumbnail)
            self.check("非图片缩略图拒绝", self.t_thumbnail_non_image)
            self.check("视图模式读写", self.t_view_mode)
            self.check("纸条收发与落盘", self.t_chat)
            self.check("设备详情卡片接口", self.t_peer_info)
            self.check("删除文件", self.t_delete)
            self.check("聊天附件消息", self.t_chat_file_message)
            self.check("聊天增量拉取", self.t_chat_incremental)
            self.check("聊天消息删除", self.t_chat_delete_message)
            self.check("聊天快照与原始数据隔离", self.t_chat_snapshot_isolated)
            self.check("路径穿越防护", self.t_traversal)
            self.check("流式上传超限拒绝", self.t_too_large_stream)
            self.check("multipart 上传超限拒绝", self.t_too_large_multipart)
            self.check("打包下载", self.t_download_all)
            self.check("批次标记与按批打包", self.t_batch_tagging)
            self.check("上传中不暴露半成品（原子落盘）", self.t_upload_atomic)
            self.check("中断上传不留垃圾", self.t_upload_abort)
            self.check("并发同名上传不覆盖", self.t_upload_concurrent_same_name)
            self.check("端口被占用自动顺延", self.t_port_fallback)
            self.check("已绑定 socket 直接交给 uvicorn", self.t_socket_handoff)
            self.check("缓存容量清理", self.t_cache_clean)
            self.check("聊天引用失效标记跨重启保留", self.t_chat_deleted_persist)
            self.check("失败卡片持久化与重试改写", self.t_chat_failure_record)
            self.check("旧工作目录配置迁移", self.t_config_migrate)
            self.check("旧缓存清理配置迁移", self.t_config_migrate_cache_limit)
            self.check("运行时数据迁移到 data/", self.t_data_layout_migration)
            self.check("本机头像路径迁移", self.t_host_avatar_path_migration)
            self.check("配置原子写与聊天落库", self.t_json_atomic_write)
            self.check("旧聊天记录迁移到 SQLite", self.t_chat_json_migration)
            self.check("损坏的聊天库自动重建", self.t_chat_db_corrupt_recovery)
            self.check("损坏 JSON 备份留档", self.t_corrupt_json_backup)
            self.check("待应用更新标记读写与清理", self.t_pending_update_marker)
            self.check("单文件上限跟随缓存上限", self.t_max_file_follows_cache)
            self.check("关闭服务接口", self.t_shutdown)
        finally:
            self._restore_repo_files()
            self._teardown()

        passed = sum(1 for r in self.results if r[1])
        failed = [r for r in self.results if not r[1] and not r[3]]
        known = [r for r in self.results if not r[1] and r[3]]

        print("\n" + "=" * 56)
        print(f"通过 {passed} / {len(self.results)}"
              f"，失败 {len(failed)}，已知问题 {len(known)}")
        if failed:
            print("失败项:")
            for name, _, msg, _ in failed:
                print(f"  - {name}: {msg}")
        if known:
            print("已知问题（不计入失败）:")
            for name, _, msg, _ in known:
                print(f"  - {name}: {msg}")
        print("=" * 56)

        return 0 if not failed else 1


def main():
    parser = argparse.ArgumentParser(description="传纸条 · 接口冒烟测试")
    parser.add_argument("--keep", action="store_true", help="保留临时工作目录，便于排查")
    parser.add_argument("--verbose", action="store_true", help="输出服务端日志")
    args = parser.parse_args()
    return SmokeTest(keep=args.keep, verbose=args.verbose).run()


if __name__ == "__main__":
    sys.exit(main())