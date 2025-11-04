import sys
import os
import socket
import threading
import json
import qrcode
from PyQt5.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, 
                             QPushButton, QLabel, QFileDialog, QTextEdit, QLineEdit, 
                             QGroupBox, QFormLayout, QMessageBox, QProgressBar, QCheckBox)
from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QPixmap, QDragEnterEvent, QDropEvent
import io
import tempfile
import shutil

from flask import Flask, request, send_file, jsonify
import uuid

from cryptography.fernet import Fernet

# HTML模板定义
MAIN_HTML_TEMPLATE = '''<!DOCTYPE html>
<html>
<head>
    <title>文件传输</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body {
            font-family: Arial, sans-serif;
            max-width: 600px;
            margin: 0 auto;
            padding: 20px;
        }
        .file-input-container {
            margin: 20px 0;
        }
        input[type="file"] {
            margin: 10px 0;
            padding: 10px;
            border: 1px solid #ddd;
            border-radius: 4px;
            width: 100%;
            box-sizing: border-box;
        }
        input[type="submit"] {
            background-color: #4CAF50;
            color: white;
            padding: 12px 20px;
            border: none;
            border-radius: 4px;
            cursor: pointer;
            width: 100%;
            font-size: 16px;
            margin: 5px 0;
        }
        input[type="submit"]:hover {
            background-color: #45a049;
        }
        input[type="submit"]:disabled {
            background-color: #cccccc;
            cursor: not-allowed;
        }
        .info {
            background-color: #e7f3ff;
            border-left: 6px solid #2196F3;
            padding: 10px;
            margin: 20px 0;
        }
        .warning {
            background-color: #fff3cd;
            border-left: 6px solid #ffc107;
            padding: 10px;
            margin: 20px 0;
        }
        .error {
            background-color: #f8d7da;
            border-left: 6px solid #dc3545;
            padding: 10px;
            margin: 20px 0;
        }
        .progress {
            display: none;
            margin: 20px 0;
        }
        .progress-bar {
            width: 100%;
            background-color: #f0f0f0;
            border-radius: 5px;
            overflow: hidden;
        }
        .progress-fill {
            height: 20px;
            background-color: #4CAF50;
            width: 0%;
            transition: width 0.3s;
        }
        .progress-text {
            text-align: center;
            margin-top: 5px;
            font-size: 14px;
        }
        .download-section {
            background-color: #f9f9f9;
            border: 1px solid #ddd;
            border-radius: 4px;
            padding: 15px;
            margin: 20px 0;
        }
        .troubleshooting {
            background-color: #d1ecf1;
            border-left: 6px solid #0c5460;
            padding: 15px;
            margin: 20px 0;
        }
        .troubleshooting h3 {
            margin-top: 0;
        }
        .troubleshooting ul {
            margin: 10px 0;
            padding-left: 20px;
        }
        .troubleshooting li {
            margin-bottom: 8px;
        }
        .upload-section {
            background-color: #f9f9f9;
            border: 1px solid #ddd;
            border-radius: 4px;
            padding: 15px;
            margin: 20px 0;
        }
    </style>
</head>
<body>
    <h2>局域网文件传输</h2>
    
    <div class="download-section">
        <h3>从电脑下载文件</h3>
        <!-- 可下载文件列表将在这里插入 -->
        <div id="shared-files-list"></div>
        <input type="submit" id="downloadAllButton" value="全部下载">
    </div>
    
    <div class="upload-section">
        <h3>发送文件到电脑</h3>        
        <form id="uploadForm" action="/upload" method="post" enctype="multipart/form-data">
            <div class="file-input-container">
                <label for="fileInput">选择文件:</label>
                <input type="file" name="files" id="fileInput" accept="*/*" multiple required>
                <p><small>提示: 按住Ctrl键(或在移动设备上依次点击)可选择多个文件</small></p>
            </div>
            <input type="submit" id="uploadButton" value="上传到电脑">
        </form>
        
        <div id="progressContainer" class="progress">
            <div class="progress-bar">
                <div id="progressFill" class="progress-fill"></div>
            </div>
            <div id="progressText" class="progress-text">准备上传...</div>
        </div>
        
        <div id="errorContainer" class="error" style="display: none;">
            <p id="errorMessage">发生错误</p>
        </div>
        
        <hr>
        <p><small>上传的文件将保存在已选择的指定目录中。</small></p>
    </div>
    
    <script>
        // 页面加载完成后显示连接地址
        window.addEventListener('load', function() {
            // 从URL中提取连接地址
            var url = window.location.href;
            document.getElementById('connection-address').textContent = url;
        });
        
        // 心跳检测机制
        let heartbeatInterval;
        
        function sendHeartbeat() {
            fetch('/heartbeat', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                },
                body: JSON.stringify({ status: 'alive' })
            }).catch(err => {
                console.log('Heartbeat failed:', err);
            });
        }
        
        // 页面加载完成后开始心跳检测
        window.addEventListener('load', function() {
            console.log('页面加载完成');
            // 每2秒发送一次心跳
            heartbeatInterval = setInterval(sendHeartbeat, 2000);
            // 发送初次心跳
            sendHeartbeat();
        });
        
        // 页面关闭前发送断开连接信号
        window.addEventListener('beforeunload', function() {
            if (heartbeatInterval) {
                clearInterval(heartbeatInterval);
            }
            // 尝试发送断开连接信号（可能不会成功）
            navigator.sendBeacon('/disconnect', JSON.stringify({ status: 'disconnected' }));
        });
        
        // 检查浏览器是否支持必要的功能
        if (!window.FormData) {
            alert('您的浏览器不支持必要的功能，请升级或更换浏览器');
        }
        
        // 全部下载功能
        document.getElementById('downloadAllButton').addEventListener('click', function() {
            // 检查是否有可下载的文件
            const downloadLinks = document.querySelectorAll('#shared-files-content ul li');
            if (downloadLinks.length === 0) {
                alert('没有可下载的文件');
                return;
            }
            
            // 直接跳转到打包下载端点
            window.location.href = '/download_all';
        });
        
        document.getElementById('uploadForm').addEventListener('submit', function(e) {
            e.preventDefault();
            
            const fileInput = document.getElementById('fileInput');
            const files = fileInput.files;
            
            if (files.length === 0) {
                alert('请选择至少一个文件');
                return;
            }
            
            // 隐藏错误信息
            document.getElementById('errorContainer').style.display = 'none';
            
            // 禁用上传按钮
            const uploadButton = document.getElementById('uploadButton');
            uploadButton.disabled = true;
            uploadButton.value = '上传中...';
            
            // 显示进度条
            const progressContainer = document.getElementById('progressContainer');
            progressContainer.style.display = 'block';
            
            const progressFill = document.getElementById('progressFill');
            const progressText = document.getElementById('progressText');
            
            // 创建FormData对象
            const formData = new FormData();
            for (let i = 0; i < files.length; i++) {
                formData.append('files', files[i]);
            }
            
            // 创建XMLHttpRequest对象
            const xhr = new XMLHttpRequest();
            
            // 监听上传进度
            xhr.upload.addEventListener('progress', function(e) {
                if (e.lengthComputable) {
                    const percentComplete = (e.loaded / e.total) * 100;
                    progressFill.style.width = percentComplete + '%';
                    progressText.textContent = Math.round(percentComplete) + '%';
                }
            });
            
            // 监听上传完成
            xhr.addEventListener('load', function() {
                if (xhr.status === 200) {
                    // 上传成功，显示服务器返回的内容
                    document.open();
                    document.write(xhr.responseText);
                    document.close();
                } else {
                    progressText.textContent = '上传失败(' + xhr.status + ')，请重试';
                    uploadButton.disabled = false;
                    uploadButton.value = '上传到电脑';
                    setTimeout(() => {
                        progressContainer.style.display = 'none';
                    }, 3000);
                    
                    // 显示错误信息
                    document.getElementById('errorMessage').textContent = '上传失败(' + xhr.status + ')，请重试';
                    document.getElementById('errorContainer').style.display = 'block';
                }
            });
            
            // 监听错误
            xhr.addEventListener('error', function() {
                progressText.textContent = '上传出错，请重试';
                uploadButton.disabled = false;
                uploadButton.value = '上传到电脑';
                setTimeout(() => {
                    progressContainer.style.display = 'none';
                }, 3000);
                
                // 显示错误信息
                document.getElementById('errorMessage').textContent = '网络错误，请检查连接后重试';
                document.getElementById('errorContainer').style.display = 'block';
            });
            
            // 监听超时
            xhr.addEventListener('timeout', function() {
                progressText.textContent = '上传超时，请重试';
                uploadButton.disabled = false;
                uploadButton.value = '上传到电脑';
                setTimeout(() => {
                    progressContainer.style.display = 'none';
                }, 3000);
                
                // 显示错误信息
                document.getElementById('errorMessage').textContent = '上传超时，请检查网络连接后重试';
                document.getElementById('errorContainer').style.display = 'block';
            });
            
            // 设置超时时间
            xhr.timeout = 60000; // 60秒超时
            
            // 发送请求
            xhr.open('POST', '/upload');
            xhr.send(formData);
        });
    </script>
</body>
</html>'''

