import sys
import os
import socket
import threading
import json
import qrcode
from PyQt5.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, 
                             QPushButton, QLabel, QFileDialog, QTextEdit, QLineEdit, 
                             QGroupBox, QFormLayout, QMessageBox, QProgressBar)
from PyQt5.QtCore import Qt, QTimer, pyqtSignal, QThread
from PyQt5.QtGui import QPixmap, QImage
import io
import base64
from PIL import Image
from http.server import HTTPServer, BaseHTTPRequestHandler
import urllib.parse
import tempfile

# 导入Flask相关模块
from flask import Flask, request, render_template_string, send_file, jsonify
import uuid

# 导入加密模块
from cryptography.fernet import Fernet

# 创建Flask应用实例
flask_app = Flask(__name__)
flask_app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024  # 设置最大上传文件大小为100MB

# 全局变量存储应用实例和共享文件
app_instance = None
shared_files = {}
device_last_seen = {}

# 配置管理器类
class ConfigManager:
    def __init__(self, config_file='config.json', key_file='config.json.key'):
        self.config_file = config_file
        self.key_file = key_file
        self.key = self._load_or_create_key()
        self.cipher = Fernet(self.key)
        self.config = self._load_config()
    
    def _load_or_create_key(self):
        """加载现有密钥或创建新密钥"""
        if os.path.exists(self.key_file):
            with open(self.key_file, 'rb') as f:
                return f.read()
        else:
            key = Fernet.generate_key()
            with open(self.key_file, 'wb') as f:
                f.write(key)
            return key
    
    def _load_config(self):
        """加载配置文件"""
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
        """保存配置文件"""
        try:
            json_data = json.dumps(self.config)
            encrypted_data = self.cipher.encrypt(json_data.encode())
            with open(self.config_file, 'wb') as f:
                f.write(encrypted_data)
        except Exception as e:
            print(f"保存配置文件出错: {e}")
    
    def get_save_directory(self):
        """获取保存目录"""
        return self.config.get('save_directory', '')
    
    def set_save_directory(self, directory):
        """设置保存目录"""
        self.config['save_directory'] = directory
        self._save_config()

@flask_app.route('/')
def index():
    """处理根路径请求，返回主页面"""
    # 更新设备最后活动时间
    client_ip = request.remote_addr
    import time
    device_last_seen[client_ip] = time.time()
    
    # 获取本机IP和端口
    local_ip = None
    port = None
    if app_instance:
        local_ip = app_instance._get_local_ip()
        port = app_instance.server.port
    
    # 获取共享的文件列表
    shared_files_html = ""
    if shared_files:
        file_list_items = []
        for file_id, file_path in shared_files.items():
            filename = os.path.basename(file_path)
            if local_ip and port:
                download_link = f"http://{local_ip}:{port}/download/{file_id}"
            else:
                # 如果无法获取IP和端口，则使用相对链接
                download_link = f"/download/{file_id}"
            file_list_items.append(f'<li><a href="{download_link}" download="{filename}">{filename}</a></li>')
        
        if file_list_items:
            shared_files_html = "<h3>可下载的文件:</h3><ul>" + "".join(file_list_items) + "</ul>"
        else:
            shared_files_html = "<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>"
    else:
        shared_files_html = "<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>"
    
    # 生成HTML页面
    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>文件传输</title>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>
            body {{
                font-family: Arial, sans-serif;
                max-width: 600px;
                margin: 0 auto;
                padding: 20px;
            }}
            .file-input-container {{
                margin: 20px 0;
            }}
            input[type="file"] {{
                margin: 10px 0;
                padding: 10px;
                border: 1px solid #ddd;
                border-radius: 4px;
                width: 100%;
                box-sizing: border-box;
            }}
            input[type="submit"] {{
                background-color: #4CAF50;
                color: white;
                padding: 12px 20px;
                border: none;
                border-radius: 4px;
                cursor: pointer;
                width: 100%;
                font-size: 16px;
                margin: 5px 0;
            }}
            input[type="submit"]:hover {{
                background-color: #45a049;
            }}
            input[type="submit"]:disabled {{
                background-color: #cccccc;
                cursor: not-allowed;
            }}
            .info {{
                background-color: #e7f3ff;
                border-left: 6px solid #2196F3;
                padding: 10px;
                margin: 20px 0;
            }}
            .progress {{
                display: none;
                margin: 20px 0;
            }}
            .progress-bar {{
                width: 100%;
                background-color: #f0f0f0;
                border-radius: 5px;
                overflow: hidden;
            }}
            .progress-fill {{
                height: 20px;
                background-color: #4CAF50;
                width: 0%;
                transition: width 0.3s;
            }}
            .progress-text {{
                text-align: center;
                margin-top: 5px;
                font-size: 14px;
            }}
            .download-section {{
                background-color: #f9f9f9;
                border: 1px solid #ddd;
                border-radius: 4px;
                padding: 15px;
                margin: 20px 0;
            }}
        </style>
    </head>
    <body>
        <h2>文件传输</h2>
        
        <div class="download-section">
            <h3>从电脑下载文件</h3>
            {shared_files_html}
        </div>
        
        <div class="info">
            <p>请选择要上传到电脑的文件</p>
        </div>
        <form id="uploadForm" action="/upload" method="post" enctype="multipart/form-data">
            <div class="file-input-container">
                <label for="file">选择文件:</label>
                <input type="file" name="files" id="file" accept="*/*" multiple required>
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
        
        <hr>
        <p>将文件上传到电脑。上传的文件将保存在电脑的指定目录中。</p>
        
        <script>
            // 心跳检测机制
            let heartbeatInterval;
            
            function sendHeartbeat() {{
                fetch('/heartbeat', {{
                    method: 'POST',
                    headers: {{
                        'Content-Type': 'application/json',
                    }},
                    body: JSON.stringify({{ status: 'alive' }})
                }}).catch(err => {{
                    console.log('Heartbeat failed:', err);
                }});
            }}
            
            // 页面加载完成后开始心跳检测
            window.addEventListener('load', function() {{
                // 每2秒发送一次心跳
                heartbeatInterval = setInterval(sendHeartbeat, 2000);
                // 发送初次心跳
                sendHeartbeat();
            }});
            
            // 页面关闭前发送断开连接信号
            window.addEventListener('beforeunload', function() {{
                if (heartbeatInterval) {{
                    clearInterval(heartbeatInterval);
                }}
                // 尝试发送断开连接信号（可能不会成功）
                navigator.sendBeacon('/disconnect', JSON.stringify({{ status: 'disconnected' }}));
            }});
            
            document.getElementById('uploadForm').addEventListener('submit', function(e) {{
                e.preventDefault();
                
                const fileInput = document.getElementById('file');
                const files = fileInput.files;
                
                if (files.length === 0) {{
                    alert('请选择至少一个文件');
                    return;
                }}
                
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
                for (let i = 0; i < files.length; i++) {{
                    formData.append('files', files[i]);
                }}
                
                // 创建XMLHttpRequest对象
                const xhr = new XMLHttpRequest();
                
                // 监听上传进度
                xhr.upload.addEventListener('progress', function(e) {{
                    if (e.lengthComputable) {{
                        const percentComplete = (e.loaded / e.total) * 100;
                        progressFill.style.width = percentComplete + '%';
                        progressText.textContent = Math.round(percentComplete) + '%';
                    }}
                }});
                
                // 监听上传完成
                xhr.addEventListener('load', function() {{
                    if (xhr.status === 200) {{
                        // 上传成功，显示服务器返回的内容
                        document.open();
                        document.write(xhr.responseText);
                        document.close();
                    }} else {{
                        progressText.textContent = '上传失败，请重试';
                        uploadButton.disabled = false;
                        uploadButton.value = '上传到电脑';
                        setTimeout(() => {{
                            progressContainer.style.display = 'none';
                        }}, 3000);
                    }}
                }});
                
                // 监听错误
                xhr.addEventListener('error', function() {{
                    progressText.textContent = '上传出错，请重试';
                    uploadButton.disabled = false;
                    uploadButton.value = '上传到电脑';
                    setTimeout(() => {{
                        progressContainer.style.display = 'none';
                    }}, 3000);
                }});
                
                // 发送请求
                xhr.open('POST', '/upload');
                xhr.send(formData);
            }});
        </script>
    </body>
    </html>
    """
    return html

@flask_app.route('/upload', methods=['POST'])
def upload_file():
    """处理文件上传请求"""
    try:
        # 确保保存目录存在
        save_directory = app_instance.save_directory if app_instance else os.path.join(os.path.expanduser("~"), "Documents", "FileTransfer")
        if not os.path.exists(save_directory):
            os.makedirs(save_directory)
        
        files = request.files.getlist('files')
        saved_files = []
        
        for file in files:
            if file and file.filename:
                # 生成唯一文件名以避免冲突
                filename = str(uuid.uuid4()) + "_" + file.filename
                file_path = os.path.join(save_directory, filename)
                file.save(file_path)
                saved_files.append(file_path)
                
                # 发送文件接收信号
                if app_instance:
                    app_instance.file_received_signal.emit(file_path)
        
        # 读取并返回success.html页面
        success_page_path = os.path.join(os.path.dirname(__file__), 'success.html')
        if os.path.exists(success_page_path):
            with open(success_page_path, 'r', encoding='utf-8') as f:
                success_html = f.read()
            
            # 可以在这里替换页面中的动态内容
            # 例如，替换文件数量和保存目录等信息
            success_html = success_html.replace(
                '<span id="file-count">0</span>', 
                f'<span id="file-count">{len(saved_files)}</span>'
            )
            success_html = success_html.replace(
                '<span id="save-directory"></span>', 
                f'<span id="save-directory">{save_directory}</span>'
            )
            
            # 添加文件列表
            file_list_html = ""
            for file_path in saved_files:
                filename = os.path.basename(file_path)
                file_list_html += f"<li>{filename}</li>"
            
            success_html = success_html.replace(
                '<ul id="file-list"></ul>', 
                f'<ul id="file-list">{file_list_html}</ul>'
            )
            
            return success_html
        else:
            # 如果success.html不存在，使用默认的成功页面
            success_html = """
            <!DOCTYPE html>
            <html>
            <head>
                <title>上传成功</title>
                <meta charset="utf-8">
                <meta name="viewport" content="width=device-width, initial-scale=1">
                <style>
                    body {{
                        font-family: Arial, sans-serif;
                        max-width: 600px;
                        margin: 0 auto;
                        padding: 20px;
                        text-align: center;
                    }}
                    .success {{
                        color: #4CAF50;
                        font-size: 24px;
                        margin: 20px 0;
                    }}
                </style>
            </head>
            <body>
                <h2>上传成功</h2>
                <div class="success">✓ 文件已成功上传到电脑</div>
                <p>您可以关闭此页面</p>
            </body>
            </html>
            """
            return success_html
    except Exception as e:
        return f"文件上传失败: {str(e)}", 500

@flask_app.route('/download/<file_id>')
def download_file(file_id):
    """处理文件下载请求"""
    try:
        if file_id in shared_files:
            file_path = shared_files[file_id]
            if os.path.exists(file_path):
                filename = os.path.basename(file_path)
                return send_file(file_path, as_attachment=True, download_name=filename)
            else:
                return "文件不存在", 404
        else:
            return "无效的文件ID", 404
    except Exception as e:
        return f"文件下载失败: {str(e)}", 500

@flask_app.route('/heartbeat', methods=['POST'])
def heartbeat():
    """处理心跳请求"""
    client_ip = request.remote_addr
    import time
    device_last_seen[client_ip] = time.time()
    return jsonify({"status": "ok"})

@flask_app.route('/disconnect', methods=['POST'])
def disconnect():
    """处理断开连接请求"""
    client_ip = request.remote_addr
    device_last_seen.pop(client_ip, None)
    return jsonify({"status": "disconnected"})

class FileTransferServer:
    def __init__(self):
        self.host = '0.0.0.0'
        self.port = 0
        self.server_thread = None
        self.running = False
        self.flask_server = None
        
    def start_server(self):
        try:
            global app_instance
            # 启动Flask应用
            from werkzeug.serving import make_server
            self.flask_server = make_server(self.host, self.port, flask_app, threaded=True)
            self.port = self.flask_server.port  # 获取实际分配的端口
            self.running = True
            print(f"Flask服务器启动在 http://{self.host}:{self.port}")
            
            # 在单独的线程中运行服务器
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

class FileTransferApp(QMainWindow):
    # 定义信号
    file_received_signal = pyqtSignal(str)
    connection_established_signal = pyqtSignal()
    server_started_signal = pyqtSignal()  # 新增服务器启动完成信号
    
    def __init__(self):
        super().__init__()
        global app_instance
        app_instance = self  # 设置全局应用实例
        self.server = FileTransferServer()
        self.config_manager = ConfigManager()
        
        # 用于跟踪连接设备的定时器
        self.connection_check_timer = QTimer()
        self.connection_check_timer.timeout.connect(self.check_connection_status)
        self.connection_check_timer.start(1000)  # 每秒检查一次
        
        # 从配置文件加载保存目录设置
        saved_directory = self.config_manager.get_save_directory()
        if saved_directory and os.path.exists(saved_directory):
            self.save_directory = saved_directory
        else:
            # 使用更通用的默认目录
            self.save_directory = os.path.join(os.path.expanduser("~"), "Documents", "FileTransfer")
            # 确保默认目录存在
            if not os.path.exists(self.save_directory):
                try:
                    os.makedirs(self.save_directory)
                except Exception as e:
                    print(f"创建默认目录失败: {e}")
                    self.save_directory = os.path.expanduser("~/Downloads")  # 回退到Downloads
                    
            # 保存默认目录到配置文件
            self.config_manager.set_save_directory(self.save_directory)
            
        self.init_ui()
        self.setup_signals()
        
    def init_ui(self):
        self.setWindowTitle("文件传输工具")
        self.setGeometry(100, 100, 700, 500)
        
        # 创建中央部件
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        
        # QR码显示区域 - 使用水平布局分为两栏
        qr_group = QGroupBox("连接信息")
        qr_layout = QHBoxLayout(qr_group)
        
        # 左侧：QR码和连接地址
        left_qr_layout = QVBoxLayout()
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setMinimumSize(200, 200)
        self.qr_label.resize(200, 200)
        left_qr_layout.addWidget(self.qr_label)
        
        self.status_label = QLabel("正在生成QR码...")
        self.status_label.setAlignment(Qt.AlignCenter)
        left_qr_layout.addWidget(self.status_label)
        left_qr_layout.addStretch()
        
        # 右侧：服务和连接状态信息
        right_qr_layout = QVBoxLayout()
        right_qr_layout.addWidget(QLabel("服务情况:"))
        self.service_status_label = QLabel("服务未启动")
        self.service_status_label.setStyleSheet("color: red")
        right_qr_layout.addWidget(self.service_status_label)
        
        right_qr_layout.addWidget(QLabel("连接情况:"))
        self.connection_status_label = QLabel("未连接")
        self.connection_status_label.setStyleSheet("color: red")
        right_qr_layout.addWidget(self.connection_status_label)
        
        right_qr_layout.addWidget(QLabel("连接设备列表:"))
        self.connected_devices_text = QTextEdit()
        self.connected_devices_text.setReadOnly(True)
        self.connected_devices_text.setMaximumHeight(100)
        right_qr_layout.addWidget(self.connected_devices_text)
        right_qr_layout.addStretch()
        
        # 添加到QR码布局
        qr_layout.addLayout(left_qr_layout)
        qr_layout.addLayout(right_qr_layout)
        
        # 文件传输区域 - 使用水平布局分为两栏
        transfer_group = QGroupBox("文件传输")
        transfer_layout = QHBoxLayout(transfer_group)
        
        # 左侧：从手机接收的文件
        left_layout = QVBoxLayout()
        left_layout.addWidget(QLabel("从手机接收:"))
        self.received_files_text = QTextEdit()
        self.received_files_text.setReadOnly(True)
        left_layout.addWidget(self.received_files_text)
        
        # 保存目录设置（移到左侧）
        dir_group = QGroupBox("保存设置")
        dir_layout = QFormLayout(dir_group)
        
        # 目录路径输入框
        self.dir_line_edit = QLineEdit()
        self.dir_line_edit.setText(self.save_directory)
        dir_layout.addRow("保存目录:", self.dir_line_edit)
        
        # 按钮行
        button_layout = QHBoxLayout()
        self.browse_button = QPushButton("选择目录")
        self.browse_button.clicked.connect(self.browse_directory)
        self.open_dir_button = QPushButton("打开目录")
        self.open_dir_button.clicked.connect(self.open_save_directory)
        button_layout.addWidget(self.browse_button)
        button_layout.addWidget(self.open_dir_button)
        button_layout.addStretch()  # 添加弹性空间
        
        dir_layout.addRow("", button_layout)
        left_layout.addWidget(dir_group)
        
        left_widget = QWidget()
        left_widget.setLayout(left_layout)
        
        # 右侧：发送到手机的文件
        right_layout = QVBoxLayout()
        right_layout.addWidget(QLabel("发送到手机的文件:"))
        self.sent_files_text = QTextEdit()
        self.sent_files_text.setReadOnly(True)
        right_layout.addWidget(self.sent_files_text)
        
        # 发送进度条
        self.send_progress_bar = QProgressBar()
        self.send_progress_bar.setVisible(False)
        right_layout.addWidget(self.send_progress_bar)
        
        # 发送文件按钮区域
        send_buttons_layout = QHBoxLayout()
        self.select_file_button = QPushButton("选择文件")
        self.select_file_button.clicked.connect(self.select_files)
        self.send_button = QPushButton("发送到手机")
        self.send_button.clicked.connect(self.send_file)
        self.send_button.setEnabled(False)
        send_buttons_layout.addWidget(self.select_file_button)
        send_buttons_layout.addWidget(self.send_button)
        send_buttons_layout.addStretch()
        
        right_layout.addLayout(send_buttons_layout)
        
        right_widget = QWidget()
        right_widget.setLayout(right_layout)
        
        # 添加到传输布局
        transfer_layout.addWidget(left_widget)
        transfer_layout.addWidget(right_widget)
        
        # 进度条
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        transfer_layout.addWidget(self.progress_bar)
        
        # 进度条
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        
        # 添加到主布局
        main_layout.addWidget(qr_group)
        main_layout.addWidget(transfer_group)
        main_layout.addWidget(self.progress_bar)
        
        # 启动服务器
        self.start_server_thread()
        
        # 不再直接生成QR码，等待服务器启动完成后再生成
        # QTimer.singleShot(100, self.generate_qr_code)
        
    def setup_signals(self):
        self.file_received_signal.connect(self.on_file_received)
        self.connection_established_signal.connect(self.on_connection_established)
        # 移除对不存在的信号的连接
        # self.server_started_signal.connect(self.on_server_started)
        
    def update_qr_code(self):
        """更新QR码和连接信息"""
        # 获取本机IP
        local_ip = self._get_local_ip()
        
        # 使用服务器实际分配的端口
        port = self.server.port
        
        # 生成HTTP连接URL
        connection_url = f"http://{local_ip}:{port}"
        
        # 生成QR码
        qr_img = QRCodeGenerator.generate_qr_code(connection_url)
        
        # 正确地将PIL图像转换为QPixmap
        qr_img = qr_img.convert("RGB")
        # 将PIL图像转换为字节数据
        byte_array = io.BytesIO()
        qr_img.save(byte_array, format='PNG')
        byte_array.seek(0)
        
        # 从字节数据创建QPixmap
        pixmap = QPixmap()
        pixmap.loadFromData(byte_array.getvalue())
        
        self.qr_label.setPixmap(pixmap.scaled(200, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.status_label.setText(f"扫描QR码或在手机浏览器中访问: \n{connection_url}")
        
        # 更新服务状态
        self.service_status_label.setText("服务已启动")
        self.service_status_label.setStyleSheet("color: green")
        self.connection_status_label.setText("等待连接...")
        self.connection_status_label.setStyleSheet("color: blue")
        
    def _get_local_ip(self):
        """获取本机局域网IP地址"""
        local_ip = None
        
        # 获取所有网络接口信息
        try:
            import netifaces
            # 获取无线网络接口的IP地址
            interfaces = netifaces.interfaces()
            
            # 优先查找无线网络接口
            wireless_interfaces = [iface for iface in interfaces if iface.startswith(('wlan', 'wlp', 'wifi', 'wl'))]
            
            for iface in wireless_interfaces:
                if netifaces.AF_INET in netifaces.ifaddresses(iface):
                    addrs = netifaces.ifaddresses(iface)[netifaces.AF_INET]
                    for addr in addrs:
                        ip = addr['addr']
                        # 确保是私有IP地址
                        if (ip.startswith("192.168.") or ip.startswith("10.") or 
                            (ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31)):
                            local_ip = ip
                            break
                if local_ip:
                    break
            
            # 如果没有找到无线接口IP，尝试其他接口
            if not local_ip:
                for iface in interfaces:
                    # 跳过回环接口
                    if iface.startswith('lo'):
                        continue
                    
                    if netifaces.AF_INET in netifaces.ifaddresses(iface):
                        addrs = netifaces.ifaddresses(iface)[netifaces.AF_INET]
                        for addr in addrs:
                            ip = addr['addr']
                            # 确保是私有IP地址且不是回环或链路本地地址
                            if (not ip.startswith("127.") and not ip.startswith("169.254.") and
                                (ip.startswith("192.168.") or ip.startswith("10.") or 
                                (ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31))):
                                local_ip = ip
                                break
                    if local_ip:
                        break
        except ImportError:
            pass
        except Exception:
            pass
        
        # 尝试通过连接外部地址获取IP
        if not local_ip:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect(("8.8.8.8", 80))
                local_ip = s.getsockname()[0]
                s.close()
            except Exception:
                pass
        
        # 如果上述方法失败，尝试其他方法获取IP
        if not local_ip:
            try:
                # 获取所有网络接口的IP地址
                hostname = socket.gethostname()
                ip_list = socket.gethostbyname_ex(hostname)[2]
                # 过滤掉回环地址，选择第一个有效的IPv4地址
                for ip in ip_list:
                    if (not ip.startswith("127.") and not ip.startswith("169.254.") and not ip.startswith("::1") and
                        (ip.startswith("192.168.") or ip.startswith("10.") or 
                        (ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31))):
                        local_ip = ip
                        break
            except Exception:
                pass
        
        # 如果所有方法都失败，使用localhost
        if not local_ip:
            local_ip = "127.0.0.1"
            
        return local_ip
            
    def browse_directory(self):
        directory = QFileDialog.getExistingDirectory(self, "选择保存目录", self.save_directory)
        if directory:
            self.save_directory = directory
            self.dir_line_edit.setText(directory)
            # 保存到配置文件
            self.config_manager.set_save_directory(directory)
            
    def open_save_directory(self):
        """打开保存目录"""
        directory = self.save_directory
        if os.path.exists(directory):
            # 跨平台打开文件夹
            try:
                if sys.platform == "win32":
                    os.startfile(directory)
                elif sys.platform == "darwin":  # macOS
                    os.system(f"open '{directory}'")
                else:  # Linux
                    os.system(f"xdg-open '{directory}'")
            except Exception as e:
                QMessageBox.warning(self, "错误", f"无法打开目录: {str(e)}")
        else:
            QMessageBox.warning(self, "错误", "目录不存在")
            
    def start_server_thread(self):
        self.server_thread = threading.Thread(target=self.run_server)
        self.server_thread.daemon = True
        self.server_thread.start()
        
    def run_server(self):
        global app_instance
        app_instance = self  # 确保全局应用实例正确设置
        if self.server.start_server():
            # 使用 QTimer.singleShot 在主线程中执行 UI 更新
            QTimer.singleShot(0, self.update_qr_code)
            
            # 更新服务状态
            self.service_status_label.setText("服务运行中")
            self.service_status_label.setStyleSheet("color: green")
            self.connection_established_signal.emit()
            
    def on_connection_established(self):
        # HTTP服务器启动后启用发送按钮
        self.send_button.setEnabled(True)
        # 连接状态现在由定时器检查更新，不再在这里更新
        
    def select_files(self):
        """选择要发送到手机的文件"""
        file_paths, _ = QFileDialog.getOpenFileNames(self, "选择要发送的文件")
        if file_paths:
            # 将选中的文件添加到发送列表
            for file_path in file_paths:
                self.sent_files_text.append(file_path)
                
    def send_file(self):
        # 获取当前已选择的文件（从sent_files_text中）
        file_paths = []
        text_content = self.sent_files_text.toPlainText()
        if text_content:
            file_paths = text_content.split('\n')
            # 过滤掉空行
            file_paths = [path.strip() for path in file_paths if path.strip()]
            print(f"从sent_files_text获取到文件路径: {file_paths}")  # 调试信息
        
        if not file_paths:
            # 如果没有已选择的文件，则打开文件选择对话框
            file_paths, _ = QFileDialog.getOpenFileNames(self, "选择要发送的文件")
            if not file_paths:
                return
            # 将选中的文件添加到发送列表
            for file_path in file_paths:
                self.sent_files_text.append(file_path)
        
        if file_paths:
            print(f"准备发送 {len(file_paths)} 个文件: {file_paths}")  # 调试信息
            # 显示进度条
            self.send_progress_bar.setVisible(True)
            self.send_progress_bar.setRange(0, len(file_paths))
            self.send_progress_bar.setValue(0)
            
            # 禁用按钮
            self.select_file_button.setEnabled(False)
            self.send_button.setEnabled(False)
            self.send_button.setText("发送中...")
            
            # 在单独的线程中发送文件
            send_thread = threading.Thread(target=self.send_files_thread, args=(file_paths,))
            send_thread.daemon = True
            send_thread.start()
            
    def send_files_thread(self, file_paths):
        try:
            # 生成文件下载链接并通知手机端
            download_links = []
            
            print(f"开始处理 {len(file_paths)} 个文件: {file_paths}")  # 调试信息
            
            for i, file_path in enumerate(file_paths):
                if not os.path.exists(file_path):
                    print(f"文件不存在: {file_path}")
                    continue
                
                # 生成唯一的文件ID
                file_id = str(uuid.uuid4())
                
                # 将文件添加到共享文件列表
                global shared_files
                shared_files[file_id] = file_path
                
                # 生成下载链接
                local_ip = self._get_local_ip()
                port = self.server.port
                download_link = f"/download/{file_id}"
                download_links.append((file_path, download_link))
                
                # 更新进度条
                self.update_send_progress(i + 1)
                
                print(f"文件 {file_path} 可通过 {local_ip}:{port}{download_link} 下载")
            
            # 在主线程中更新UI
            self.update_sent_files_list(download_links)
            
            # 显示简单提示消息
            from PyQt5.QtCore import QMetaObject, Qt
            from PyQt5.QtCore import Q_ARG
            QMetaObject.invokeMethod(
                self,
                "show_simple_message",
                Qt.QueuedConnection
            )
            
        except Exception as e:
            print(f"发送文件时出错: {e}")
        finally:
            # 在主线程中更新UI
            self.finish_send()
    
    def update_sent_files_list(self, download_links):
        # 在主线程中更新发送文件列表和UI
        from PyQt5.QtCore import QMetaObject, Qt
        from PyQt5.QtCore import Q_ARG
        for file_path, download_link in download_links:
            filename = os.path.basename(file_path)
            # 更新发送文件列表，添加下载链接
            QMetaObject.invokeMethod(
                self, 
                "append_sent_file_entry", 
                Qt.QueuedConnection, 
                Q_ARG(str, filename),
                Q_ARG(str, download_link)
            )
    
    def append_sent_file_entry(self, filename, download_link):
        # 在UI中添加发送的文件条目
        self.sent_files_text.append(f"✓ {filename}")
        # 可以在这里添加下载链接到界面，如果需要的话
    
    def update_send_progress(self, value):
        # 在主线程中更新进度条
        from PyQt5.QtCore import QMetaObject, Qt
        from PyQt5.QtCore import Q_ARG
        QMetaObject.invokeMethod(self.send_progress_bar, "setValue", Qt.QueuedConnection, 
                                Q_ARG(int, value))
                                
    def finish_send(self):
        # 在主线程中恢复UI状态
        from PyQt5.QtCore import QMetaObject, Qt
        from PyQt5.QtCore import Q_ARG
        QMetaObject.invokeMethod(self.select_file_button, "setEnabled", Qt.QueuedConnection, 
                                Q_ARG(bool, True))
        QMetaObject.invokeMethod(self.send_button, "setEnabled", Qt.QueuedConnection, 
                                Q_ARG(bool, True))
        QMetaObject.invokeMethod(self.send_button, "setText", Qt.QueuedConnection, 
                                Q_ARG(str, "发送到手机"))
        QMetaObject.invokeMethod(self.send_progress_bar, "setVisible", Qt.QueuedConnection, 
                                Q_ARG(bool, False))
        
    def show_simple_message(self):
        """显示简单提示消息"""
        self.statusBar().showMessage("文件已准备就绪，请在手机网页上刷新页面查看可下载文件", 5000)
    
    def on_file_received(self, file_path):
        filename = os.path.basename(file_path)
        self.received_files_text.append(f"✓ 已接收: {filename}")
        
    def check_connection_status(self):
        """定期检查连接状态"""
        import time
        current_time = time.time()
        
        # 检查每个设备的最后活动时间
        devices_to_remove = []
        for ip, last_seen in device_last_seen.items():
            # 如果设备超过6秒没有活动，认为已断开连接
            if current_time - last_seen > 6:
                devices_to_remove.append(ip)
        
        # 移除已断开连接的设备
        for ip in devices_to_remove:
            device_last_seen.pop(ip, None)
        
        # 更新UI
        connected_device_count = len(device_last_seen)
        
        # 更新连接状态
        if connected_device_count > 0:
            self.connection_status_label.setText("已连接")
            self.connection_status_label.setStyleSheet("color: green")
        else:
            self.connection_status_label.setText("未连接")
            self.connection_status_label.setStyleSheet("color: red")
        
        # 更新设备列表（仅在设备发生变化时更新，避免频繁刷新）
        current_devices_text = self.connected_devices_text.toPlainText()
        current_devices = set()
        if current_devices_text:
            current_devices = set(line.strip() for line in current_devices_text.split('\n') if line.strip())
        
        actual_devices = set(device_last_seen.keys())
        
        # 只有当设备列表发生变化时才更新
        if current_devices != actual_devices:
            self.connected_devices_text.clear()
            for ip in actual_devices:
                self.connected_devices_text.append(f"设备 {ip} 已连接")
        
    def closeEvent(self, event):
        # 停止连接检查定时器
        self.connection_check_timer.stop()
        
        self.server.stop_server()
        # 清理可能残留的临时文件
        if hasattr(FileTransferHandler, 'temp_file_path') and FileTransferHandler.temp_file_path:
            try:
                os.unlink(FileTransferHandler.temp_file_path)
            except:
                pass
        event.accept()

def main():
    app = QApplication(sys.argv)
    window = FileTransferApp()
    window.show()
    sys.exit(app.exec_())

if __name__ == "__main__":
    main()