SUCCESS_HTML_TEMPLATE = '''<!DOCTYPE html>
<html>
<head>
    <title>上传成功</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body {
            font-family: Arial, sans-serif;
            max-width: 600px;
            margin: 0 auto;
            padding: 20px;
        }
        .success {
            background-color: #dff0d8;
            border-left: 6px solid #4CAF50;
            padding: 10px;
            margin: 20px 0;
        }
        ul {
            margin: 10px 0;
            padding-left: 20px;
        }
        a {
            color: #4CAF50;
            text-decoration: none;
        }
        a:hover {
            text-decoration: underline;
        }
    </style>
</head>
<body>
    <h2>上传成功</h2>
    <div class="success">
        <p>成功上传 <span id="file-count">0</span> 个文件到电脑:</p>
        <ul id="file-list"></ul>
    </div>
    <p>文件保存位置: <span id="save-directory"></span></p>
    <a href="/">返回上传页面</a>
    
    <script>
        // 页面加载时从URL参数中获取信息并显示
        window.addEventListener('load', function() {
            // 这里实际应用中会由服务器端填充数据
            console.log('页面加载完成');
        });
    </script>
</body>
</html>'''

flask_app = Flask(__name__)
flask_app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024

app_instance = None
device_last_seen = {}

temp_share_folder = None

class ConfigManager:
    def __init__(self, config_file='config.json', key_file='config.json.key'):
        self.config_file = config_file
        self.key_file = key_file
        self.key = self._load_or_create_key()
        self.cipher = Fernet(self.key)
        self.config = self._load_config()
    
    def _load_or_create_key(self):
        # 检查是否存在密钥文件
        if os.path.exists(self.key_file):
            with open(self.key_file, 'rb') as f:
                return f.read()
        else:
            # 如果不存在密钥文件，则生成一个新的密钥
            key = Fernet.generate_key()
            # 将密钥保存到文件中
            with open(self.key_file, 'wb') as f:
                f.write(key)
            return key
    
    def _load_config(self):
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, 'rb') as f:
                    encrypted_data = f.read()
                decrypted_data = self.cipher.decrypt(encrypted_data)
                return json.loads(decrypted_data)
            except Exception as e:
                print(f"加载配置文件出错: {e}")
                return {}
        return {}
    
    def _save_config(self):
        try:
            json_data = json.dumps(self.config)
            encrypted_data = self.cipher.encrypt(json_data.encode())
            with open(self.config_file, 'wb') as f:
                f.write(encrypted_data)
        except Exception as e:
            print(f"保存配置文件出错: {e}")
    
    def get_save_directory(self):
        return self.config.get('save_directory', '')
    
    def set_save_directory(self, directory):
        self.config['save_directory'] = directory
        self._save_config()
        
    def get_fixed_port_enabled(self):
        return self.config.get('fixed_port_enabled', False)
    
    def set_fixed_port_enabled(self, enabled):
        self.config['fixed_port_enabled'] = enabled
        self._save_config()
        
    def get_fixed_port(self):
        return self.config.get('fixed_port', 12345)
    
    def set_fixed_port(self, port):
        self.config['fixed_port'] = port
        self._save_config()

@flask_app.route('/')
def index():
    try:
        client_ip = request.remote_addr
        import time
        device_last_seen[client_ip] = time.time()
        
        local_ip = None
        port = None
        if app_instance:
            local_ip = app_instance._get_local_ip()
            port = app_instance.server.port
        
        # 使用内置的HTML模板
        html_content = MAIN_HTML_TEMPLATE
            
        shared_files_list = ""
        if temp_share_folder and os.path.exists(temp_share_folder):
            files = os.listdir(temp_share_folder)
            if files:
                file_list_items = []
                for filename in files:
                    file_path = os.path.join(temp_share_folder, filename)
                    if os.path.isfile(file_path):
                        if local_ip and port:
                            download_link = f"http://{local_ip}:{port}/download/{filename}"
                        else:
                            download_link = f"/download/{filename}"
                        file_list_items.append(f'<li><a href="{download_link}" download="{filename}">{filename}</a></li>')
                
                if file_list_items:
                    shared_files_list = "<ul>" + "".join(file_list_items) + "</ul>"
                else:
                    shared_files_list = "<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>"
            else:
                shared_files_list = "<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>"
        else:
            shared_files_list = "<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>"
        
        html_content = html_content.replace(
            '<!-- 可下载文件列表将在这里插入 -->', 
            f'<div id="shared-files-content">{shared_files_list}</div>' if shared_files_list else '<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>'
        )
        
        if local_ip and port:
            connection_address = f"http://{local_ip}:{port}"
            html_content = html_content.replace(
                '<span id="connection-address">正在获取地址...</span>',
                f'<span id="connection-address">{connection_address}</span>'
            )
        
        return html_content
    except Exception as e:
        print(f"加载main.html时出错: {e}")
        return f"错误：{str(e)}", 500

@flask_app.route('/upload', methods=['POST'])
def upload_file():
    try:
        save_directory = app_instance.save_directory if app_instance else os.path.join(os.path.expanduser("~"), "Documents", "FileTransfer")
        if not os.path.exists(save_directory):
            os.makedirs(save_directory)
        
        files = request.files.getlist('files')
        saved_files = []
        
        for file in files:
            if file and file.filename:
                filename = str(uuid.uuid4()) + "_" + file.filename
                file_path = os.path.join(save_directory, filename)
                file.save(file_path)
                saved_files.append(file_path)
                
                if app_instance:
                    app_instance.file_received_signal.emit(file_path)
        
        # 使用内置的成功页面模板
        success_html = SUCCESS_HTML_TEMPLATE
        
        success_html = success_html.replace(
            '<span id="file-count">0</span>', 
            f'<span id="file-count">{len(saved_files)}</span>'
        )
        success_html = success_html.replace(
            '<span id="save-directory"></span>', 
            f'<span id="save-directory">{save_directory}</span>'
        )
        
        file_list_html = ""
        for file_path in saved_files:
            filename = os.path.basename(file_path)
            file_list_html += f"<li>{filename}</li>"
        
        success_html = success_html.replace(
            '<ul id="file-list"></ul>', 
            f'<ul id="file-list">{file_list_html}</ul>'
        )
        
        return success_html
    except Exception as e:
        return f"文件上传失败: {str(e)}", 500

@flask_app.route('/download_all')
def download_all():
    try:
        import zipfile
        import tempfile
        
        if not temp_share_folder or not os.path.exists(temp_share_folder):
            return "没有可下载的文件", 404
            
        files = os.listdir(temp_share_folder)
        if not files:
            return "没有可下载的文件", 404
            
        # 创建临时ZIP文件
        zip_fd, zip_path = tempfile.mkstemp(suffix='.zip')
        os.close(zip_fd)
        
        # 将所有文件打包成ZIP
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for filename in files:
                file_path = os.path.join(temp_share_folder, filename)
                if os.path.isfile(file_path):
                    # 在ZIP文件中保持文件名，不包含路径
                    zipf.write(file_path, filename)
        
        # 获取ZIP文件名（基于当前时间）
        import datetime
        zip_filename = f"files_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        
        return send_file(zip_path, as_attachment=True, download_name=zip_filename, mimetype='application/zip')
    except Exception as e:
        return f"打包下载失败: {str(e)}", 500
    finally:
        # 注意：由于send_file需要文件保持存在，我们不能在这里删除ZIP文件
        # 在实际应用中，你可能需要实现一个清理机制来定期删除临时ZIP文件
        pass

@flask_app.route('/download/<filename>')
def download_file(filename):
    try:
        if temp_share_folder and os.path.exists(temp_share_folder):
            file_path = os.path.join(temp_share_folder, filename)
            if os.path.exists(file_path) and os.path.isfile(file_path):
                return send_file(file_path, as_attachment=True, download_name=filename)
        
        return "文件不存在", 404
    except Exception as e:
        return f"文件下载失败: {str(e)}", 500

@flask_app.route('/heartbeat', methods=['POST'])
def heartbeat():
    client_ip = request.remote_addr
    import time
    device_last_seen[client_ip] = time.time()
    return jsonify({"status": "ok"})

@flask_app.route('/disconnect', methods=['POST'])
def disconnect():
    client_ip = request.remote_addr
    device_last_seen.pop(client_ip, None)
    return jsonify({"status": "disconnected"})

class FileTransferServer:
    def __init__(self, fixed_port=None):
        self.host = '0.0.0.0'
        self.port = fixed_port if fixed_port is not None else 0
        self.server_thread = None
        self.running = False
        self.flask_server = None
        
    def start_server(self):
        try:
            global app_instance
            from werkzeug.serving import make_server
            self.flask_server = make_server(self.host, self.port, flask_app, threaded=True)
            self.port = self.flask_server.port
            self.running = True
            print(f"Flask服务器启动在 http://{self.host}:{self.port}")
            
            self.server_thread = threading.Thread(target=self.flask_server.serve_forever)
            self.server_thread.daemon = True
            self.server_thread.start()
            
            return True
        except Exception as e:
            print(f"服务器启动失败: {e}")
            return False
    
    def stop_server(self):
        self.running = False
        if self.flask_server:
            self.flask_server.shutdown()

class QRCodeGenerator:
    @staticmethod
    def generate_qr_code(data, size=(200, 200)):
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=10,
            border=4,
        )
        qr.add_data(data)
        qr.make(fit=True)
        
        img = qr.make_image(fill_color="black", back_color="white")
        return img

# 添加支持拖放的文本框类
class DropTextEdit(QTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setReadOnly(True)
        self.normal_style = """
            font-size: 12px;
            selection-background-color: #4285f4;
            selection-color: white;
            background-color: #f8f9fa;
        """
        self.drag_enter_style = """
            font-size: 12px;
            selection-background-color: #4285f4;
            selection-color: white;
            background-color: #e3f2fd;
            border: 2px dashed #2196F3;
        """
        self.setStyleSheet(self.normal_style)
        
    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            self.setStyleSheet(self.drag_enter_style)
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)
            
    def dragLeaveEvent(self, event):
        self.setStyleSheet(self.normal_style)
        super().dragLeaveEvent(event)
            
    def dragMoveEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)
            
    def dropEvent(self, event: QDropEvent):
        self.setStyleSheet(self.normal_style)
        if event.mimeData().hasUrls():
            urls = event.mimeData().urls()
            file_paths = []
            for url in urls:
                if url.isLocalFile():
                    file_paths.append(url.toLocalFile())
            
            if file_paths:
                # 清除当前内容并添加新文件
                self.clear()
                for file_path in file_paths:
                    self.append(file_path)
                
                # 触发文件发送操作
                main_window = self.window()
                if hasattr(main_window, 'send_file_from_drop'):
                    main_window.send_file_from_drop(file_paths)
                
                event.acceptProposedAction()
        else:
            super().dropEvent(event)

class FileTransferApp(QMainWindow):
    file_received_signal = pyqtSignal(str)
    connection_established_signal = pyqtSignal()
    
    def __init__(self):
        super().__init__()
        global app_instance, temp_share_folder
        app_instance = self
        
        temp_share_folder = tempfile.mkdtemp(prefix="filetransfer_")
        
        self.server = FileTransferServer()
        self.config_manager = ConfigManager()
        
        self.connection_check_timer = QTimer()
        self.connection_check_timer.timeout.connect(self.check_connection_status)
        self.connection_check_timer.start(1000)
        
        saved_directory = self.config_manager.get_save_directory()
        if saved_directory and os.path.exists(saved_directory):
            self.save_directory = saved_directory
        else:
            self.save_directory = os.path.join(os.path.expanduser("~"), "Documents", "FileTransfer")
            if not os.path.exists(self.save_directory):
                try:
                    os.makedirs(self.save_directory)
                except Exception as e:
                    print(f"创建默认目录失败: {e}")
                    self.save_directory = os.path.expanduser("~/Downloads")
                    
            self.config_manager.set_save_directory(self.save_directory)
            
        self.init_ui()
        self.setup_signals()
        
    def init_ui(self):
        self.setWindowTitle("局域网文件传输工具 By:xianyuwangyou@52pojie.com")
        self.setGeometry(100, 100, 600, 650)  # 设置窗口默认高度为600
        self.setFixedWidth(600)  # 设置固定宽度，禁止调整窗口宽度，但允许调整高度
        
        # 设置扁平化现代风格
        self.setStyleSheet("""
            QMainWindow {
                background-color: #f0f0f0;
            }
            QGroupBox {
                font-size: 14px;
                font-weight: bold;
                color: #333;
                border: none;
                border-radius: 8px;
                margin-top: 1ex;
                background-color: white;
                padding-top: 15px;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 5px 0 5px;
            }
            QLabel {
                color: #555;
                font-size: 12px;
            }
            QPushButton {
                background-color: #4285f4;
                border: none;
                color: white;
                padding: 8px 16px;
                border-radius: 4px;
                font-size: 12px;
                min-height: 20px;
            }
            QPushButton:hover {
                background-color: #3367d6;
            }
            QPushButton:pressed {
                background-color: #2a56c6;
            }
            QPushButton:disabled {
                background-color: #cccccc;
            }
            QLineEdit {
                padding: 8px;
                border: 1px solid #ddd;
                border-radius: 4px;
                font-size: 12px;
                background-color: white;
            }
            QTextEdit {
                border: 1px solid #ddd;
                border-radius: 4px;
                background-color: white;
                font-size: 11px;
            }
            QProgressBar {
                border: 1px solid #ddd;
                border-radius: 4px;
                text-align: center;
                background-color: #f0f0f0;
                height: 20px;
            }
            QProgressBar::chunk {
                background-color: #4285f4;
                border-radius: 3px;
            }
            QCheckBox {
                font-size: 12px;
                color: #333;
            }
        """)
        
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setSpacing(5)
        main_layout.setContentsMargins(10, 10, 10, 10)
        
        qr_group = QGroupBox("连接信息")
        qr_group.setFixedHeight(280)
        qr_layout = QHBoxLayout(qr_group)
        qr_layout.setSpacing(5)
        
        left_qr_layout = QVBoxLayout()
        left_qr_layout.setSpacing(2)
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setStyleSheet("background-color: white; border-radius: 8px;")
        left_qr_layout.addWidget(self.qr_label)
        
        self.status_label = QLabel("正在生成QR码...")
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("font-size: 12px; color: #666; background-color: white; padding: 8px; border-radius: 6px;")
        left_qr_layout.addWidget(self.status_label)
        
        # 添加固定端口设置
        port_layout = QHBoxLayout()
        self.fixed_port_checkbox = QCheckBox("使用固定端口")
        self.fixed_port_checkbox.setChecked(self.config_manager.get_fixed_port_enabled())
        self.fixed_port_checkbox.stateChanged.connect(self.on_fixed_port_changed)
        self.fixed_port_line_edit = QLineEdit()
        self.fixed_port_line_edit.setFixedWidth(80)
        self.fixed_port_line_edit.setText(str(self.config_manager.get_fixed_port()))
        self.fixed_port_line_edit.setEnabled(self.config_manager.get_fixed_port_enabled())
        self.fixed_port_line_edit.editingFinished.connect(self.on_fixed_port_edited)  # 添加这行
        port_layout.addWidget(self.fixed_port_checkbox)
        port_layout.addWidget(QLabel("端口号:"))
        port_layout.addWidget(self.fixed_port_line_edit)
        port_layout.addStretch()
        left_qr_layout.addLayout(port_layout)
        
        left_qr_layout.addStretch()
        
        right_qr_layout = QVBoxLayout()
        right_qr_layout.setSpacing(4)  # 从8减小到4，缩小一半
        service_label = QLabel("服务情况:")
        service_label.setStyleSheet("font-weight: bold; color: #333;")
        right_qr_layout.addWidget(service_label)
        self.service_status_label = QLabel("服务未启动")
        self.service_status_label.setStyleSheet("color: red; font-size: 12px; padding: 5px; background-color: #f9f9f9; border-radius: 4px;")
        right_qr_layout.addWidget(self.service_status_label)
        
        connection_label = QLabel("连接情况:")
        connection_label.setStyleSheet("font-weight: bold; color: #333;")
        right_qr_layout.addWidget(connection_label)
        self.connection_status_label = QLabel("未连接")
        self.connection_status_label.setStyleSheet("color: red; font-size: 12px; padding: 5px; background-color: #f9f9f9; border-radius: 4px;")
        right_qr_layout.addWidget(self.connection_status_label)
        
        devices_label = QLabel("连接设备列表:")
        devices_label.setStyleSheet("font-weight: bold; color: #333;")
        right_qr_layout.addWidget(devices_label)
        self.connected_devices_text = QTextEdit()
        self.connected_devices_text.setReadOnly(True)
        self.connected_devices_text.setMaximumHeight(100)
        self.connected_devices_text.setStyleSheet("font-size: 11px;")
        right_qr_layout.addWidget(self.connected_devices_text)
        right_qr_layout.addStretch()
        
        qr_layout.addLayout(left_qr_layout)
        qr_layout.addLayout(right_qr_layout)
        
        # 创建文件传输区域，保持左右分栏布局
        transfer_group = QGroupBox("文件传输")
        transfer_layout = QHBoxLayout(transfer_group)
        transfer_layout.setSpacing(5)
        
        # 左侧区域 - 从手机接收文件
        receive_group = QGroupBox("接收文件")
        receive_layout = QVBoxLayout(receive_group)
        receive_layout.setSpacing(5)
        
        self.received_files_text = QTextEdit()
        self.received_files_text.setReadOnly(True)
        self.received_files_text.setStyleSheet("font-size: 11px;")
        
        # 创建保存目录设置的水平布局并放在文本框上方
        save_layout = QHBoxLayout()
        save_layout.setSpacing(5)
        dir_label = QLabel("保存目录:")
        dir_label.setStyleSheet("font-weight: bold; color: #333;")
        self.dir_line_edit = QLineEdit()
        self.dir_line_edit.setText(self.save_directory)
        self.browse_button = QPushButton("选择目录")
        self.browse_button.clicked.connect(self.browse_directory)
        self.open_dir_button = QPushButton("打开目录")
        self.open_dir_button.clicked.connect(self.open_save_directory)
        
        save_layout.addWidget(dir_label)
        save_layout.addWidget(self.dir_line_edit)
        save_layout.addWidget(self.browse_button)
        save_layout.addWidget(self.open_dir_button)
        
        receive_layout.addLayout(save_layout)
        receive_layout.addWidget(self.received_files_text)
        
        # 右侧区域 - 发送文件到手机
        send_group = QGroupBox("发送文件")
        send_layout = QVBoxLayout(send_group)
        send_layout.setSpacing(5)
        
        # 创建包含标签和按钮的水平布局
        send_label_layout = QHBoxLayout()
        send_label = QLabel("待发送的文件:")
        send_label.setStyleSheet("font-weight: bold; color: #333;")
        self.select_file_button = QPushButton("选择文件")
        self.select_file_button.clicked.connect(self.select_files)
        self.select_file_button.setFixedWidth(80)  # 设置按钮固定宽度
        send_label_layout.addWidget(send_label)
        send_label_layout.addWidget(self.select_file_button)
        send_label_layout.addStretch()  # 添加弹性空间将控件推到左侧
        send_layout.addLayout(send_label_layout)
        
        self.sent_files_text = DropTextEdit()
        # 设置文本框支持高亮显示
        self.sent_files_text.setStyleSheet("""
            font-size: 12px;
            selection-background-color: #4285f4;
            selection-color: white;
            background-color: #f8f9fa;
        """)
        self.sent_files_text.setPlaceholderText("拖拽文件到这里或点击上方\"选择文件\"按钮来选择要发送的文件")
        send_layout.addWidget(self.sent_files_text)
        
        self.send_progress_bar = QProgressBar()
        self.send_progress_bar.setVisible(False)
        send_layout.addWidget(self.send_progress_bar)
        
        # 添加高亮显示的提示标签
        self.send_files_tip_label = QLabel()
        self.send_files_tip_label.setText("文件已准备就绪，请刷新网页下载")
        self.send_files_tip_label.setStyleSheet("""
            background-color: #e7f3ff;
            border: 2px solid #2196F3;
            border-radius: 6px;
            padding: 8px;
            font-weight: bold;
            color: #000000;
            font-size: 12px;
        """)
        self.send_files_tip_label.setWordWrap(True)
        self.send_files_tip_label.setVisible(False)  # 初始隐藏
        send_layout.addWidget(self.send_files_tip_label)
                   
        # 将左右两个功能区域添加到文件传输布局中
        transfer_layout.addWidget(receive_group)
        transfer_layout.addWidget(send_group)
        
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        
        main_layout.addWidget(qr_group)
        main_layout.addWidget(transfer_group)
        main_layout.addWidget(self.progress_bar)
        
        self.start_server_thread()
        
    def setup_signals(self):
        self.file_received_signal.connect(self.on_file_received)
       
    def update_qr_code(self):
        local_ip = self._get_local_ip()
        
        port = self.server.port
        
        connection_url = f"http://{local_ip}:{port}"
        
        qr_img = QRCodeGenerator.generate_qr_code(connection_url)
        
        qr_img = qr_img.convert("RGB")
        byte_array = io.BytesIO()
        qr_img.save(byte_array, format='PNG')
        byte_array.seek(0)
        
        pixmap = QPixmap()
        pixmap.loadFromData(byte_array.getvalue())
        
        self.qr_label.setPixmap(pixmap.scaled(200, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.status_label.setText(f"扫描QR码或在浏览器中访问: \n{connection_url}")
        
        self.service_status_label.setText("服务已启动")
        self.service_status_label.setStyleSheet("color: green")
        self.connection_status_label.setText("等待连接...")
        self.connection_status_label.setStyleSheet("color: blue")
        
    def _get_local_ip(self):
        local_ip = None
        
        # 直接使用备用方法获取IP地址，移除netifaces库的依赖
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            local_ip = s.getsockname()[0]
            s.close()
        except Exception:
            pass
    
        if not local_ip:
            try:
                hostname = socket.gethostname()
                ip_list = socket.gethostbyname_ex(hostname)[2]
                for ip in ip_list:
                    if (not ip.startswith("127.") and not ip.startswith("169.254.") and not ip.startswith("::1") and
                        (ip.startswith("192.168.") or ip.startswith("10.") or 
                        (ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31))):
                        local_ip = ip
                        break
            except Exception:
                pass
    
        if not local_ip:
            local_ip = "127.0.0.1"
            
        return local_ip
            
    def browse_directory(self):
        directory = QFileDialog.getExistingDirectory(self, "选择保存目录", self.save_directory)
        if directory:
            self.save_directory = directory
            self.dir_line_edit.setText(directory)
            self.config_manager.set_save_directory(directory)
            
    def open_save_directory(self):
        directory = self.save_directory
        if os.path.exists(directory):
            try:
                if sys.platform == "win32":
                    os.startfile(directory)
                elif sys.platform == "darwin":
                    os.system(f"open '{directory}'")
                else:
                    os.system(f"xdg-open '{directory}'")
            except Exception as e:
                QMessageBox.warning(self, "错误", f"无法打开目录: {str(e)}")
        else:
            QMessageBox.warning(self, "错误", "目录不存在")
            
    def on_fixed_port_changed(self, state):
        """当固定端口复选框状态改变时调用"""
        is_checked = state == Qt.Checked
        self.fixed_port_line_edit.setEnabled(is_checked)
        self.config_manager.set_fixed_port_enabled(is_checked)
        
        # 如果启用固定端口，保存当前端口号
        if is_checked:
            try:
                port = int(self.fixed_port_line_edit.text())
                self.config_manager.set_fixed_port(port)
            except ValueError:
                pass  # 保持原有端口号
        
        # 重启服务器以应用更改
        self.restart_server()
        
    def on_fixed_port_edited(self):
        """当固定端口输入框编辑完成时调用"""
        if self.fixed_port_checkbox.isChecked():
            try:
                port = int(self.fixed_port_line_edit.text())
                if 1 <= port <= 65535:
                    self.config_manager.set_fixed_port(port)
                    # 重启服务器以应用更改
                    self.restart_server()
                else:
                    QMessageBox.warning(self, "无效端口", "端口号必须在1-65535之间")
                    self.fixed_port_line_edit.setText(str(self.config_manager.get_fixed_port()))
            except ValueError:
                QMessageBox.warning(self, "无效端口", "请输入有效的端口号")
                self.fixed_port_line_edit.setText(str(self.config_manager.get_fixed_port()))
        
    def restart_server(self):
        """重启服务器以应用端口设置"""
        # 停止当前服务器
        self.server.stop_server()
        
        # 启动新服务器
        self.start_server_thread()
        
    def start_server_thread(self):
        # 检查是否启用固定端口
        fixed_port = None
        if self.config_manager.get_fixed_port_enabled():
            try:
                fixed_port = int(self.fixed_port_line_edit.text())
                self.config_manager.set_fixed_port(fixed_port)
            except ValueError:
                # 如果端口号无效，使用默认端口12345
                fixed_port = 12345
                self.fixed_port_line_edit.setText(str(fixed_port))
                self.config_manager.set_fixed_port(fixed_port)
        
        # 重新创建服务器实例
        self.server = FileTransferServer(fixed_port)
        
        self.server_thread = threading.Thread(target=self.run_server)
        self.server_thread.daemon = True
        self.server_thread.start()
        
    def run_server(self):
        global app_instance
        app_instance = self
        
        # 设置服务器端口
        if self.config_manager.get_fixed_port_enabled():
            try:
                port = int(self.fixed_port_line_edit.text())
                if 1024 <= port <= 65535:
                    self.server.port = port
                    self.config_manager.set_fixed_port(port)
                else:
                    self.server.port = 0  # 使用随机端口
            except ValueError:
                self.server.port = 0  # 使用随机端口
        else:
            self.server.port = 0  # 使用随机端口
            
        if self.server.start_server():
            QTimer.singleShot(0, self.update_qr_code)
            
            self.service_status_label.setText("服务运行中")
            self.service_status_label.setStyleSheet("color: green")
            self.connection_established_signal.emit()
                    
    def select_files(self):
        file_paths, _ = QFileDialog.getOpenFileNames(self, "选择要发送的文件")
        if file_paths:
            self.sent_files_text.clear()
            for file_path in file_paths:
                self.sent_files_text.append(file_path)
            # 用户选择文件后自动执行发送操作
            self.send_file()
            # 为新添加的文件列表应用高亮效果
            self.highlight_sent_files()
                
    def send_file(self):
        file_paths = []
        text_content = self.sent_files_text.toPlainText()
        if text_content:
            file_paths = text_content.split('\n')
            file_paths = [path.strip() for path in file_paths if path.strip()]
        
        if not file_paths:
            file_paths, _ = QFileDialog.getOpenFileNames(self, "选择要发送的文件")
            if not file_paths:
                return
            self.sent_files_text.clear()
            for file_path in file_paths:
                self.sent_files_text.append(file_path)
        
        if file_paths:
            self.send_progress_bar.setVisible(True)
            self.send_progress_bar.setRange(0, len(file_paths))
            self.send_progress_bar.setValue(0)
            
            self.select_file_button.setEnabled(False)
            
            send_thread = threading.Thread(target=self.send_files_thread, args=(file_paths,))
            send_thread.daemon = True
            send_thread.start()
            
    def send_file_from_drop(self, file_paths):
        """处理从拖放操作添加的文件"""
        if file_paths:
            self.send_progress_bar.setVisible(True)
            self.send_progress_bar.setRange(0, len(file_paths))
            self.send_progress_bar.setValue(0)
            
            self.select_file_button.setEnabled(False)
            
            send_thread = threading.Thread(target=self.send_files_thread, args=(file_paths,))
            send_thread.daemon = True
            send_thread.start()
    
    def send_files_thread(self, file_paths):
        try:
            global temp_share_folder
            if temp_share_folder and os.path.exists(temp_share_folder):
                shutil.rmtree(temp_share_folder)
            os.makedirs(temp_share_folder)
            
            success_count = 0
            for file_path in file_paths:
                if not os.path.exists(file_path):
                    print(f"文件不存在: {file_path}")
                    continue
                
                filename = os.path.basename(file_path)
                dest_path = os.path.join(temp_share_folder, filename)
                shutil.copy2(file_path, dest_path)
                success_count += 1
            
            if success_count > 0:
                message = f"已成功发送 {success_count} 个文件"
                if success_count < len(file_paths):
                    message += f"（共{len(file_paths)}个文件）"
                    
                QTimer.singleShot(0, lambda: self.show_simple_message(message))
            else:
                QTimer.singleShot(0, lambda: self.show_simple_message("发送文件失败"))
                
        except Exception as e:
            print(f"发送文件时出错: {e}")
            QTimer.singleShot(0, lambda: self.show_simple_message(f"发送失败: {str(e)}"))
        finally:
            QTimer.singleShot(0, self.finish_send_with_checkmark)
                                
    def finish_send_with_checkmark(self):
        # 在文件列表前添加绿色对勾并提示用户刷新网页
        text_content = self.sent_files_text.toPlainText()
        if text_content:
            file_paths = text_content.split('\n')
            self.sent_files_text.clear()
            for file_path in file_paths:
                if file_path.strip():
                    self.sent_files_text.append(f"✓ {file_path.strip()}")
            
            # 为每行添加高亮效果
            self.highlight_sent_files()
        
        QTimer.singleShot(0, lambda: self.select_file_button.setEnabled(True))
        QTimer.singleShot(0, lambda: self.send_progress_bar.setVisible(False))
        # 显示提示信息，让用户知道需要刷新网页，并且不自动消失
        QTimer.singleShot(100, lambda: self.show_ready_message())
    
    def highlight_sent_files(self):
        """为发送文件列表中的每行内容添加高亮展示效果"""
        pass
    
    def show_ready_message(self):
        """显示文件已准备好的高亮提示信息"""
        self.send_files_tip_label.setVisible(True)
        
    def show_simple_message(self, message="文件已准备就绪，请刷新网页下载文件"):
        self.statusBar().showMessage(message, 0)
    
    def on_file_received(self, file_path):
        filename = os.path.basename(file_path)
        self.received_files_text.append(f"✓ 已接收: {filename}")
        
    def check_connection_status(self):
        import time
        current_time = time.time()
        
        devices_to_remove = []
        for ip, last_seen in device_last_seen.items():
            if current_time - last_seen > 6:
                devices_to_remove.append(ip)
        
        for ip in devices_to_remove:
            device_last_seen.pop(ip, None)
        
        connected_device_count = len(device_last_seen)
        
        if connected_device_count > 0:
            self.connection_status_label.setText("已连接")
            self.connection_status_label.setStyleSheet("color: green")
        else:
            self.connection_status_label.setText("未连接")
            self.connection_status_label.setStyleSheet("color: red")
        
        current_devices_text = self.connected_devices_text.toPlainText()
        current_devices = set()
        if current_devices_text:
            current_devices = set(line.strip() for line in current_devices_text.split('\n') if line.strip())
        
        actual_devices = set(device_last_seen.keys())
        
        if current_devices != actual_devices:
            self.connected_devices_text.clear()
            for ip in actual_devices:
                self.connected_devices_text.append(f"设备 {ip} 已连接")
        
    def closeEvent(self, event):
        self.connection_check_timer.stop()
        
        self.server.stop_server()
        
        global temp_share_folder
        if temp_share_folder and os.path.exists(temp_share_folder):
            try:
                shutil.rmtree(temp_share_folder)
                print(f"已删除临时文件夹: {temp_share_folder}")
            except Exception as e:
                print(f"删除临时文件夹失败: {e}")
                
        event.accept()

def main():
    app = QApplication(sys.argv)
    window = FileTransferApp()
    window.show()
    sys.exit(app.exec_())

if __name__ == "__main__":
    main()